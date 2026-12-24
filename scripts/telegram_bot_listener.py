"""텔레그램 양방향 원격 제어 리스너 (long polling).

  /status      NAV·수익률·보유 현황 회신
  /pause       보유 종목은 유지, 신규 주문만 중단 (EMERGENCY_HALT)
  /panic_sell  킬 스위치: 전 보유종목 시장가 전량 청산 + EMERGENCY_HALT 켜기
  /resume      긴급 정지 해제
  /start /pod /stop /now /site /help 는 telegram_session 이 처리한다.
60초마다 손절 워치독(check_stop_losses)이 stop_loss 설정 종목을 감시해 이탈 시 시장가 전량 매도한다.
(손절 매도는 위험 축소 주문이므로 /pause 상태에서도 동작한다.)
TELEGRAM_CHAT_ID 로 등록된 채팅에서 온 명령만 처리한다 (그 외는 무시).
PAPER_TRADING=True 이면 가상 장부에서 청산하고, False 이면 토스증권으로 실제 시장가 매도를 낸다.
"""
from __future__ import annotations

import contextlib
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import modes  # noqa: E402
import session  # noqa: E402
import common  # noqa: E402
import execute_order  # noqa: E402
from safety import NY, make_client_order_id  # noqa: E402
import fees  # noqa: E402
import telegram_session  # noqa: E402
import trade_journal  # noqa: E402
from client_comms import compose, disclaimer, header, money, pct, section, status_tag  # noqa: E402
from common import NAMES, UNIVERSE, equity, is_paper, load_env, load_state, save_state  # noqa: E402
from execute_order import record_trade, sync_live_state  # noqa: E402
from send_telegram import split_message  # noqa: E402


def _message(title: str, *blocks: str) -> str:
    return compose(header(title, paper=is_paper(), pod=session.pod_label()), *blocks)


def status_text(state: dict, live_holdings: list | None = None, live_cash: float | None = None, note: str = "") -> str:
    prices = state.get("last_prices", {})
    rows = []                                        # (종목, 수량, 평단, 현재가, 평가액)
    if live_holdings is not None:
        cash = live_cash if live_cash is not None else state["cash_usd"]
        for h in live_holdings:
            qty, avg, px = float(h["quantity"]), float(h["avg_price"]), float(h["last_price"])
            rows.append((h["symbol"], qty, avg, px, float(h["market_value"]) or qty * px))
        total = cash + sum(r[4] for r in rows)
    else:
        cash = state["cash_usd"]
        total = equity(state, prices)
        for t, p in state["positions"].items():
            px = float(prices.get(t, p["avg_price"]))
            rows.append((t, p["qty"], p["avg_price"], px, p["qty"] * px))
    init, prev = float(state["initial_capital"]), float(state.get("prev_equity") or 0)
    held = []
    for t, qty, avg, px, value in rows:
        stop = float((state["positions"].get(t) or {}).get("stop_loss") or 0)
        cushion = f"손절 여유 {pct((px - stop) / px * 100, signed=True)} (손절가 {money(stop)})" if stop and px else "손절가 자료 없음"
        held.append(f"{t} {qty:g}주 · {money(avg)} → {money(px)}\n"
                    f"  · 평가손익 {money((px - avg) * qty, signed=True)} ({pct((px / avg - 1) * 100 if avg else None)})"
                    f" · 비중 {pct(value / total * 100 if total else None, signed=False, digits=1)}\n"
                    f"  · {cushion}")
    halted = state.get("emergency_halt")
    ratio = (f"현금 {pct(cash / total * 100, signed=False, digits=1)} / 투자 {pct((total - cash) / total * 100, signed=False, digits=1)}"
             if total else "현금·투자 비율 자료 없음")
    return _message("포트폴리오 현황", "주인님, 현재 포트폴리오를 보고드립니다.",
                    section("위험 통제", f"주문 {status_tag('차단') + ' 긴급 정지 활성' if halted else status_tag('정상') + ' 정지 없음'}",
                            f"활성 편성 {session.pod_label()}"),
                    section("성과", f"NAV {money(total)}",
                            f"일간 {pct((total / prev - 1) * 100 if prev else None)} · 누적 {pct((total / init - 1) * 100 if init else None)}",
                            f"현금 {money(cash)}", ratio),
                    section(f"보유 종목 {len(held)}건", *(held or ["보유 종목 없음"])),
                    note, disclaimer())


