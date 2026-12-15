"""선물 모의 장부: 검증(futures_risk) 승인 뒤에만 체결하고, 청산·손절·전량정리를 처리한다.

모의 전용이다. 실전 모드(PAPER_TRADING=False)에서는 어떤 함수도 체결하지 않는다.
선물 포지션은 state["futures"] 에 두고 주식 장부 함수(common.equity 등)는 바꾸지 않는다.
실현손익은 cash_usd 에 반영하고, 미실현은 equity_with_futures 에서만 더한다. 증거금은 현금에서 빼지 않고 사용률로만 센다.

  python scripts/futures_book.py status
  python scripts/futures_book.py open MNQ BUY 2 --price 26400 --stop 26300 --target 26600 --expiry 2027-03-19
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import futures_risk as fr  # noqa: E402

FEE_PER_CONTRACT = {"MNQ": 0.5, "NQ": 2.5}      # 한 방향 수수료 가정값(실제 확인 필요)
SLIPPAGE_PTS = {"MNQ": 1.0, "NQ": 1.0}          # 손절 체결 시 불리하게 밀리는 포인트(가정)


def _sign(side: str) -> int:
    return 1 if side == "BUY" else -1


def unrealized(state: dict, prices: dict) -> float:
    total = 0.0
    for f in state.get("futures") or []:
        px = float(prices.get(f["symbol"], f["entry"]))
        total += (px - f["entry"]) * _sign(f["side"]) * f["qty"] * fr.CONTRACTS[f["symbol"]]["mult"]
    return total


def equity_with_futures(state: dict, prices: dict | None = None) -> float:
    prices = {**state.get("futures_prices", {}), **(prices or {})}
    return common.equity(state) + unrealized(state, prices)


def _guard() -> str | None:
    return None if common.is_paper() else "실전 모드에서는 선물 주문을 체결하지 않습니다(모의 전용)."


def open_position(state: dict, order: dict, today: date | None = None) -> dict:
    """order: futures_risk.validate_futures 와 같은 형식. 승인돼야만 체결한다."""
    why = _guard()
    if why:
        return {"status": "REJECTED", "log": [why], "verdict": "VETO"}
    sym = str(order.get("symbol", "")).upper()
    fut = state.setdefault("futures", [])
    held = next((f for f in fut if f["symbol"] == sym), None)
    if held and held["side"] != order.get("side"):
        return {"status": "REJECTED", "log": [f"{sym} 반대 방향 보유 중: 먼저 청산하세요"], "verdict": "VETO"}
    verdict = fr.validate_futures({**order, "symbol": sym}, state, equity_with_futures(state), today)
    if verdict["verdict"] != "APPROVED":
        return {"status": "REJECTED", "log": verdict["violations"], "verdict": "VETO", "check": verdict}
    qty, px = int(order["qty"]), float(order["limit_price"])
    fee = FEE_PER_CONTRACT[sym] * qty
    state["cash_usd"] -= fee
    if held:
        tot = held["qty"] + qty
        held["entry"] = (held["entry"] * held["qty"] + px * qty) / tot
        held["qty"] = tot
        held["stop"], held["target"] = float(order["stop_loss"]), float(order["target"])
        held["fees"] = round(held.get("fees", 0) + fee, 4)
    else:
        fut.append({"symbol": sym, "side": order["side"], "qty": qty, "entry": px, "stop": float(order["stop_loss"]),
                    "target": float(order["target"]), "expiry": str(order["expiry"])[:10], "fees": round(fee, 4),
                    "opened": (today or date.today()).isoformat()})
    state.setdefault("futures_prices", {})[sym] = px
    return {"status": "FILLED", "filled_qty": qty, "avg_price": px, "fee": fee, "verdict": "APPROVED", "check": verdict,
            "log": ["선물 가상 체결(모의)"]}


def close_position(state: dict, symbol: str, px: float, qty: int | None = None, reason: str = "청산") -> dict:
    """청산은 검증 없이 항상 허용한다(위험을 줄이는 방향이므로)."""
    why = _guard()
    if why:
        return {"status": "REJECTED", "log": [why]}
    fut = state.get("futures") or []
    f = next((x for x in fut if x["symbol"] == symbol), None)
    if not f:
        return {"status": "REJECTED", "log": [f"{symbol} 보유 없음"]}
    q = int(qty or f["qty"])
    if q < 1 or q > f["qty"]:
        return {"status": "REJECTED", "log": [f"청산 수량 {q} 이 보유 {f['qty']} 를 넘거나 0 이하"]}
    mult = fr.CONTRACTS[symbol]["mult"]
    fee = FEE_PER_CONTRACT[symbol] * q
    gross = (px - f["entry"]) * _sign(f["side"]) * q * mult
    realized = round(gross - fee - f.get("fees", 0) * q / f["qty"], 4)
    state["cash_usd"] += gross - fee
    f["fees"] = round(f.get("fees", 0) * (f["qty"] - q) / f["qty"], 4)
    f["qty"] -= q
    if f["qty"] == 0:
        fut.remove(f)
    state.setdefault("futures_prices", {})[symbol] = px
    return {"status": "FILLED", "filled_qty": q, "avg_price": px, "realized_pnl": realized, "fee": fee, "reason": reason,
            "log": ["선물 가상 청산(모의)"]}


def check_stops(state: dict, prices: dict) -> list[dict]:
    """시세가 손절·목표에 닿았으면 청산한다. 갭으로 손절가를 넘어 시작하면 더 불리한 현재가로 체결한다."""
    out = []
    for f in list(state.get("futures") or []):
        px = prices.get(f["symbol"])
        if px is None:
            continue
        px = float(px)
        sl = _sign(f["side"])
        slip = SLIPPAGE_PTS[f["symbol"]]
        if (px - f["stop"]) * sl <= 0:                         # 손절 닿음
            fill = min(px, f["stop"] - slip) if sl > 0 else max(px, f["stop"] + slip)
            r = close_position(state, f["symbol"], fill, reason="손절")
        elif (px - f["target"]) * sl >= 0:                     # 목표 닿음
            r = close_position(state, f["symbol"], f["target"], reason="목표")
        else:
            continue
        out.append({"symbol": f["symbol"], **r})
    for f in state.get("futures") or []:
        if f["symbol"] in prices:
            state.setdefault("futures_prices", {})[f["symbol"]] = float(prices[f["symbol"]])
    return out


def flatten_all(state: dict, prices: dict, reason: str = "전량 정리") -> list[dict]:
    out = []
    for f in list(state.get("futures") or []):
        px = float(prices.get(f["symbol"], f["entry"]))
        out.append({"symbol": f["symbol"], **close_position(state, f["symbol"], px, reason=reason)})
    return out


YAHOO = {"MNQ": "MNQ=F", "NQ": "NQ=F"}


def guard_cycle(state: dict, prices: dict, day_ret: float | None, breaker: float, now_date: date | None = None) -> list[dict]:
    """한 주기 점검: 가격 갱신 → 손절·목표 → (차단기·증거금 80%·만기 임박이면) 전량 정리.
    prices 는 {"MNQ": 값}. 청산은 항상 허용이라 검증을 거치지 않는다."""
    if _guard() or not state.get("futures"):
        return []
    out = check_stops(state, prices)
    if not state.get("futures"):
        return out
    eq = equity_with_futures(state, prices)
    why = None
    if day_ret is not None and day_ret <= -breaker:
        why = f"손실 차단기(당일 {day_ret:.1%})"
    elif fr.flatten_needed(state["futures"], eq):
        why = "증거금 사용률 80% 초과"
    else:
        today = now_date or date.today()
        if any(fr._bdays(datetime.strptime(f["expiry"], "%Y-%m-%d").date(), today) <= 1 for f in state["futures"]):
            why = "만기 임박(1거래일 이내)"
    if why:
        out += flatten_all(state, {**state.get("futures_prices", {}), **prices}, reason=why)
    return out


def status(state: dict, prices: dict | None = None) -> dict:
    prices = {**state.get("futures_prices", {}), **(prices or {})}
    eq = equity_with_futures(state, prices)
    fut = state.get("futures") or []
    used = fr.margin_used_usd(fut)
    return {"equity": round(eq, 2), "unrealized": round(unrealized(state, prices), 2), "positions": len(fut),
            "margin_used_pct": round(used / eq, 4) if eq > 0 else None, "flatten_needed": fr.flatten_needed(fut, eq),
            "open_stop_loss_usd": round(fr.open_risk_usd(fut), 2)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    o = sub.add_parser("open")
    o.add_argument("symbol"); o.add_argument("side", choices=["BUY", "SELL"]); o.add_argument("qty", type=int)
    o.add_argument("--price", type=float, required=True); o.add_argument("--stop", type=float, required=True)
    o.add_argument("--target", type=float, required=True); o.add_argument("--expiry", required=True)
    a = ap.parse_args(argv)
    st = common.load_state()
    if a.cmd == "status":
        print(status(st)); return 0
    r = open_position(st, {"symbol": a.symbol, "side": a.side, "qty": a.qty, "limit_price": a.price,
                           "stop_loss": a.stop, "target": a.target, "expiry": a.expiry})
    if r["status"] == "FILLED":
        common.save_state(st)
    print(r["status"], *r["log"], sep="\n  ")
    return 0 if r["status"] == "FILLED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
