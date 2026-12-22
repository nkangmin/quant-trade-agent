"""주문 집행: 모의투자(Paper) 가상 체결 / 토스증권 실전 + 미체결 자동 정정·취소.

  python scripts/execute_order.py data/proposal.json            # 모의투자(기본)
  python scripts/execute_order.py data/proposal.json --live     # 실전: PAPER_TRADING=False 도 필요 (사용자가 터미널에서 직접)

방어선: (1) EMERGENCY_HALT 확인 (2) risk_calculator 재검증(VETO 면 중단) (3) 실전은 이중 플래그.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import broker_router  # noqa: E402
from client_comms import compose, header, money, section, status_tag  # noqa: E402
import common  # noqa: E402
import engine  # noqa: E402
import fees  # noqa: E402
import loss_guard  # noqa: E402
import modes  # noqa: E402
import session  # noqa: E402
import trade_journal  # noqa: E402
from common import DATA, UNIVERSE, equity, is_paper, load_env, load_state, save_state  # noqa: E402
from risk_calculator import load_market_meta, validate_orders  # noqa: E402
from safety import (LiveLimits, apply_capital_cap, check_live_guard, live_autonomy_status, make_client_order_id,  # noqa: E402
                    market_open, notify)

WAIT_FIRST = 180   # 지정가 전송 후 체결 확인까지 3분
WAIT_SECOND = 120  # 정정 후 추가 2분
TERMINAL_OK = {"FILLED"}


def _filled(order: dict) -> tuple[Decimal, Decimal]:
    ex = order.get("execution") or {}
    q = Decimal(str(ex.get("filledQuantity") or "0").replace(",", ""))
    p = Decimal(str(ex.get("averageFilledPrice") or "0").replace(",", ""))
    return q, p


def merge_fills(q1: Decimal, p1: Decimal, q2: Decimal, p2: Decimal) -> tuple[Decimal, Decimal]:
    """두 체결분의 합산 수량과 가중평균 체결가."""
    tq = q1 + q2
    return tq, ((q1 * p1 + q2 * p2) / tq if tq > 0 else Decimal("0"))


def _qty_arg(q):
    """5.0 -> '5' (API 는 정수 문자열을 기대한다)."""
    return str(int(q)) if float(q).is_integer() else str(q)


def execute_with_reconciliation(client, order: dict, sleep=time.sleep,
                                wait_first: int = WAIT_FIRST, wait_second: int = WAIT_SECOND,
                                client_order_id: str | None = None) -> dict:
    """지정가 전송 → 3분 후 미체결이면 최우선 호가로 1회 정정 → 2분 후에도 미체결이면 취소.
    ※ 정정/취소 응답의 orderId 는 원주문과 다른 새 식별자이므로 추적 ID 를 교체한다.
    ※ 정정 전 원주문 체결분(fq, fp)을 보존하고, 정정 주문 체결분(fq2, fp2)과 수량 합산/가중평균한다.
      (정정 주문의 filledQuantity 가 '누적'이 아니라 '정정 주문분만'이라는 가정 — 실계좌 소액 테스트로 확인할 것)"""
    sym, side, qty = order["ticker"], order["side"].upper(), order["qty"]
    r = client.place_order(sym, side, _qty_arg(qty), "LIMIT", order["limit_price"],
                           client_order_id=client_order_id)
    oid = r["orderId"]
    log = [f"주문전송 {side} {sym} x{qty} @ {order['limit_price']} (orderId={oid})"]

    sleep(wait_first)
    o = client.get_order(oid)
    fq, fp = _filled(o)
    if o.get("status") in TERMINAL_OK or fq >= Decimal(str(qty)):
        return {"status": "FILLED", "filled_qty": float(fq), "avg_price": float(fp), "method": "지정가", "log": log}

    bid, ask = client.get_best_quotes(sym)
    new_px = ask if side == "BUY" else bid
    if new_px and new_px > 0:
        # 정정 전에 원주문 체결분 보존
        kept_q, kept_p = fq, fp
        if kept_q > 0:
            log.append(f"원주문 부분체결 보존: {kept_q}주 @ {kept_p} (금액 {kept_q * kept_p})")
        m = client.modify_order(oid, new_px)
        oid = m["orderId"]
        log.append(f"3분 미체결 → 최우선호가 {new_px} 로 정정 (newOrderId={oid})")
        sleep(wait_second)
        o2 = client.get_order(oid)
        fq2, fp2 = _filled(o2)
        tq, avg = merge_fills(kept_q, kept_p, fq2, fp2)
        if o2.get("status") in TERMINAL_OK:
            return {"status": "FILLED", "filled_qty": float(tq), "avg_price": float(avg),
                    "method": "지정가→호가정정", "log": log}
        c = client.cancel_order(oid)
        log.append(f"추가 2분 미체결 → 자동 취소 (cancelOrderId={c.get('orderId')})")
        return {"status": "PARTIAL_CANCELED" if tq > 0 else "CANCELED",
                "filled_qty": float(tq), "avg_price": float(avg), "method": "지정가→정정→취소", "log": log}

    c = client.cancel_order(oid)
    log.append(f"호가 조회 불가 → 자동 취소 ({c.get('orderId')})")
    return {"status": "PARTIAL_CANCELED" if fq > 0 else "CANCELED", "filled_qty": float(fq),
            "avg_price": float(fp), "method": "지정가→취소", "log": log}


def sync_live_state(client, state: dict, capital_cap: float | None = None) -> dict:
    """실전 직전 장부를 토스증권 실계좌 잔고로 덮어쓴다.
    - 유니버스(12종목) 밖의 보유 종목은 봇이 건드리지 않으므로 장부에서 제외한다.
    - 투입금 상한(LIVE_MAX_CAPITAL_USD)이 있으면 봇이 쓸 현금을 min(실제현금, 상한-보유평가액) 으로 제한한다.
    - 같은 종목의 stop_loss, stop_sell_submitted 는 유지한다.
    - 실전 장부를 처음 동기화할 때 초기자본/최고점/전일자산을 현재 값으로 초기화한다(모의투자 값이 섞이지 않게)."""
    if capital_cap is None:
        capital_cap = LiveLimits.from_env().capital
    cash = float(client.get_usd_buying_power())
    holdings = client.get_holdings()
    old = state.get("positions", {})
    known = modes.all_known_symbols()
    positions, last_prices = {}, dict(state.get("last_prices", {}))
    for h in holdings:
        q = float(h["quantity"])
        t = h.get("symbol")
        if q <= 0 or t not in known:
            continue
        positions[t] = {"qty": q, "avg_price": float(h["avg_price"])}
        for k in ("stop_loss", "stop_sell_submitted", "target", "mode", "opened", *trade_journal.META_KEYS):
            if t in old and old[t].get(k) is not None:
                positions[t][k] = old[t][k]
        if float(h["last_price"]) > 0:
            last_prices[t] = float(h["last_price"])
    state["positions"] = positions
    state["last_prices"] = last_prices
    pos_value = sum(p["qty"] * float(last_prices.get(t, p["avg_price"])) for t, p in positions.items())
    state["cash_usd"] = apply_capital_cap(cash, pos_value, capital_cap) if capital_cap and capital_cap > 0 else cash
    if not state.get("live_initialized"):
        eq = equity(state)
        state.update(initial_capital=eq, peak_equity=eq, prev_equity=eq, qqq_baseline=None,
                     history=[], trades_today=[], live_initialized=True, live_orders_today=0)
    return state


def paper_fill(state: dict, order: dict, mode: str | None = None) -> dict:
    """가상 체결: 지정가 그대로 전량 체결."""
    t, side = order["ticker"], order["side"].upper()
    qty, px = float(order["qty"]), float(order["limit_price"])
    fee = fees.fee(side, qty, px) if is_paper() else 0.0      # 실전 현금은 계좌 동기화가 맞춘다
    realized = None
    if side == "BUY":
        cost = qty * px
        if cost + fee > state["cash_usd"] + 1e-9:
            return {"status": "REJECTED", "filled_qty": 0, "avg_price": 0, "method": "모의투자", "log": ["현금 부족"]}
        state["cash_usd"] -= cost + fee
        cur = state["positions"].get(t)
        if cur:
            tot = cur["qty"] + qty
            cur["avg_price"] = (cur["qty"] * cur["avg_price"] + cost) / tot
            cur["qty"] = tot
        else:
            state["positions"][t] = {"qty": qty, "avg_price": px, "opened": date.today().isoformat()}
            if mode:
                state["positions"][t]["mode"] = mode
        state["positions"][t]["fees"] = round(float(state["positions"][t].get("fees", 0)) + fee, 4)
        if order.get("stop_loss"):
            state["positions"][t]["stop_loss"] = float(order["stop_loss"])
        if order.get("target"):
            state["positions"][t]["target"] = float(order["target"])
        for k in ("reason", "horizon"):          # 보고서의 보유 근거·예상 매도 시기
            if order.get(k):
                state["positions"][t][k] = str(order[k])[:200]
        for k in trade_journal.META_KEYS:        # 출처·무효화 규칙·TCA 기준가
            v = trade_journal.clean_rule(order.get(k)) if k == "falsification_rule" else order.get(k)
            if v:
                state["positions"][t][k] = v
    else:
        cur = state["positions"].get(t)
        if not cur or cur["qty"] < qty:
            return {"status": "REJECTED", "filled_qty": 0, "avg_price": 0, "method": "모의투자", "log": ["보유 수량 부족"]}
        state["cash_usd"] += qty * px - fee
        avg_cost = float(cur["avg_price"])
        buy_fee = float(cur.get("fees", 0)) * min(qty / cur["qty"], 1)
        cur["fees"] = round(float(cur.get("fees", 0)) - buy_fee, 4)
        realized = round((px - avg_cost) * qty - fee - buy_fee, 4)
        cur["qty"] -= qty
        if cur["qty"] <= 1e-9:
            del state["positions"][t]
    state["last_prices"][t] = px
    extra = {"avg_cost": avg_cost, "realized_pnl": realized} if side == "SELL" else {}
    extra["fee"] = fee
    return {**extra, "status": "FILLED", "filled_qty": qty, "avg_price": px, "method": "모의투자(가상체결)", "log": ["가상 체결"]}


LIMIT_TOLERANCE = 0.002


def realistic(order: dict, prices: dict) -> tuple[dict, str | None]:
    """모의 체결을 현재가에 맞춘다: 시장에서 벗어난 지정가는 미체결, 체결가는 지정가보다 유리해질 수 없는 쪽으로."""
    px = float(prices.get(order["ticker"]) or 0)
    limit, side = float(order.get("limit_price") or 0), order["side"].upper()
    if px <= 0 or limit <= 0:
        return order, None
    if side == "BUY":
        if limit < px * (1 - LIMIT_TOLERANCE):
            return order, f"지정가 ${limit:,.2f} 가 현재가 ${px:,.2f} 보다 낮아 미체결"
        return {**order, "limit_price": min(limit, fees.slipped("BUY", px))}, None
    if limit > px * (1 + LIMIT_TOLERANCE):
        return order, f"지정가 ${limit:,.2f} 가 현재가 ${px:,.2f} 보다 높아 미체결"
    return {**order, "limit_price": max(limit, fees.slipped("SELL", px))}, None


def record_trade(state: dict, order: dict, result: dict, mode: str | None = None) -> None:
    side = order["side"].upper()
    qty, px = float(result["filled_qty"] or 0), float(result["avg_price"] or 0)
    cost = result.get("avg_cost")
    trade_journal.record({
        "ticker": order["ticker"], "side": side, "status": "체결" if qty > 0 else "거부",
        "qty": qty if qty > 0 else order.get("qty"), "price": px if qty > 0 else order.get("limit_price"),
        "amount": round(qty * px, 2), "fee": result.get("fee"),
        "realized_pnl": (round(result["realized_pnl"], 2) if result.get("realized_pnl") is not None
                         else round((px - cost) * qty, 2) if cost and qty > 0 else None),
        "method": result.get("method"), "stop_loss": order.get("stop_loss"), "target": order.get("target"),
        "mode": mode, "reason": order.get("reason") or "; ".join(result.get("log") or []),
        **{k: order[k] for k in trade_journal.META_KEYS if order.get(k)},
    })
    if result["filled_qty"] <= 0:
        return
    trade_journal.log_tca(order["ticker"], side, qty, px, order)
    state["trades_today"].append({
        "time": datetime.now().strftime("%H:%M:%S"), "ticker": order["ticker"], "side": order["side"].upper(),
        "qty": result["filled_qty"], "price": result["avg_price"],
        "amount": round(result["filled_qty"] * result["avg_price"], 2), "method": result["method"],
        "stop_loss": order.get("stop_loss"), "target": order.get("target"), "reason": order.get("reason", ""),
    })


def _broker_view(order: dict) -> dict:
    """이 경로의 주문 모양(ticker 키, 자산군 생략 = 주식·ETF)을 broker_router 가 판정할 모양으로 바꾼다.
    자산군이 없고 ticker 가 맨 기호(CL 콜게이트, ES 에버소스 등)면 주식으로 본다. 'ES=F'·'MNQH27' 같은 선물 표기,
    선물 자산군, 만기·계약월·승수 필드, ticker 없이 symbol 만 있는 주문(선물 장부 모양)은 그대로 넘겨 거부되게 한다."""
    if not isinstance(order, dict) or order.get("asset_class") or not order.get("ticker"):
        return order
    sym = str(order["ticker"]).upper().strip()
    if order.get("symbol") and str(order["symbol"]).upper().strip() != sym:
        return order
    root = broker_router.future_root(sym)
    if root and root != sym:
        return order
    return {**order, "asset_class": broker_router.ASSET_EQUITY}


def broker_violations(orders: list) -> list[str]:
    """토스로 갈 수 없는 주문(CME 선물 등). 가상 체결·실전 전송 전에 막는다."""
    out = []
    for o in orders or []:
        try:
            broker_router.EquityBrokerAdapter().accept(_broker_view(o))
        except broker_router.BrokerUnsupportedAssetError as e:
            out.append(str(e))
    return out


def run(proposal: dict, live: bool = False, client=None, sleep=time.sleep,
        state_path: Path | None = None, market: dict | None = None, now=None, mode: str | None = None) -> dict:
    load_env()
    # 주문 입구: CME 선물 등 토스 미지원 자산은 가상 체결·실전 전송·장부 동기화 전에 거부한다
    unsupported = broker_violations(proposal.get("orders", []))
    if unsupported:
        return {"executed": False, "results": [],
                "verdict": {"verdict": "VETO", "violations": unsupported, "mdd": 0.0, "guard": "broker"}}
    market = market or load_market_meta()
    mode = modes.MODE                            # 옛 모드 이름을 넘겨도 단일 규칙

    use_live = live and not is_paper()
    if live and is_paper():
        return {"executed": False, "verdict": None, "results": [],
                "error": "--live 이지만 PAPER_TRADING=True 입니다. .env 에서 False 로 바꿔야 실전 주문이 가능합니다."}
    if not live and not is_paper():
        # 실전 모드에서 --live 없이 호출되면 가상 체결이 실전 장부에 섞인다. 거부한다.
        return {"executed": False, "verdict": None, "results": [],
                "error": "PAPER_TRADING=False 인데 --live 가 없습니다. 실전 주문은 사용자가 터미널에서 --live 로 직접 실행하세요."}
    state = load_state(state_path)

    if use_live:
        limits = LiveLimits.from_env(mode)
        if limits.capital <= 0:
            return {"executed": False, "verdict": None, "results": [],
                    "error": "LIVE_MAX_CAPITAL_USD(봇 투입금 상한)가 .env 에 없습니다. 잃어도 되는 금액으로 설정하세요."}
        # 검증·집행 직전에 실계좌 잔고로 동기화. 동기화 실패 시 알 수 없는 상태로 주문하지 않는다.
        if client is None:
            from toss_api_client import TossClient
            client = TossClient()
        try:
            sync_live_state(client, state, limits.capital)
        except Exception as e:
            return {"executed": False, "verdict": None, "results": [], "error": f"실계좌 동기화 실패: {e}"}
        save_state(state, state_path)

        guard = check_live_guard(proposal.get("orders", []), state, limits)
        ok, why = market_open(client, now)
        if not ok:
            guard.insert(0, f"장 운영시간 아님: {why}")
        if guard:
            return {"executed": False, "results": [],
                    "verdict": {"verdict": "VETO", "violations": guard, "mdd": 0.0, "guard": "live"}}

    verdict = validate_orders(proposal, state, market, mode=mode)
    blocked = session.guard(proposal.get("orders", []), state) if state_path is None else []
    if state_path is None:
        blocked += loss_guard.violations(proposal.get("orders", []), state, mode)
        if modes.get_pod() == "micro":
            blocked += loss_guard.day_trade_violations(proposal.get("orders", []), state)
        blocked += engine.violations(proposal.get("orders", []), mode)
    if blocked:
        verdict = {**verdict, "verdict": "VETO", "violations": [*verdict["violations"], *blocked]}
    if verdict["verdict"] != "APPROVED":
        for o in proposal.get("orders", []):
            trade_journal.record({"ticker": o.get("ticker"), "side": str(o.get("side", "")).upper(), "status": "VETO",
                                  "qty": o.get("qty"), "price": o.get("limit_price"), "mode": mode,
                                  "reason": "; ".join(verdict["violations"])})
        return {"executed": False, "verdict": verdict, "results": []}

    results = []
    # 매도 → 매수 순서로 현금 확보
    for o in sorted(proposal["orders"], key=lambda x: 0 if x["side"].upper() == "SELL" else 1):
        sent = o                  # 주문 ID 는 원래 주문으로 만든다(부가 정보가 중복 방지를 바꾸지 않게)
        meta = trade_journal.provenance(o, o.get("ticker"), market.get("prices", {}).get(o.get("ticker")))
        if o["side"].upper() == "SELL":          # 매도는 팔리는 포지션의 출처를 이어받는다
            held = state["positions"].get(o.get("ticker")) or {}
            meta.update({k: held[k] for k in ("pod", "model_family") if held.get(k) and not o.get(k)})
        o = {**o, **meta}
        if use_live:
            res = execute_with_reconciliation(client, o, sleep=sleep, client_order_id=make_client_order_id(sent))
            state["live_orders_today"] = int(state.get("live_orders_today", 0)) + 1
            # 실전 체결분을 장부(상태 파일)에도 반영해 리포트/리스크 계산에 쓴다
            if res["filled_qty"] > 0:
                booked = paper_fill(state, {**o, "qty": res["filled_qty"], "limit_price": res["avg_price"]}, mode)
                if booked.get("avg_cost"):
                    res = {**res, "avg_cost": booked["avg_cost"]}
        else:
            o, miss = realistic(o, market.get("prices", {}))
            res = {"status": "REJECTED", "filled_qty": 0, "avg_price": 0, "method": "모의투자", "log": [miss]} if miss else paper_fill(state, o, mode)
        record_trade(state, o, res, mode)
        results.append({"ticker": o["ticker"], "side": o["side"], **res})
        save_state(state, state_path)  # 주문마다 저장: 중간에 죽어도 장부가 남는다
    for t, p in market.get("prices", {}).items():
        state["last_prices"][t] = p
    save_state(state, state_path)
    return {"executed": True, "verdict": verdict, "results": results, "mode": "LIVE" if use_live else "PAPER", "invest_mode": mode}


def _live_message(title: str, *blocks: str) -> str:
    return compose(header(title, paper=is_paper(), pod=session.pod_label()), *blocks)


def live_error_notice(e: Exception) -> str:
    return _live_message("실전 주문 오류 통지", f"주인님, {status_tag('비상')} 실전 주문 처리 중 오류가 발생했습니다.",
                         section("오류 내역", f"{type(e).__name__}: {e}"),
                         section("다음 조치", "/status 로 잔고와 주문 상태를 확인해 주시기 바랍니다"))


def live_result_notice(out: dict) -> str:
    if not out.get("executed"):
        why = out.get("error") or "; ".join((out.get("verdict") or {}).get("violations", []))
        return _live_message("실전 주문 거부 통지", f"주인님, {status_tag('거부')} 실전 주문을 집행하지 않았습니다.",
                             section("사유", why or "자료 없음"))
    items = []
    for r in out["results"]:
        filled = r["filled_qty"] > 0
        price = f" @ {money(r['avg_price'])}" if filled and r.get("avg_price") else ""
        items.append(f"{status_tag('체결' if filled else '거부')} {r['side']} {r['ticker']} {r['filled_qty']:g}주{price} ({r['status']})")
    return _live_message("실전 주문 체결 통지", "주인님, 실전 주문 처리 결과를 보고드립니다.",
                         section("집행 내역", *(items or ["처리한 주문 없음"])),
                         section("다음 조치", "/status 로 잔고를 확인해 주시기 바랍니다"))


def _confirm_live(proposal: dict) -> bool:
    lim = LiveLimits.from_env(modes.get_mode())
    print("\n=== 실전 주문 확인 ===")
    print(f"투입금 상한 ${lim.capital:,.2f} | 주문당 한도 ${lim.max_order_usd:,.2f} | 일일 주문 {lim.max_orders_per_day}건 | 일일 손실 한도 -{lim.daily_loss_pct:g}%")
    for o in proposal.get("orders", []):
        print(f"  {o['side']:4} {o['ticker']:5} {o['qty']}주 @ ${o.get('limit_price')}  (손절 {o.get('stop_loss')})")
    if not sys.stdin.isatty():
        print("터미널에서 직접 실행해야 합니다(비대화형 실행 거부).")
        return False
    return input("\n실제 돈으로 주문합니다. 계속하려면 LIVE 를 입력: ").strip() == "LIVE"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("proposal")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--auto", action="store_true",
                    help="사용자가 오늘 arm_live.py 로 무장했고 .env 에 LIVE_AUTONOMOUS=True 일 때만 LIVE 입력 없이 집행")
    a = ap.parse_args(argv)
    load_env()
    proposal = json.loads(Path(a.proposal).read_text(encoding="utf-8"))
    if a.auto and not a.live:
        print("--auto 는 --live 와 함께만 사용합니다.")
        return 4
    if a.live and a.auto:
        ok, why = live_autonomy_status(modes.get_mode())
        if not ok:
            print(f"자동 집행 거부: {why}")
            return 4
    elif a.live and not _confirm_live(proposal):
        print("취소했습니다.")
        return 4
    try:
        with common.ledger_lock():
            out = run(proposal, live=a.live)
    except Exception as e:
        if a.live:
            notify(live_error_notice(e))
        raise
    (DATA / "executions.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if a.live:
        notify(live_result_notice(out))
    return 0 if out.get("executed") else 3


if __name__ == "__main__":
    sys.exit(main())