STALE_AFTER = 600                              # 서버가 꺼져 있던 동안 쌓인 명령의 기준(초)
STALE_OK = {"/pause", "/stop", "/help", "/now", "/status"}   # 늦게 실행해도 위험하지 않은 것


def stale_command(msg: dict, now: float | None = None) -> str | None:
    """오래전에 보낸 /start·/panic_sell 등이 서버를 켜는 순간 실행되지 않게 한다. 무시할 때 답할 문구."""
    words = str(msg.get("text") or "").split()
    sent = float(msg.get("date") or 0)
    if not words or not sent or (now or time.time()) - sent <= STALE_AFTER:
        return None
    cmd = words[0].split("@")[0].lower()
    korean = telegram_session.korean_command(msg.get("text"))
    if korean in ("서버켜", "시연시작"):
        cmd = korean
    elif cmd in STALE_OK or not cmd.startswith("/"):
        return None
    return _message("지시 처리 결과", f"주인님, {status_tag('거부')} 송신 후 10분이 지난 {cmd} 명령은 실행하지 않았습니다.",
                    section("다음 조치", "지금도 필요하시면 다시 보내 주시기 바랍니다"))


def panic_sell(state: dict, client=None, paper: bool | None = None) -> dict:
    """전량 시장가 청산 후 EMERGENCY_HALT. 청산 실패 종목도 결과에 남긴다."""
    paper = is_paper() if paper is None else paper
    results = []
    state["emergency_halt"] = True  # 먼저 정지를 걸어 추가 주문을 막는다
    save_state(state)
    if paper:
        for t, p in list(state["positions"].items()):
            px = float(state.get("last_prices", {}).get(t, p["avg_price"]))
            state["cash_usd"] += p["qty"] * px
            results.append({"ticker": t, "qty": p["qty"], "status": "PAPER_FILLED", "price": px})
            record_trade(state, {"ticker": t, "side": "SELL", "reason": "전량 청산(panic_sell)"},
                         {"filled_qty": p["qty"], "avg_price": px, "avg_cost": p["avg_price"], "method": "전량청산(모의)"})
            del state["positions"][t]
    else:
        if client is None:
            from toss_api_client import TossClient
            client = TossClient()
        scope_all = os.getenv("PANIC_SCOPE", "universe").strip().lower() == "all"
        known = modes.all_known_symbols()
        for h in client.get_holdings():
            qty = h["quantity"]
            if qty <= 0 or (not scope_all and h["symbol"] not in known):
                continue  # 기본: 운용 유니버스 종목만 청산 (다른 보유 종목은 건드리지 않음)
            try:
                r = client.place_order(h["symbol"], "SELL", f"{qty:f}".rstrip("0").rstrip("."), "MARKET")
                results.append({"ticker": h["symbol"], "qty": float(qty), "status": "SUBMITTED", "orderId": r.get("orderId")})
                trade_journal.record({"ticker": h["symbol"], "side": "SELL", "status": "접수", "qty": float(qty),
                                      "method": "전량청산(시장가)", "reason": "panic_sell"})
            except Exception as e:  # 한 종목 실패가 나머지 청산을 막지 않게
                results.append({"ticker": h["symbol"], "qty": float(qty), "status": f"FAILED: {e}"})
    save_state(state)
    return {"halted": True, "results": results}


WATCHDOG_INTERVAL = 60


def _qty_str(q: float) -> str:
    return str(int(q)) if float(q).is_integer() else f"{q:f}".rstrip("0").rstrip(".")


