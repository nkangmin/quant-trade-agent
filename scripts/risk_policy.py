"""운용 지향점: 하루 손실 3% 미만을 먼저 지키고, 그 안에서 하루 이익 5% 를 노린다. (이익은 목표일 뿐 보장되지 않는다)

숫자는 여기 한 곳에만 둔다. 매수 검증(risk_calculator), 자동 세션(session), 화면과 보고서가 함께 쓴다.
- 손실 예산: 오늘 이미 잃은 금액 + 보유·신규 종목이 모두 손절될 때의 손실 + 비용이 시작 자산의 2.8% 를 넘는 매수는 거부.
- 차단기: 자동 세션 중 당일 수익률이 -2.5% 에 닿으면 전부 정리하고 그날 매수를 멈춘다.
- 이익 보전: +5% 를 찍은 뒤 +4% 아래로 밀리면 단타 포지션을 정리한다.
갭 하락·급변·체결 지연 때문에 실제 손실은 3% 를 넘을 수 있다.
"""
from __future__ import annotations

DAILY_TARGET = 0.05
DAILY_LOSS_LIMIT = 0.03
RISK_BUDGET = 0.028          # 매수 시점에 허용하는 최악 손실 (한도 아래 여유 0.2%p)
CIRCUIT_BREAKER = 0.025      # 당일 -2.5% 면 전부 정리
PROFIT_FLOOR = 0.04          # 목표 달성 후 이 아래로 밀리면 단타 정리
MIN_RR = 1.7                 # 손실 1 을 걸 때 기대 이익 1.7 이상 (5 / 3)
NO_STOP_RISK = 0.05          # 손절가가 없는 보유분은 5% 위험으로 계산
ROUND_TRIP_COST = 0.003


def equity_of(cash: float, positions: dict, prices: dict) -> float:
    return float(cash) + sum(float(p.get("qty", 0)) * float(prices.get(t) or p.get("avg_price") or 0) for t, p in positions.items())


def day_start(state: dict) -> float:
    v = float(state.get("prev_equity") or 0)
    return v if v > 0 else equity_of(state.get("cash_usd", 0), state.get("positions") or {}, state.get("last_prices") or {})


def open_risk(positions: dict, prices: dict) -> float:
    """지금 가격에서 모든 보유분이 손절가에 팔릴 때 더 잃는 금액."""
    total = 0.0
    for t, p in positions.items():
        qty = float(p.get("qty", 0))
        px = float(prices.get(t) or p.get("avg_price") or 0)
        stop = float(p.get("stop_loss") or 0)
        per_share = max(px - stop, 0.0) if stop else px * NO_STOP_RISK
        total += qty * (per_share + px * ROUND_TRIP_COST)
    return total


def budget(state: dict, prices: dict | None = None) -> dict:
    prices = {**(state.get("last_prices") or {}), **(prices or {})}
    positions = state.get("positions") or {}
    start = day_start(state)
    now = equity_of(state.get("cash_usd", 0), positions, prices)
    lost = max(start - now, 0.0)
    risk = open_risk(positions, prices)
    return {"start": start, "equity": now, "day_return": now / start - 1 if start else 0.0, "lost": lost, "open_risk": risk,
            "left": max(start * RISK_BUDGET - lost - risk, 0.0), "target": DAILY_TARGET, "limit": DAILY_LOSS_LIMIT}


def violation(pre_state: dict, post_positions: dict, prices: dict) -> str | None:
    """매수가 포함된 제안의 사후 포트폴리오가 손실 예산을 넘으면 사유."""
    b = budget(pre_state, prices)
    worst = b["lost"] + open_risk(post_positions, prices)
    allowed = b["start"] * RISK_BUDGET
    if b["start"] and worst > allowed + 1e-6:
        return (f"손실 예산 초과: 모두 손절되면 당일 -{worst / b['start']:.2%} (허용 -{RISK_BUDGET:.1%}). "
                f"수량을 줄이거나 손절폭을 좁히세요. 남은 예산 ${b['left']:,.2f}")
    return None
