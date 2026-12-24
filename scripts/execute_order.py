"""주문 집행: 모의투자(Paper) 가상 체결 / 토스증권 실전 + 미체결 자동 정정·취소.

  python scripts/execute_order.py data/proposal.json            # 모의투자(기본)
  python scripts/execute_order.py data/proposal.json --live     # 실전: PAPER_TRADING=False 도 필요 (사용자가 터미널에서 직접)

방어선: (1) EMERGENCY_HALT 확인 (2) risk_calculator 재검증(VETO 면 중단) (3) 실전은 이중 플래그.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from datetime import date, datetime, timezone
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
from safety import (NY, LiveLimits, apply_capital_cap, check_live_guard, live_autonomy_status, make_client_order_id,  # noqa: E402
                    market_open, notify)

MARKET_MAX_AGE_DAYS = 5   # 실전 신규 매수: market_meta.json 의 수집일(date)이 이보다 오래되면 차단
PROPOSAL_MAX_AGE_SEC = 12 * 3600   # CLI 집행: 이보다 오래된 제안서의 매수는 거부


def market_staleness(market: dict, now: datetime | None = None) -> str | None:
    """실전 전용. fetch_market_data.py 의 'price_asof'(마지막 봉 날짜, 우선)와 'date'(수집일)가 없거나 깨졌거나 5일 넘게
    낡았으면 사유, 아니면 None. price_asof 키가 없는 옛 파일은 date 만 본다."""
    market = market or {}
    if now is not None:
        ref = (now.astimezone(NY) if NY is not None and now.tzinfo else now).date()
    else:
        ref = datetime.now(NY).date() if NY is not None else date.today()
    fields = [("price_asof", "마지막 봉 날짜")] if "price_asof" in market else []
    for key, label in fields + [("date", "수집일")]:
        raw = market.get(key)
        try:
            asof = date.fromisoformat(str(raw)[:10])
        except (TypeError, ValueError):
            return f"시세 {label}({key}) 없음/해석 불가({raw!r}): 실전 신규 매수 차단"
        age = (ref - asof).days
        if age > MARKET_MAX_AGE_DAYS or age < -1:      # 한국 시각 수집은 뉴욕 날짜보다 하루 앞설 수 있다
            return f"시세 {label} {asof} 이 {age}일 전(허용 {MARKET_MAX_AGE_DAYS}일): 실전 신규 매수 차단"
    return None

WAIT_FIRST = 180   # 지정가 전송 후 체결 확인까지 3분
WAIT_SECOND = 120  # 정정 후 추가 2분
TERMINAL_OK = {"FILLED"}
CLOSED = {"FILLED", "CANCELED", "CANCELLED", "REJECTED", "EXPIRED"}   # 토스 상태 문자열은 실계좌 미확인: 목록 밖이면 UNKNOWN
MAX_REPRICE_UP = 0.005   # 매수 정정가는 승인 지정가의 +0.5% 까지. 넘으면 정정하지 않고 취소한다.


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
    try:
        r = client.place_order(sym, side, _qty_arg(qty), "LIMIT", order["limit_price"],
                               client_order_id=client_order_id)
        oid0 = r["orderId"]     # 응답 모양이 다르면 접수 여부를 알 수 없다
    except Exception as e:      # 접수됐는지 알 수 없다
        return {"status": "UNKNOWN", "filled_qty": 0.0, "avg_price": 0.0, "method": "지정가→전송 오류",
                "log": [f"주문전송 오류({type(e).__name__}) {side} {sym} x{qty}: 증권사 앱에서 접수 여부 확인 필요"]}
    track = {"oid": oid0, "kept_q": Decimal("0"), "kept_p": Decimal("0")}
    log = [f"주문전송 {side} {sym} x{qty} @ {order['limit_price']} (orderId={track['oid']})"]
    try:
        return _reconcile(client, order, track, log, sleep, wait_first, wait_second)
    except Exception as e:      # 전송 뒤의 실패: 주문이 열린 채 남지 않게 취소를 시도하고 알 수 있는 체결분만 돌려준다
        log.append(f"전송 뒤 오류({type(e).__name__}) → 취소 시도. 정정 주문이 열려 있을 수 있으니 증권사 앱에서 미체결 확인")
        q, p = track["kept_q"], track["kept_p"]
        try:
            client.cancel_order(track["oid"])
        except Exception as e2:
            log.append(f"취소 실패({type(e2).__name__}): 증권사 앱에서 미체결 확인 필요")
        try:
            q2, p2 = _filled(client.get_order(track["oid"]))
            q, p = merge_fills(q, p, q2, p2)
        except Exception as e3:
            log.append(f"체결 조회 실패({type(e3).__name__}): 다음 동기화에서 맞춘다")
        return {"status": "UNKNOWN", "filled_qty": float(q), "avg_price": float(p), "method": "지정가→오류", "log": log}


def _reconcile(client, order: dict, track: dict, log: list, sleep, wait_first: int, wait_second: int) -> dict:
    sym, side, qty = order["ticker"], order["side"].upper(), order["qty"]
    oid = track["oid"]
    sleep(wait_first)
    o = client.get_order(oid)
    fq, fp = _filled(o)
    if o.get("status") in TERMINAL_OK and not fq > 0:     # 체결인데 수량이 없다: 0주 체결로 넘기면 손절 없는 보유가 생긴다
        return {"status": "UNKNOWN", "filled_qty": 0.0, "avg_price": 0.0, "method": "지정가", "log": log}
    if o.get("status") in TERMINAL_OK or fq >= Decimal(str(qty)):
        return {"status": "FILLED", "filled_qty": float(fq), "avg_price": float(fp), "method": "지정가", "log": log}
    if o.get("status") in CLOSED:      # 이미 닫힌 주문은 정정·취소하지 않는다
        return {"status": "PARTIAL_CANCELED" if fq > 0 else "CANCELED", "filled_qty": float(fq),
                "avg_price": float(fp), "method": "지정가", "log": log}

    bid, ask = client.get_best_quotes(sym)
    new_px = ask if side == "BUY" else bid
    too_high = side == "BUY" and new_px and float(new_px) > float(order["limit_price"]) * (1 + MAX_REPRICE_UP)
    if too_high:
        log.append(f"최우선호가 {new_px} 가 승인 지정가 {order['limit_price']} 의 허용폭 초과 → 정정하지 않음")
    if new_px and new_px > 0 and not too_high:
        # 정정 전에 원주문 체결분 보존
        kept_q, kept_p = fq, fp
        if kept_q > 0:
            log.append(f"원주문 부분체결 보존: {kept_q}주 @ {kept_p} (금액 {kept_q * kept_p})")
        m = client.modify_order(oid, new_px)
        old_oid, oid = oid, m.get("orderId")
        if not oid:
            raise KeyError("정정 응답에 orderId 없음")
        track.update(oid=oid, kept_q=kept_q, kept_p=kept_p)      # 정정 성공 뒤에만: 실패하면 원주문 조회가 체결분을 다시 준다
        log.append(f"3분 미체결 → 최우선호가 {new_px} 로 정정 (newOrderId={oid})")
        q1, p1 = _filled(client.get_order(old_oid))     # 조회와 정정 사이의 원주문 체결까지 확정
        if q1 > kept_q:
            kept_q, kept_p = q1, p1
            track.update(kept_q=kept_q, kept_p=kept_p)
        sleep(wait_second)
        o2 = client.get_order(oid)
        fq2, fp2 = _filled(o2)
        tq, avg = merge_fills(kept_q, kept_p, fq2, fp2)
        if o2.get("status") in TERMINAL_OK:
            return {"status": "FILLED" if _filled(o2)[0] > 0 else "UNKNOWN", "filled_qty": float(tq), "avg_price": float(avg),
                    "method": "지정가→호가정정", "log": log}
        c = client.cancel_order(oid)
        log.append(f"추가 2분 미체결 → 자동 취소 (cancelOrderId={c.get('orderId')})")
        last = client.get_order(oid)
        tq, avg = merge_fills(kept_q, kept_p, *_filled(last))     # 취소 직전 체결 반영
        if tq >= Decimal(str(qty)):
            return {"status": "FILLED", "filled_qty": float(tq), "avg_price": float(avg),
                    "method": "지정가→호가정정", "log": log}
        return {"status": "UNKNOWN" if last.get("status") not in CLOSED - TERMINAL_OK else "PARTIAL_CANCELED" if tq > 0 else "CANCELED",
                "filled_qty": float(tq), "avg_price": float(avg), "method": "지정가→정정→취소", "log": log}

    c = client.cancel_order(oid)
    log.append(f"정정 불가 → 자동 취소 ({c.get('orderId')})")
    last = client.get_order(oid)
    fq, fp = _filled(last)     # 취소 직전 체결 반영
    if fq >= Decimal(str(qty)):
        return {"status": "FILLED", "filled_qty": float(fq), "avg_price": float(fp), "method": "지정가", "log": log}
    return {"status": "UNKNOWN" if last.get("status") not in CLOSED - TERMINAL_OK else "PARTIAL_CANCELED" if fq > 0 else "CANCELED", "filled_qty": float(fq),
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
        for k in ("stop_loss", "stop_sell_submitted", "stop_sell_date", "stop_sell_oid", "stop_sell_tries", "target", "mode", "opened", *trade_journal.META_KEYS):
            if t in old and old[t].get(k) is not None:
                positions[t][k] = old[t][k]
        pending = (state.get("pending_stops") or {}).get(t)
        if pending:
            if not positions[t].get("stop_loss"):    # 갭 하락이면 바로 손절 감시에 걸린다
                positions[t]["stop_loss"] = float(pending)  # 결과를 모르는 매수가 나중에 체결된 경우
            state["pending_stops"].pop(t)
        if positions[t].get("stop_sell_submitted"):
            today = datetime.now(NY).date().isoformat()
            if positions[t].setdefault("stop_sell_date", today) != today:     # 당일(DAY) 주문은 만료: 다시 감시
                del positions[t]["stop_sell_submitted"], positions[t]["stop_sell_date"]
        if float(h["last_price"]) > 0:
            last_prices[t] = float(h["last_price"])
            state.setdefault("last_prices_at", {})[t] = datetime.now(NY).date().isoformat()
    state["positions"] = positions
    state["last_prices"] = last_prices
    ny_today = datetime.now(NY).date().isoformat()
    for t in list(state.get("pending_stops") or {}):     # DAY 주문은 만료: 지난 날짜의 미체결 손절가가 새 매수에 붙지 않게
        if t not in positions and state.setdefault("pending_stop_dates", {}).setdefault(t, ny_today) < ny_today:
            del state["pending_stops"][t], state["pending_stop_dates"][t]
    pos_value = sum(p["qty"] * float(last_prices.get(t, p["avg_price"])) for t, p in positions.items())
    state["cash_usd"] = apply_capital_cap(cash, pos_value, capital_cap) if capital_cap and capital_cap > 0 else cash
    if not state.get("live_initialized"):
        eq = equity(state)
        state.update(initial_capital=eq, peak_equity=eq, prev_equity=eq, qqq_baseline=None,
                     history=[], trades_today=[], live_initialized=True, live_orders_today=0)
    return state


def paper_fill(state: dict, order: dict, mode: str | None = None, check_cash: bool = True) -> dict:
    """가상 체결: 지정가 그대로 전량 체결. check_cash=False 는 이미 체결된 실전 주문을 장부에 옮길 때."""
    t, side = order["ticker"], order["side"].upper()
    qty, px = float(order["qty"]), float(order["limit_price"])
    if not (math.isfinite(qty) and math.isfinite(px) and qty > 0 and px > 0):
        return {"status": "REJECTED", "filled_qty": 0, "avg_price": 0, "method": "모의투자", "log": ["수량/가격 오류"]}
    fee = fees.fee(side, qty, px) if is_paper() else 0.0      # 실전 현금은 계좌 동기화가 맞춘다
    realized = None
    if side == "BUY":
        cost = qty * px
        if check_cash and cost + fee > state["cash_usd"] + 1e-9:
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
    state.setdefault("last_prices_at", {})[t] = datetime.now(NY).date().isoformat()
    extra = {"avg_cost": avg_cost, "realized_pnl": realized} if side == "SELL" else {}
    extra["fee"] = fee
    return {**extra, "status": "FILLED", "filled_qty": qty, "avg_price": px, "method": "모의투자(가상체결)", "log": ["가상 체결"]}


LIMIT_TOLERANCE = 0.002


def price_violations(orders: list[dict]) -> list[str]:
    """지정가 없는 주문은 비중·CVaR·주문금액 검사가 0 으로 계산되므로 집행하지 않는다."""
    bad = []
    for o in orders:
        try:
            px = float(o.get("limit_price"))
        except (TypeError, ValueError):
            px = 0.0
        if not (math.isfinite(px) and px > 0):
            bad.append(f"{o.get('ticker')}: 지정가 없음/오류")
    return bad


def realistic(order: dict, prices: dict) -> tuple[dict, str | None]:
    """모의 체결을 현재가에 맞춘다: 시장에서 벗어난 지정가는 미체결, 체결가는 지정가보다 유리해질 수 없는 쪽으로."""
    px = float(prices.get(order["ticker"]) or 0)
    limit, side = float(order.get("limit_price") or 0), order["side"].upper()
    if not math.isfinite(px) or px <= 0 or limit <= 0:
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
        "ticker": order["ticker"], "side": side, "status": "확인필요" if result.get("status") == "UNKNOWN" else "체결" if qty > 0 else "거부",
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


def _record_vetoes(orders: list, violations: list, mode: str) -> None:
    for o in orders or []:
        if isinstance(o, dict):
            trade_journal.record({"ticker": o.get("ticker") or o.get("symbol"), "side": str(o.get("side", "")).upper(),
                                  "status": "VETO", "qty": o.get("qty"), "price": o.get("limit_price"), "mode": mode,
                                  "reason": "; ".join(violations)})


def red_team_violations(orders: list[dict], data: Path | None = None) -> list[str]:
    """레드팀이 거부한 종목의 매수는 제안서가 무엇이든 막는다. 판정 파일이 깨졌으면 신규 매수 차단.

    요약(anip_brief.json)은 라운드마다 덮어써지므로 pre 거부 캐시·버스 잠금도 함께 본다."""
    buys = [str(o.get("ticker", "")).upper() for o in orders if str(o.get("side", "")).upper() == "BUY"]
    if not buys:
        return []
    data = data or common.DATA
    path = data / "anip_brief.json"
    try:
        import cognitive_round
        import portfolio_constructor  # 선물 기호 → 대용 ETF 대응
        vetoed = {t for t in buys if cognitive_round._round_lock(data / "anip_pre.json", t)}
        if path.exists():
            doc = json.loads(path.read_text(encoding="utf-8"))
            ts = datetime.strptime(str(doc["ts"])[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) - ts <= trade_journal.BRIEF_MAX_AGE:
                vetoed |= {portfolio_constructor._proxy(str(s).upper())[0] for s, r in doc["symbols"].items()
                           if r.get("red_team") == "veto"}
    except Exception:  # noqa: BLE001  판정 불가는 차단
        return ["레드팀 판정 파일 손상: 신규 매수 금지"]
    return [f"{t}: 레드팀 거부 종목은 살 수 없습니다" for t in buys if t in vetoed]


def run(proposal: dict, live: bool = False, client=None, sleep=time.sleep,
        state_path: Path | None = None, market: dict | None = None, now=None, mode: str | None = None) -> dict:
    load_env()
    # 주문 입구: CME 선물 등 토스 미지원 자산은 가상 체결·실전 전송·장부 동기화 전에 거부한다
    unsupported = broker_violations(proposal.get("orders", []))
    if unsupported:
        _record_vetoes(proposal.get("orders", []), unsupported, modes.MODE)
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
        if market.get("data_source") == "SYNTHETIC" and any(str(o.get("side", "")).upper() == "BUY" for o in proposal.get("orders", [])):
            guard.append("시세가 합성(SYNTHETIC) 자료입니다: 실전 신규 매수 차단")
        stale = market_staleness(market, now)
        if stale and any(str(o.get("side", "")).upper() == "BUY" for o in proposal.get("orders", [])):
            guard.append(stale)
        day = f"{datetime.now(NY):%Y%m%d}-"      # 앞선 실행의 결과 미확인 주문은 토스에 걸려 있을 수 있다
        if (any(k.startswith(day) and v.get("unknown") for k, v in (state.get("sent_orders") or {}).items())
                and any(str(o.get("side", "")).upper() == "BUY" for o in proposal.get("orders", []))):
            guard.append("오늘 결과 미확인 주문이 있습니다: 토스에서 확인하기 전 신규 매수 금지")
        if guard:
            _record_vetoes(proposal.get("orders", []), guard, mode)
            return {"executed": False, "results": [],
                    "verdict": {"verdict": "VETO", "violations": guard, "mdd": 0.0, "guard": "live"}}

    verdict = validate_orders(proposal, state, market, today=(now.astimezone(NY) if now.tzinfo else now).date() if now else None, mode=mode)
    blocked = session.guard(proposal.get("orders", []), state) if state_path is None else []
    blocked += price_violations(proposal.get("orders", []))
    if state_path is None:
        blocked += loss_guard.violations(proposal.get("orders", []), state, mode)
        if modes.get_pod() == "micro":
            blocked += loss_guard.day_trade_violations(proposal.get("orders", []), state)
        blocked += engine.violations(proposal.get("orders", []), mode)
        blocked += red_team_violations(proposal.get("orders", []))
        if session.halted_today() and any(str(o.get("side", "")).upper() == "BUY" for o in proposal.get("orders", [])):
            blocked.append("오늘 손실 차단기가 작동했습니다: 당일 신규 매수 금지")
    if blocked:
        verdict = {**verdict, "verdict": "VETO", "violations": [*verdict["violations"], *blocked]}
    if verdict["verdict"] != "APPROVED":
        _record_vetoes(proposal.get("orders", []), verdict["violations"], mode)
        return {"executed": False, "verdict": verdict, "results": []}

    results, unknown = [], False
    # 매도 → 매수 순서로 현금 확보
    for o in sorted(proposal["orders"], key=lambda x: 0 if x["side"].upper() == "SELL" else 1):
        sent = o                  # 주문 ID 는 원래 주문으로 만든다(부가 정보가 중복 방지를 바꾸지 않게)
        meta = trade_journal.provenance(o, o.get("ticker"), market.get("prices", {}).get(o.get("ticker")))
        if o["side"].upper() == "SELL":          # 매도는 팔리는 포지션의 출처를 이어받는다
            held = state["positions"].get(o.get("ticker")) or {}
            meta.update({k: held[k] for k in ("pod", "model_family") if held.get(k) and not o.get(k)})
        o = {**o, **meta}
        if unknown and o["side"].upper() == "BUY":     # 결과를 모르는 주문이 있으면 매수는 더 보내지 않는다
            continue
        if use_live:
            # 같은 날 같은 주문: 체결 없이 닫힌 것만 새 키로 다시 보낸다. 체결·미확정은 다시 보내면 장부가 이중으로 잡힌다
            base = make_client_order_id(sent)
            tried = {k: v for k, v in (state.get("sent_orders") or {}).items() if k[:8] == base[:8]}
            prev = tried.get(base)
            if prev and not prev["empty"]:
                res = {"status": "REJECTED", "filled_qty": 0.0, "avg_price": 0.0, "method": "중복 차단",
                       "log": ["오늘 같은 주문이 이미 체결됐거나 결과 미확정: 다시 보내지 않는다"]}
                results.append({"ticker": o["ticker"], "side": o["side"], **res})
                continue
            n = prev["n"] + 1 if prev else 1
            coid = base if n == 1 else f"{base}-{n}"
            # 전송 전에 주문 수와 손절가를 남긴다: 전송·확인이 실패하거나 프로세스가 죽어도 한도와 손절이 유지된다
            state["live_orders_today"] = int(state.get("live_orders_today", 0)) + 1
            if o["side"].upper() == "BUY" and o.get("stop_loss"):
                state.setdefault("pending_stops", {})[o["ticker"]] = float(o["stop_loss"])
                state.setdefault("pending_stop_dates", {})[o["ticker"]] = datetime.now(NY).date().isoformat()
            state["sent_orders"] = {**tried, base: {"n": n, "empty": False, "unknown": True}}  # 전송 중 죽어도 미확인
            save_state(state, state_path)
            res = execute_with_reconciliation(client, o, sleep=sleep, client_order_id=coid)
            state["sent_orders"][base]["empty"] = res["status"] in ("CANCELED", "REJECTED") and not res["filled_qty"] > 0
            # 실전 체결분을 장부(상태 파일)에도 반영해 리포트/리스크 계산에 쓴다
            if res["filled_qty"] > 0:
                booked = paper_fill(state, {**o, "qty": res["filled_qty"], "limit_price": res["avg_price"]}, mode, check_cash=False)
                if booked.get("avg_cost"):
                    res = {**res, "avg_cost": booked["avg_cost"]}
                if booked.get("status") == "REJECTED":      # 장부가 증권사와 어긋남: 다음 주문을 멈춘다
                    res = {**res, "status": "UNKNOWN", "log": [*res["log"], "장부 반영 실패: 다음 동기화에서 맞춘다", *booked.get("log", [])]}
            state["sent_orders"][base]["unknown"] = res["status"] == "UNKNOWN"
        else:
            o, miss = realistic(o, market.get("prices", {}))
            res = {"status": "REJECTED", "filled_qty": 0, "avg_price": 0, "method": "모의투자", "log": [miss]} if miss else paper_fill(state, o, mode)
        if use_live and res["status"] != "UNKNOWN":
            (state.get("pending_stops") or {}).pop(o["ticker"], None)
        record_trade(state, o, res, mode)
        results.append({"ticker": o["ticker"], "side": o["side"], **res})
        save_state(state, state_path)  # 주문마다 저장: 중간에 죽어도 장부가 남는다
        unknown = unknown or res["status"] == "UNKNOWN"    # 매도(위험 축소)는 계속 보낸다
    for t, p in market.get("prices", {}).items():
        if math.isfinite(float(p)) and float(p) > 0:
            state["last_prices"][t] = p
            asof = market.get("price_asof") or market.get("date")     # 오늘이 아니라 자료의 날짜
            if asof:
                state.setdefault("last_prices_at", {})[t] = str(asof)[:10]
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
        items.append(f"{status_tag('주의' if r['status'] == 'UNKNOWN' else '체결' if filled else '거부')} {r['side']} {r['ticker']} {r['filled_qty']:g}주{price} ({r['status']})")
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
    mtime, raw = Path(a.proposal).stat(), Path(a.proposal).read_bytes()     # 한 번만 읽는다: 집행 내용과 표시가 같아야 한다
    proposal = json.loads(raw.decode("utf-8"))
    if a.auto and not a.live:
        print("--auto 는 --live 와 함께만 사용합니다.")
        return 4
    # 11 이 새로 쓰지 못한 지난 제안서를 다시 집행하지 않는다(매수만 차단, 매도는 위험 축소라 통과)
    age = time.time() - mtime.st_mtime
    if age > PROPOSAL_MAX_AGE_SEC and any(str(o.get("side", "")).upper() == "BUY" for o in proposal.get("orders", [])):
        sells = [o for o in proposal["orders"] if str(o.get("side", "")).upper() == "SELL"]
        print(f"제안서가 {age / 3600:.0f}시간 전 파일이라 매수는 집행하지 않습니다. 새 라운드에서 다시 작성해야 합니다.")
        if not sells:
            return 3
        proposal = {**proposal, "orders": sells}
    if a.live and a.auto:
        ok, why = live_autonomy_status(modes.get_mode())
        if not ok:
            print(f"자동 집행 거부: {why}")
            return 4
    elif a.live and not _confirm_live(proposal):
        print("취소했습니다.")
        return 4
    # 모의에는 멱등 키가 없다: 다시 쓰지 않은 같은 제안서 파일은 한 번만 체결한다(실전은 주문 키로 차단)
    mark_path = DATA / "executed_proposal.json"
    mark = f"{hashlib.sha256(raw).hexdigest()}:{mtime.st_mtime_ns}"
    try:
        with common.ledger_lock():
            try:
                done = json.loads(mark_path.read_text(encoding="utf-8")) if not a.live and mark_path.exists() else []
            except ValueError:
                done = None
            if not isinstance(done, list):     # 체결 표시가 깨지면 매수는 막고 매도(위험 축소)만 통과, 파일은 그대로 둔다
                print(f"{mark_path.name} 을 읽을 수 없어 매수는 집행하지 않습니다. 파일을 확인해 주시기 바랍니다.")
                sells = [o for o in proposal.get("orders", []) if str(o.get("side", "")).upper() == "SELL"]
                if not sells:
                    return 3
                proposal, done = {**proposal, "orders": sells}, None
            if done is not None and mark in done:
                print("이미 체결한 제안서라 다시 집행하지 않습니다. 새 라운드에서 다시 작성해야 합니다.")
                return 3
            if not a.live and done is not None:      # 먼저 남긴다: 집행 중 죽어도 이미 체결한 주문이 다시 나가지 않는다
                common.save_json(mark_path, (done + [mark])[-50:])
            out = run(proposal, live=a.live)
            if not a.live and done is not None and not any(r.get("filled_qty") for r in out.get("results", [])):
                common.save_json(mark_path, done)
    except Exception as e:
        if a.live:
            notify(live_error_notice(e))
        raise
    common.save_json(DATA / "executions.json", out)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if a.live:
        notify(live_result_notice(out))
    return 0 if out.get("executed") else 3


if __name__ == "__main__":
    sys.exit(main())