def fetch_prices(symbols: list[str], paper: bool, client=None) -> dict[str, float]:
    """현재가 조회. 모의투자=yfinance, 실전=토스 /prices. 실패한 종목은 결과에서 빠진다."""
    out: dict[str, float] = {}
    if paper:
        import yfinance as yf
        for t in symbols:
            try:
                px = float(yf.Ticker(t).fast_info["last_price"])
                if px > 0:
                    out[t] = px
            except Exception as e:
                print(f"[watchdog] {t} 시세 조회 실패: {e}", file=sys.stderr)
    else:
        for t, px in client.get_prices(symbols).items():
            if float(px) > 0:
                out[t] = float(px)
    return out


def check_stop_losses(client=None, paper: bool | None = None, price_fn=None) -> list[str]:
    """stop_loss 가 설정된 보유 종목의 현재가가 손절가 이하이면 시장가 전량 매도하고 알림 문구 목록을 반환."""
    paper = is_paper() if paper is None else paper
    with common.ledger_lock():                  # 세션 감시·주문 집행과 동시에 장부를 고치지 않는다
        try:
            return _check_stop_losses(client, paper, price_fn)
        except common.LedgerCorrupt:
            return [LEDGER_ALERT]


# 토스 상태 문자열은 실계좌 미확인. 목록에 없으면 기존처럼 다음 뉴욕 날짜에 해제된다
STOP_SELL_DONE = {"FILLED", "CANCELED", "REJECTED", "EXPIRED"}


def _release_finished_stop_sells(client, state: dict) -> None:
    """손절 매도 주문이 끝났으면(부분 체결·거부·취소 포함) 플래그를 풀어 남은 수량을 다시 감시한다."""
    for t, p in state["positions"].items():
        if not (p.get("stop_sell_submitted") and p.get("stop_sell_oid")):
            continue
        try:
            status = client.get_order(p["stop_sell_oid"]).get("status")
        except Exception as e:      # 모르면 그대로 둔다(중복 매도 방지)
            print(f"[watchdog] {t} 손절 주문 조회 실패: {type(e).__name__}", file=sys.stderr)
            continue
        if status in STOP_SELL_DONE:
            p["stop_sell_tries"] = int(p.get("stop_sell_tries", 0)) + 1      # 같은 수량 재전송도 새 멱등 키
            for k in ("stop_sell_submitted", "stop_sell_date", "stop_sell_oid"):
                p.pop(k, None)


