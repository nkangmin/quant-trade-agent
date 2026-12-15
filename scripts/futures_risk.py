"""선물(모의 전용) 위험 검증. 한도는 레버리지가 아니라 '손절 시 손실'로 건다.

주문 크기 = 남은 손실 예산 ÷ (진입-손절 거리 × 승수 × 갭 계수). 레버리지는 결과로 보고만 한다.
증거금은 가정값이다(브로커 실제 값 확인 필요). 판정은 코드가 하며 에이전트가 VETO 를 번복할 수 없다.
이 모듈은 주문을 내지 않는다.
"""
from __future__ import annotations

from datetime import date, datetime

# 계약 사양(승수는 거래소 사양). margin_* 은 가정값 — 실제 증거금은 브로커·변동성에 따라 다르다.
CONTRACTS = {
    "MNQ": {"mult": 2.0, "margin_init": 2100.0, "margin_maint": 1900.0},
    "NQ": {"mult": 20.0, "margin_init": 21000.0, "margin_maint": 19000.0},
}
LOSS_BUDGET = 0.028        # 당일 손실 예산 (CLAUDE.md: 당일 -2.8%)
GAP_FACTOR = 1.5           # 손절가를 건너뛰는 갭 가정: 손절 거리의 1.5배를 손실로 본다
MARGIN_BLOCK = 0.60        # 증거금 사용률이 넘으면 신규 진입 금지
MARGIN_FLATTEN = 0.80      # 넘으면 전량 정리 대상
MIN_RR = 1.7
EXPIRY_BLOCK_DAYS = 5      # 만기 5거래일 이내 신규 진입 금지
MDD_BLOCK = 0.15


def _bdays(target: date, today: date) -> int:
    if target <= today:
        return 0 if target == today else -1
    d, n = today, 0
    while d < target:
        d = date.fromordinal(d.toordinal() + 1)
        if d.weekday() < 5:
            n += 1
    return n


def open_risk_usd(futures: list[dict]) -> float:
    """이미 열린 선물이 손절될 때(갭 가정 포함) 잃는 돈."""
    total = 0.0
    for f in futures or []:
        spec = CONTRACTS.get(f["symbol"])
        if spec and f.get("stop"):
            total += f["qty"] * abs(f["entry"] - f["stop"]) * spec["mult"] * GAP_FACTOR
    return total


def margin_used_usd(futures: list[dict]) -> float:
    return sum(f["qty"] * CONTRACTS[f["symbol"]]["margin_init"] for f in futures or [] if f["symbol"] in CONTRACTS)


