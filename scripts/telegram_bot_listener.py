"""텔레그램 양방향 원격 제어 리스너 (long polling).

  /status      계좌 현황 즉시 회신
  /pause       보유 종목은 유지, 신규 주문만 중단 (EMERGENCY_HALT)
  /panic_sell  킬 스위치: 전 보유종목 시장가 전량 청산 + EMERGENCY_HALT 켜기
  /resume      긴급 정지 해제
  /codev_status, /codev_stop   Gemini x Claude 공동개발 루프 상태·중지
60초마다 손절 워치독(check_stop_losses)이 stop_loss 설정 종목을 감시해 이탈 시 시장가 전량 매도한다.
(손절 매도는 위험 축소 주문이므로 /pause 상태에서도 동작한다.)
TELEGRAM_CHAT_ID 로 등록된 채팅에서 온 명령만 처리한다 (그 외는 무시).
PAPER_TRADING=True 이면 가상 장부에서 청산하고, False 이면 토스증권으로 실제 시장가 매도를 낸다.
"""
from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import modes  # noqa: E402
import common  # noqa: E402
import execute_order  # noqa: E402
import fees  # noqa: E402
import telegram_session  # noqa: E402
import trade_journal  # noqa: E402
from common import NAMES, UNIVERSE, equity, is_paper, load_env, load_state, save_state  # noqa: E402
from execute_order import record_trade, sync_live_state  # noqa: E402
from send_telegram import split_message  # noqa: E402


def status_text(state: dict, live_holdings: list | None = None, live_cash: float | None = None) -> str:
    prices = state.get("last_prices", {})
    lines = []
    if live_holdings is not None:
        cash = live_cash if live_cash is not None else state["cash_usd"]
        total = cash
        for h in live_holdings:
            mv = float(h["market_value"]) or float(h["quantity"]) * float(h["last_price"])
            total += mv
            lines.append(f"{h['symbol']} {float(h['quantity']):g}주 @ ${float(h['avg_price']):,.2f}→${float(h['last_price']):,.2f} "
                         f"({float(h['pnl_rate']) * 100:+.2f}%)")
    else:
        cash = state["cash_usd"]
        total = equity(state, prices)
        for t, p in state["positions"].items():
            px = float(prices.get(t, p["avg_price"]))
            lines.append(f"{t} {p['qty']:g}주 @ ${p['avg_price']:,.2f}→${px:,.2f} ({(px / p['avg_price'] - 1) * 100:+.2f}%)")
    init = float(state["initial_capital"])
    head = [
        f"📟 /status ({'모의투자' if is_paper() else '실전'}, {modes.MODES[modes.get_mode()]['ko']})",
        f"총자산 ${total:,.2f} | 누적 {(total / init - 1) * 100:+.2f}%",
        f"USD 예수금 ${cash:,.2f}",
        f"긴급정지: {'🚨 ON' if state.get('emergency_halt') else 'OFF'}",
        "",
    ]
    return "\n".join(head + (lines or ["보유 종목 없음"]))


STALE_AFTER = 600                              # 서버가 꺼져 있던 동안 쌓인 명령의 기준(초)
STALE_OK = {"/pause", "/stop", "/help", "/now", "/status", "/codev_status", "/codev_stop"}   # 늦게 실행해도 위험하지 않은 것


def stale_command(msg: dict, now: float | None = None) -> str | None:
    """오래전에 보낸 /start·/panic_sell 등이 서버를 켜는 순간 실행되지 않게 한다. 무시할 때 답할 문구."""
    words = str(msg.get("text") or "").split()
    sent = float(msg.get("date") or 0)
    if not words or not sent or (now or time.time()) - sent <= STALE_AFTER:
        return None
    cmd = words[0].split("@")[0].lower()
    if cmd in STALE_OK or not cmd.startswith("/"):
        return None
    return f"⏳ 주인님, 서버가 꺼져 있던 때의 {cmd} 명령은 실행하지 않았습니다. 지금도 원하시면 다시 보내 주십시오."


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
                continue  # 기본: 봇 유니버스 12종목만 청산 (다른 보유 종목은 건드리지 않음)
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
        return _check_stop_losses(client, paper, price_fn)