def _check_stop_losses(client, paper: bool, price_fn) -> list[str]:
    state = load_state()
    if not paper:
        if client is None:
            from toss_api_client import TossClient
            client = TossClient()
        _release_finished_stop_sells(client, state)     # 동기화보다 먼저: 잔고가 주문 상태보다 오래되지 않게
        try:
            sync_live_state(client, state)  # 실계좌 기준으로 감시
        except Exception as e:
            print(f"[watchdog] 실계좌 동기화 실패, 이번 주기 건너뜀: {e}", file=sys.stderr)
            return []
    targets = {t: p for t, p in state["positions"].items() if p.get("stop_loss") and not p.get("stop_sell_submitted")}
    if not targets:
        if not paper:
            save_state(state)
        return []
    try:
        prices = (price_fn or (lambda syms: fetch_prices(syms, paper, client)))(list(targets))
    except Exception as e:
        print(f"[watchdog] 시세 조회 실패, 이번 주기 건너뜀: {e}", file=sys.stderr)
        return []

    alerts = []
    for t, p in targets.items():
        px = prices.get(t)
        if px is None or float(px) > float(p["stop_loss"]):
            continue
        px, qty, stop = float(px), p["qty"], float(p["stop_loss"])
        name = f"{t} ({NAMES.get(t, t)})"
        if paper:                               # 세션과 같은 계산: 미끄러짐과 수수료를 뺀다
            mode = modes.position_mode(p)
            order = {"ticker": t, "side": "SELL", "qty": qty, "limit_price": fees.slipped("SELL", px), "reason": "자동 손절"}
            res = {**execute_order.paper_fill(state, order, mode), "method": "자동손절(모의 시장가)"}
            pnl = res.get("realized_pnl") or 0
            record_trade(state, order, res, mode)
            alerts.append(session.exit_notice(ticker=name, why="손절", qty=qty, price=res.get("avg_price"), pnl=pnl,
                                              cash=state["cash_usd"], stop=stop, note=f"감지 현재가 {money(px)} · 모의 시장가 전량 매도"))
        else:
            try:
                # 같은 날 같은 손절은 같은 ID: 시간 초과 뒤 재시도해도 서버가 중복을 막는다
                key = {"ticker": t, "side": "SELL", "qty": qty}
                if p.get("stop_sell_tries"):
                    key["limit_price"] = f"retry{p['stop_sell_tries']}"
                oid = make_client_order_id(key)
                r = client.place_order(t, "SELL", _qty_str(qty), "MARKET", client_order_id=oid)
                p["stop_sell_submitted"] = True  # 중복 주문 방지 (체결 후 동기화로 종목이 사라짐)
                p["stop_sell_date"] = datetime.now(NY).date().isoformat()
                p["stop_sell_oid"] = (r or {}).get("orderId")
                trade_journal.record({"ticker": t, "side": "SELL", "status": "접수", "qty": qty, "price": px,
                                      "method": "자동손절(시장가)", "reason": "자동 손절"})
                alerts.append(session.exit_notice(
                    ticker=name, why="손절", qty=qty, price=None, pnl=None, cash=None, stop=stop, filled=False,
                    note=f"감지 현재가 {money(px)} · 시장가 매도 접수 (orderId {r.get('orderId')}), 체결은 /status 로 확인"))
            except Exception as e:
                alerts.append(_message("위험통제 집행 통지",
                                       f"주인님, {status_tag('비상')} 자동 손절 집행에 실패했습니다.",
                                       section("집행 내역", f"{name} {qty:g}주", f"손절가 {money(stop)} / 감지 현재가 {money(px)}", f"오류 {e}"),
                                       section("다음 조치", "다음 감시 주기에 재시도합니다", "필요 시 /panic_sell")))
    save_state(state)
    return alerts


def panic_notice(results: list[dict]) -> str:
    items, recovered = [], 0.0
    for r in results:
        if r["status"] == "PAPER_FILLED":
            amount = r["qty"] * r["price"]
            recovered += amount
            items.append(f"{status_tag('체결')} {r['ticker']} {r['qty']:g}주 @ {money(r['price'])} · 회수 {money(amount)}")
        elif r["status"] == "SUBMITTED":
            items.append(f"{status_tag('주의')} {r['ticker']} {r['qty']:g}주 시장가 매도 접수 (체결 미확인)")
        else:
            items.append(f"{status_tag('거부')} {r['ticker']} {r['qty']:g}주 청산 실패 · {r['status']}")
    if any(r["status"] == "PAPER_FILLED" for r in results):
        total = f"회수 금액 합계 {money(recovered)}"
    else:
        total = "회수 금액: 체결 확인 후 /status 로 확인해 주시기 바랍니다" if results else None
    return _message("비상 청산 결과",
                    f"주인님, {status_tag('비상')} 비상 정지(EMERGENCY_HALT)를 활성화하고 청산을 집행했습니다.",
                    section("위험 통제", "신규 주문 " + status_tag("차단")),
                    section("청산 내역", *(items or ["청산할 보유 종목 없음"]), total),
                    section("다음 조치", "/status 로 잔고 확인", "주문 재개는 /resume"))


LEDGER_ALERT = "[긴급] 주인님, 장부 파일이 손상되어 명령과 손절 감시를 수행하지 못했습니다. 주문은 차단 상태입니다. 백업 복구와 계좌 직접 확인이 필요합니다."


