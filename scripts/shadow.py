"""'규칙만' 그림자 장부: 에이전트 없이 엔진 후보를 같은 한도·같은 비용으로 사고판다.

에이전트 장부와의 차이가 곧 'AI 판단이 보탠 것'이다. 가상의 가상이며 주문 API 를 부르지 않는다.
- 후보: engine.candidates(모드)  · 손절: 차트분석의 진입안, 없으면 모드 손절 범위의 가운데 · 목표: 손익비 1.7
- 크기: 손절되면 자산의 0.5% 를 잃는 수량과 종목 상한 중 작은 쪽 · 검증: 실제 주문과 같은 코드 검사
- 청산: 자동 세션과 같은 규칙(손절·목표·보유기간·단타 마감)
"""
from __future__ import annotations

import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import engine  # noqa: E402
import engine_context  # noqa: E402
import execute_order  # noqa: E402
import fees  # noqa: E402
import loss_guard  # noqa: E402
import modes  # noqa: E402
import risk_calculator  # noqa: E402
import risk_policy  # noqa: E402
from common import load_json, save_json  # noqa: E402

RISK_PER_TRADE = 0.005
KEEP_LOG = 500


def path() -> Path:
    return common.DATA / "shadow_state.json"


def load() -> dict:
    state = load_json(path(), None)
    if not isinstance(state, dict):
        real = common.load_state()
        start = common.equity(real, real.get("last_prices"))          # 같은 출발 자금에서 시작한다
        state = common.default_state(start)
        state["log"] = []
    state.setdefault("log", [])
    return state


def save(state: dict) -> None:
    state["log"] = state["log"][-KEEP_LOG:]
    save_json(path(), state)


def stop_for(symbol: str, price: float, mode: str) -> float:
    mc = modes.MODES[mode]
    setups = (load_json(common.DATA / "ta" / f"{symbol}.json", {}) or {}).get("setups") or []
    pct = None
    if setups and setups[0].get("stop") and setups[0].get("entry"):
        pct = (setups[0]["entry"] - setups[0]["stop"]) / setups[0]["entry"]
    if not pct or pct <= 0:
        pct = (mc["min_stop_pct"] + mc["max_stop_pct"]) / 2
    pct = min(max(pct, mc["min_stop_pct"]), mc["max_stop_pct"])
    return round(price * (1 - pct), 4)


def order_for(symbol: str, price: float, mode: str, equity: float) -> dict | None:
    stop = stop_for(symbol, price, mode)
    if price <= stop:
        return None
    single = modes.MODES[mode]["max_single_weight"]
    if modes.is_risk_asset(symbol) and symbol not in modes.INDEX_ETFS:
        single = min(single, engine_context.weight_cap(symbol) or single)
    qty = min(equity * RISK_PER_TRADE / (price - stop), equity * single / price)
    qty = int(qty * 100) / 100
    if qty <= 0:
        return None
    return {"ticker": symbol, "side": "BUY", "qty": qty, "limit_price": fees.slipped("BUY", price), "stop_loss": stop,
            "target": round(price + risk_policy.MIN_RR * (price - stop) * 1.02, 4), "reason": "규칙만(엔진 후보)"}


def _fill(state: dict, order: dict, mode: str, when: str) -> dict:
    res = execute_order.paper_fill(state, order, mode)
    state["log"].append({"time": when, "ticker": order["ticker"], "side": order["side"], "qty": res.get("filled_qty"),
                         "price": res.get("avg_price"), "pnl": res.get("realized_pnl"), "why": order.get("reason")})
    return res


def exits(prices: dict[str, float], now: datetime, minutes_to_close: float) -> list[dict]:
    import session
    state = load()
    done = []
    for t, pos in list(state["positions"].items()):
        px = prices.get(t)
        if not px:
            continue
        why = session.exit_reason(pos, px, px, minutes_to_close, now.date())
        if why:
            order = {"ticker": t, "side": "SELL", "qty": pos["qty"], "limit_price": fees.slipped("SELL", px), "reason": why}
            res = _fill(state, order, modes.position_mode(pos), now.isoformat(timespec="seconds"))
            done.append({"ticker": t, "why": why, "pnl": res.get("realized_pnl") or 0})
    state["last_prices"].update({t: p for t, p in prices.items() if p})
    save(state)
    return done


def enter(mode: str, prices: dict[str, float], now: datetime, candidates: list[str] | None = None,
          market: dict | None = None) -> list[str]:
    state = load()
    market = market or risk_calculator.load_market_meta()
    candidates = engine.candidates(mode) if candidates is None else candidates
    sold_at_loss = [{"ticker": x["ticker"], "side": "SELL", "status": "체결", "realized_pnl": x.get("pnl"), "book": "모의"}
                    for x in state["log"] if x["side"] == "SELL" and str(x["time"]).startswith(now.date().isoformat())]
    bought = []
    for symbol in candidates:
        price = float(prices.get(symbol) or (market.get("prices") or {}).get(symbol) or 0)
        if price <= 0 or symbol in state["positions"]:
            continue
        order = order_for(symbol, price, mode, common.equity(state, {**state.get("last_prices", {}), **prices}))
        if not order:
            continue
        proposal = {"orders": [order]}
        verdict = risk_calculator.validate_orders(proposal, state, {**market, "prices": {**(market.get("prices") or {}), symbol: price}},
                                                  today=now.date() if isinstance(now, datetime) else date.today(), mode=mode)
        extra = loss_guard.violations([order], state, mode, rows=sold_at_loss)
        if verdict["verdict"] == "APPROVED" and not extra:
            _fill(state, order, mode, now.isoformat(timespec="seconds"))
            state["positions"][symbol]["opened"] = now.date().isoformat()
            bought.append(symbol)
    state["last_prices"].update({t: p for t, p in prices.items() if p})
    save(state)
    return bought