def _check_stop_losses(client, paper: bool, price_fn) -> list[str]:
    state = load_state()
    if not paper:
        if client is None:
            from toss_api_client import TossClient
            client = TossClient()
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
        head = f"🚨 [자동 손절 집행] {t} ({NAMES.get(t, t)}) {qty:g}주\n손절가 ${stop:,.2f} ≥ 현재가 ${px:,.2f}"
        pnl = (px - p["avg_price"]) * qty
        if paper:                               # 세션과 같은 계산: 미끄러짐과 수수료를 뺀다
            mode = modes.position_mode(p)
            order = {"ticker": t, "side": "SELL", "qty": qty, "limit_price": fees.slipped("SELL", px), "reason": "자동 손절"}
            res = {**execute_order.paper_fill(state, order, mode), "method": "자동손절(모의 시장가)"}
            pnl = res.get("realized_pnl") or 0
            record_trade(state, order, res, mode)
            alerts.append(f"{head}\n모의 시장가 전량 매도 | 예상 손익 {'+' if pnl >= 0 else '-'}${abs(pnl):,.2f}")
        else:
            try:
                r = client.place_order(t, "SELL", _qty_str(qty), "MARKET")
                p["stop_sell_submitted"] = True  # 중복 주문 방지 (체결 후 동기화로 종목이 사라짐)
                trade_journal.record({"ticker": t, "side": "SELL", "status": "접수", "qty": qty, "price": px,
                                      "method": "자동손절(시장가)", "reason": "자동 손절"})
                alerts.append(f"{head}\n시장가 전량 매도 접수 (orderId {r.get('orderId')}) | 체결은 /status 로 확인")
            except Exception as e:
                alerts.append(f"{head}\n⚠️ 매도 주문 실패: {e}\n다음 주기에 재시도합니다. 필요 시 /panic_sell")
    save_state(state)
    return alerts


def handle_command(text: str, client=None) -> str:
    cmd = (text or "").strip().split()[0].split("@")[0].lower() if text else ""
    reply = telegram_session.handle(text)
    if reply is not None:
        return reply
    if cmd in ("/codev_status", "/codev_stop"):          # 공동개발 루프: 상태 조회와 중지만 (시작·되돌리기는 터미널)
        import ai_co_dev
        return ai_co_dev.status_text() if cmd == "/codev_status" else ai_co_dev.request_stop()
    state = load_state()
    if cmd == "/status":
        if not is_paper():
            try:
                client = client or __import__("toss_api_client").TossClient()
                return status_text(state, client.get_holdings(), float(client.get_usd_buying_power()))
            except Exception as e:
                return status_text(state) + f"\n⚠️ 실시간 조회 실패, 장부 기준: {e}"
        return status_text(state)
    if cmd == "/panic_sell":
        out = panic_sell(state, client)
        lines = ["🚨 PANIC SELL 실행 — EMERGENCY_HALT ON (추가 매매 전면 중단)"]
        for r in out["results"]:
            lines.append(f"• {r['ticker']} {r['qty']:g}주 → {r['status']}")
        if not out["results"]:
            lines.append("• 청산할 보유 종목 없음")
        lines.append("해제: /resume")
        return "\n".join(lines)
    if cmd == "/pause":
        state["emergency_halt"] = True
        save_state(state)
        return "⏸️ 신규 주문 중단 (EMERGENCY_HALT ON) — 보유 종목은 유지, 손절 감시는 계속됩니다.\n재개: /resume | 전량 청산: /panic_sell"
    if cmd == "/resume":
        state["emergency_halt"] = False
        save_state(state)
        return "✅ 긴급 정지 해제 — 매매 재개 가능"
    return "명령어:\n/status — 계좌 현황\n/pause — 신규 주문만 중단(보유 유지)\n/panic_sell — 전량 시장가 청산 + 매매 중단\n/resume — 중단 해제\n/codev_status — 공동개발 상태\n/codev_stop — 공동개발 중지"


def run_listener() -> None:
    load_env()
    token, chat_id = os.getenv("TELEGRAM_BOT_TOKEN"), str(os.getenv("TELEGRAM_CHAT_ID", ""))
    if not token or not chat_id:
        sys.exit("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 를 .env 에 설정하세요.")
    api = f"https://api.telegram.org/bot{token}"
    offset = None
    last_check = 0.0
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
                msg = u.get("message") or {}
                if str((msg.get("chat") or {}).get("id")) != chat_id:
                    continue  # 인가되지 않은 채팅 무시
                old = stale_command(msg)
                if old:
                    reply(old)
                    continue
                if str(msg.get("text", "")).split("@")[0].strip().lower() in ("/panic_sell", "/pause", "/resume"):
                    with common.ledger_lock():
                        answer = handle_command(msg.get("text", ""))
                else:
                    answer = handle_command(msg.get("text", ""))
                reply(answer)
            if time.monotonic() - last_check >= WATCHDOG_INTERVAL:
                last_check = time.monotonic()
                for alert in check_stop_losses():
                    reply(alert)
        except Exception as e:
            print("listener error:", re.sub(r"bot\d+:[\w-]+", "bot<redacted>", str(e)), file=sys.stderr)
            time.sleep(5)


if __name__ == "__main__":
    run_listener()