def handle_command(text: str, client=None) -> str:
    words = (text or "").split()
    writes = bool(words) and words[0].split("@")[0].lower() in ("/panic_sell", "/pause", "/resume")
    try:
        # 잠금은 여기 한 곳: 텔레그램·웹 어느 경로든 집행 중인 주문의 저장이 정지를 덮어쓰지 못한다
        with common.ledger_lock() if writes else contextlib.nullcontext():
            return _handle_command(text, client)
    except common.LedgerCorrupt:
        return LEDGER_ALERT


def _handle_command(text: str, client=None) -> str:
    cmd = (text or "").strip().split()[0].split("@")[0].lower() if text else ""
    reply = telegram_session.handle(text)
    if reply is not None:
        return reply
    state = load_state()
    if cmd == "/status":
        if not is_paper():
            try:
                client = client or __import__("toss_api_client").TossClient()
                return status_text(state, client.get_holdings(), float(client.get_usd_buying_power()))
            except Exception as e:
                return status_text(state, note=f"{status_tag('주의')} 실시간 조회에 실패하여 장부 기준입니다: {e}")
        return status_text(state)
    if cmd == "/panic_sell":
        return panic_notice(panic_sell(state, client)["results"])
    if cmd == "/pause":
        state["emergency_halt"] = True
        save_state(state)
        return _message("주문 중단 확인", f"주인님, {status_tag('차단')} 신규 주문을 중단했습니다.",
                        section("위험 통제", "보유 종목은 유지합니다", "중단 중에도 손절 보호는 유지합니다 (손절 매도는 집행)"),
                        section("다음 조치", "재개 /resume · 전량 청산 /panic_sell"))
    if cmd == "/resume":
        state["emergency_halt"] = False
        save_state(state)
        return _message("주문 재개 확인", f"주인님, {status_tag('승인')} 긴급 정지를 해제하고 주문을 재개합니다.",
                        section("위험 통제", "손실 한도와 손절 규칙은 그대로 적용합니다"))
    return telegram_session.help_text()


def process_message(msg: dict, chat_id: str, reply) -> None:
    if str((msg.get("chat") or {}).get("id")) != chat_id:
        return  # 인가되지 않은 채팅 무시
    old = stale_command(msg)
    if old:
        reply(old)
        return
    reply(handle_command(msg.get("text", "")))


def run_listener() -> None:
    load_env()
    token, chat_id = os.getenv("TELEGRAM_BOT_TOKEN"), str(os.getenv("TELEGRAM_CHAT_ID", ""))
    if not token or not chat_id:
        sys.exit("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 를 .env 에 설정하세요.")
    api = f"https://api.telegram.org/bot{token}"
    offset = None
    last_check = 0.0
    ledger_alerted = False
    print(f"리스너 시작 ({'모의투자' if is_paper() else '⚠️ 실전'}) — chat_id {chat_id} 만 허용, 손절 워치독 {WATCHDOG_INTERVAL}초 주기")
    # 시작 안내는 services.py 의 서버 켜짐 메시지 한 통에 담는다.

    def reply(text: str):
        for part in split_message(text):
            requests.post(f"{api}/sendMessage", data={"chat_id": chat_id, "text": part}, timeout=15)

    while True:
        try:
            wait = int(max(1, min(30, WATCHDOG_INTERVAL - (time.monotonic() - last_check))))
            r = requests.get(f"{api}/getUpdates", params={"timeout": wait, "offset": offset}, timeout=wait + 10).json()
            for u in r.get("result", []):
                offset = u["update_id"] + 1
                process_message(u.get("message") or {}, chat_id, reply)
            if time.monotonic() - last_check >= WATCHDOG_INTERVAL:
                last_check = time.monotonic()
                alerts = check_stop_losses()
                for alert in alerts:
                    if alert != LEDGER_ALERT or not ledger_alerted:     # 손상 알림은 한 번만
                        reply(alert)
                ledger_alerted = LEDGER_ALERT in alerts
        except Exception as e:
            print("listener error:", re.sub(r"bot\d+:[\w-]+", "bot<redacted>", str(e)), file=sys.stderr)
            time.sleep(5)


if __name__ == "__main__":
    run_listener()