def max_contracts(equity: float, entry: float, stop: float, symbol: str, used_risk: float = 0.0,
                  loss_used_usd: float = 0.0) -> int:
    """남은 손실 예산 안에서 살 수 있는 최대 계약 수(정수, 내림)."""
    spec = CONTRACTS.get(symbol)
    if not spec or equity <= 0 or entry <= 0 or stop <= 0 or entry == stop:
        return 0
    budget = equity * LOSS_BUDGET - loss_used_usd - used_risk
    per = abs(entry - stop) * spec["mult"] * GAP_FACTOR
    return max(int(budget // per), 0) if budget > 0 else 0


def validate_futures(order: dict, state: dict, equity: float, today: date | None = None) -> dict:
    """order: {symbol, side BUY|SELL, qty(정수 계약), limit_price, stop_loss, target, expiry 'YYYY-MM-DD'}
    state: {emergency_halt, futures:[{symbol, qty, entry, stop}], prev_equity, peak_equity}"""
    v: list[str] = []
    today = today or date.today()
    sym = str(order.get("symbol", "")).upper()
    spec = CONTRACTS.get(sym)
    qty, px = order.get("qty"), float(order.get("limit_price") or 0)
    stop, target = float(order.get("stop_loss") or 0), float(order.get("target") or 0)
    side = order.get("side")
    futures = state.get("futures") or []

    if state.get("emergency_halt"):
        v.append("EMERGENCY_HALT 활성: 모든 주문 거부")
    if not spec:
        v.append(f"{sym or '?'}: 지원하지 않는 선물(지원: {', '.join(CONTRACTS)})")
    if side not in ("BUY", "SELL"):
        v.append("매수·매도 구분이 없음")
    if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1:
        v.append("계약 수는 1 이상의 정수여야 함")
    if px <= 0:
        v.append("지정가가 없음")
    if not stop:
        v.append("손절 없는 선물 주문은 거부")
    elif px > 0 and ((side == "BUY" and stop >= px) or (side == "SELL" and stop <= px)):
        v.append("손절가가 진입 방향과 맞지 않음")
    if px > 0 and stop and target:
        risk, reward = abs(px - stop), abs(target - px)
        if (side == "BUY" and target <= px) or (side == "SELL" and target >= px):
            v.append("목표가가 진입 방향과 맞지 않음")
        elif risk and reward / risk < MIN_RR:
            v.append(f"손익비 {reward / risk:.2f} < 최소 {MIN_RR}")
    elif not target:
        v.append("목표가 없음(손익비 확인 불가)")

    exp = order.get("expiry")
    try:
        exp_d = datetime.strptime(str(exp)[:10], "%Y-%m-%d").date()
        if _bdays(exp_d, today) <= EXPIRY_BLOCK_DAYS:
            v.append(f"만기 {exp_d} 까지 {EXPIRY_BLOCK_DAYS}거래일 이내: 신규 진입 금지")
    except (TypeError, ValueError):
        v.append("만기일을 알 수 없어 거부")

    peak = float(state.get("peak_equity") or equity or 0)
    mdd = (peak - equity) / peak if peak > 0 else 0.0
    if mdd >= MDD_BLOCK:
        v.append(f"MDD {mdd:.1%} ≥ {MDD_BLOCK:.0%}: 신규 진입 차단")

    prev = float(state.get("prev_equity") or equity or 0)
    loss_used = max(prev - equity, 0.0)                    # 오늘 이미 잃은 돈(미실현 포함 근사)
    used_risk = open_risk_usd(futures)
    sugg = max_contracts(equity, px, stop, sym, used_risk, loss_used) if spec and px and stop else 0
    new_loss = 0.0
    margin_after_pct = None
    leverage = None
    if spec and isinstance(qty, int) and qty >= 1 and px > 0 and stop:
        new_loss = qty * abs(px - stop) * spec["mult"] * GAP_FACTOR
        if qty > sugg:
            v.append(f"손절 시 손실 ${new_loss:,.0f}(갭 {GAP_FACTOR}배 가정)가 남은 손실 예산을 넘음: 최대 {sugg}계약")
        margin_after = margin_used_usd(futures) + qty * spec["margin_init"]
        margin_after_pct = margin_after / equity if equity > 0 else 9.99
        if margin_after_pct > MARGIN_BLOCK:
            v.append(f"증거금 사용률 {margin_after_pct:.0%} > {MARGIN_BLOCK:.0%}: 신규 진입 금지")
        notional = sum(f["qty"] * f["entry"] * CONTRACTS[f["symbol"]]["mult"] for f in futures if f["symbol"] in CONTRACTS) \
            + qty * px * spec["mult"]
        leverage = round(notional / equity, 2) if equity > 0 else None

    return {"verdict": "VETO" if v else "APPROVED", "violations": v, "suggested_max_qty": sugg,
            "stop_loss_usd": round(new_loss, 2), "loss_budget_pct": LOSS_BUDGET,
            "margin_used_after_pct": None if margin_after_pct is None else round(margin_after_pct, 4),
            "leverage_after": leverage, "assumptions": "증거금은 가정값, 갭 계수 1.5, 시세는 지연될 수 있음"}


def flatten_needed(futures: list[dict], equity: float) -> bool:
    """증거금 사용률이 80% 를 넘으면 전량 정리 대상."""
    return equity > 0 and margin_used_usd(futures) / equity > MARGIN_FLATTEN
