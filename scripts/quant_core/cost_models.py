"""거래비용 모델: 거래소 등급별 반스프레드, CME 선물, 제곱근 충격, 대차료, 생존편향 차감.

수익률은 기간별 단순 수익률, turnover 는 기간별 Σ|Δ비중| (편도 거래대금/자본)이다.
대차료·충격 계수·선물 수수료는 가정값이며 실측(TCA)으로 교체해야 한다.
ADV·변동성 입력은 해당 시점까지의 과거 값(trailing)이어야 한다(인과성은 호출자 책임).
"""
from __future__ import annotations

import numpy as np

from quant_core.validation_lab import sharpe

# 편도 반스프레드(bps)
TIER_HALF_SPREAD_BPS = {"etf_liquid": 1.0, "sp500_large": 3.5, "mid_cap": 12.0}
FUTURES_TIER = "cme_futures"
HARSH_ONE_WAY_BPS = 15.0
# 연간 대차료(bps) 가정
BORROW_FEE_BPS_PER_YEAR = {"etf_liquid": 30.0, "sp500_large": 30.0, "mid_cap": 100.0,
                           "hard_to_borrow": 500.0, FUTURES_TIER: 0.0}
SURVIVORSHIP_BPS = (100, 200, 300)
REALISTIC_MULTS = (0.5, 1, 2, 3)
HARSH_MULTS = (1, 2)


def _nonneg(x, name: str) -> np.ndarray:
    a = np.asarray(x, dtype=float)
    if not np.isfinite(a).all() or (a < 0).any():
        raise ValueError(f"{name} 은 유한한 0 이상 값이어야 함")
    return a


def _series(x, n: int, name: str) -> np.ndarray:
    a = np.asarray(x, dtype=float)
    if a.ndim == 0:
        return np.full(n, float(a))
    if a.shape != (n,):
        raise ValueError(f"{name} 길이가 수익률과 다름")
    return a


def futures_one_way_bps(price, multiplier: float, tick_size: float, commission_per_contract: float,
                        half_spread_ticks: float = 0.5):
    """선물 편도 비용(bps) = (반스프레드 틱 가치 + 계약당 수수료) / 명목."""
    notional = np.asarray(price, dtype=float) * multiplier
    if not (np.isfinite(notional).all() and (notional > 0).all()):
        raise ValueError("명목금액은 양수여야 함")
    for v, name in ((tick_size, "tick_size"), (commission_per_contract, "commission"), (half_spread_ticks, "half_spread_ticks")):
        _nonneg(v, name)
    return (half_spread_ticks * tick_size * multiplier + commission_per_contract) / notional * 1e4


def roll_cost(position_weight, is_roll, one_way_bps) -> np.ndarray:
    """롤 비용(수익률 차감분): 롤 기간에 보유 비중을 청산·재진입(2 편도)."""
    w = _nonneg(np.abs(np.asarray(position_weight, dtype=float)), "position_weight")
    return w * np.asarray(is_roll, dtype=bool) * 2.0 * _nonneg(one_way_bps, "one_way_bps") / 1e4


def sqrt_impact_bps(order_qty, adv, daily_vol, coef: float = 1.0):
    """Almgren-Chriss 계열 제곱근 충격(bps) = coef * 일변동성 * sqrt(Q/ADV)."""
    q = _nonneg(np.abs(np.asarray(order_qty, dtype=float)), "order_qty")
    a = np.asarray(adv, dtype=float)
    if not (np.isfinite(a).all() and (a > 0).all()):
        raise ValueError("ADV 는 양수여야 함")
    return _nonneg(coef, "coef") * _nonneg(daily_vol, "daily_vol") * np.sqrt(q / a) * 1e4


def borrow_cost(short_weight, tier: str, periods_per_year: int = 252):
    """기간별 대차료(수익률 차감분). short_weight 는 공매도 비중(부호 무관)."""
    if periods_per_year <= 0:
        raise ValueError("periods_per_year 는 양수여야 함")
    return _nonneg(np.abs(np.asarray(short_weight, dtype=float)), "short_weight") * BORROW_FEE_BPS_PER_YEAR[tier] / 1e4 / periods_per_year


def dual_cost_table(gross_returns, turnover, tier: str, *, one_way_bps: float | None = None,
                    extra_cost=0.0, periods_per_year: int = 252) -> dict:
    """Realistic(등급별 0.5x/1x/2x/3x)와 Harsh(편도 15bps 1x/2x) 순성과.

    extra_cost: 기간별 추가 차감분(충격·대차·롤). 두 모델 모두 배수와 함께 적용한다.
    선물 등급은 one_way_bps(futures_one_way_bps)를 반드시 준다.
    net_sharpe 는 기간 단위, net_sharpe_ann 은 연율."""
    g = np.asarray(gross_returns, dtype=float).ravel()
    if not np.isfinite(g).all():
        raise ValueError("gross_returns 에 NaN/inf")
    to = _nonneg(_series(turnover, len(g), "turnover"), "turnover")
    extra = _nonneg(_series(extra_cost, len(g), "extra_cost"), "extra_cost")
    if one_way_bps is None:
        if tier not in TIER_HALF_SPREAD_BPS:
            raise ValueError(f"알 수 없는 등급이거나 one_way_bps 필요: {tier}")
        one_way_bps = TIER_HALF_SPREAD_BPS[tier]
    one_way_bps = float(_nonneg(one_way_bps, "one_way_bps"))

    def row(bps: float, mult: float) -> dict:
        cost = mult * (to * bps / 1e4 + extra)
        net = g - cost
        sr = sharpe(net)
        return {"net_sharpe": sr, "net_sharpe_ann": sr * float(np.sqrt(periods_per_year)),
                "cum_return": float(np.prod(1 + net) - 1),
                "cost_drag_ann": float(cost.mean() * periods_per_year) if len(g) else 0.0,
                "one_way_bps": bps * mult}

    return {"tier": tier,
            "realistic": {m: row(one_way_bps, m) for m in REALISTIC_MULTS},
            "harsh": {m: row(HARSH_ONE_WAY_BPS, m) for m in HARSH_MULTS}}


def survivorship_haircut(returns, long_weight, bps_per_year: float = 200, periods_per_year: int = 252) -> np.ndarray:
    """롱 노출에 비례해 연 bps_per_year(100/200/300 권장)를 기간별로 차감한 수익률."""
    r = np.asarray(returns, dtype=float).ravel()
    w = _series(long_weight, len(r), "long_weight")
    if not np.isfinite(w).all():
        raise ValueError("long_weight 에 NaN/inf")
    w = np.maximum(w, 0.0)
    return r - w * float(_nonneg(bps_per_year, "bps_per_year")) / 1e4 / periods_per_year
