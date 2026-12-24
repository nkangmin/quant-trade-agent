"""내부 장부와 브로커 스냅샷 대조. 읽기 전용이며 파일·네트워크·비밀 설정을 건드리지 않는다.

장부: common.load_state() 형식 {"cash_usd", "positions": {종목: {"qty", "avg_price"}}, "last_prices", "futures"}.
스냅샷: {"cash_usd": 매수가능금액, "positions": {종목: {"qty", "avg_price"(선택)}}}. 두 키 모두 필수.
(toss get_holdings() 의 quantity 는 호출자가 qty 로 옮긴다.)
ok 가 False 면 신규 주문을 막아야 한다. 읽을 수 없는 입력도 불일치다(fail-closed).
"""
from __future__ import annotations

import math

QTY_TOL = 1e-9
CASH_TOL = 0.01
PRICE_TOL = 0.01


def _num(value) -> float:
    if isinstance(value, bool):
        raise ValueError("bool")
    n = float(value)
    if not math.isfinite(n) or n < 0:
        raise ValueError(f"음수·NaN·Inf: {value!r}")
    return n


def _parse(doc) -> tuple[float, dict]:
    cash = _num(doc["cash_usd"])
    positions = {}
    for raw, p in doc["positions"].items():
        sym = raw.upper().strip()
        if not sym or sym in positions:
            raise ValueError(f"빈 종목이거나 중복: {raw!r}")
        avg = p.get("avg_price")
        positions[sym] = (_num(p["qty"]), None if avg is None else _num(avg))
    return cash, {s: v for s, v in positions.items() if v[0] > QTY_TOL}


def reconcile(ledger: dict, broker: dict, capital_cap: float | None = None,
              ignore_symbols: tuple = ()) -> dict:
    """{"ok": bool, "mismatches": [{"kind", "symbol", "ledger", "broker"}]}.

    capital_cap: 실전 장부의 cash_usd 는 min(계좌현금, 상한-보유평가액) 이므로 같은 식으로 비교한다."""
    out = []

    def add(kind, symbol=None, ledger_value=None, broker_value=None):
        out.append({"kind": kind, "symbol": symbol, "ledger": ledger_value, "broker": broker_value})

    parsed = {}
    for name, doc in (("ledger", ledger), ("broker", broker)):
        try:
            parsed[name] = _parse(doc)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as e:
            add(f"invalid_{name}", **{f"{name}_value": f"{type(e).__name__}: {e}"})
    if out:
        return {"ok": False, "mismatches": out}
    (l_cash, l_pos), (b_cash, b_pos) = parsed["ledger"], parsed["broker"]
    # 명시한 개인 보유 종목만 제외한다. 장부에도 있으면 그대로 대조한다.
    if isinstance(ignore_symbols, str) or not all(isinstance(s, str) for s in ignore_symbols):
        raise TypeError("ignore_symbols 는 종목 문자열의 묶음이어야 한다")
    for sym in {s.upper().strip() for s in ignore_symbols} - set(l_pos):
        b_pos.pop(sym, None)

    for sym in sorted(set(l_pos) | set(b_pos)):
        a, b = l_pos.get(sym), b_pos.get(sym)
        if a is None:
            add("missing_in_ledger", sym, None, b[0])
        elif b is None:
            add("missing_at_broker", sym, a[0], None)
        else:
            if abs(a[0] - b[0]) > QTY_TOL:
                add("qty", sym, a[0], b[0])
            if a[1] is not None and b[1] is not None and abs(a[1] - b[1]) > PRICE_TOL:
                add("avg_price", sym, a[1], b[1])

    if ledger.get("futures"):
        add("unverifiable_futures", ledger_value=ledger["futures"])

    try:
        expected = b_cash
        if capital_cap is not None and _num(capital_cap) > 0:
            prices = ledger.get("last_prices") or {}
            value = sum(q * _num(prices.get(s, avg)) for s, (q, avg) in l_pos.items())
            expected = max(0.0, min(b_cash, _num(capital_cap) - value))
        if abs(l_cash - expected) > CASH_TOL:
            add("cash", ledger_value=l_cash, broker_value=expected)
    except (TypeError, ValueError, AttributeError, OverflowError) as e:
        add("invalid_cap_or_price", ledger_value=f"{type(e).__name__}: {e}")
    return {"ok": not out, "mismatches": out}
