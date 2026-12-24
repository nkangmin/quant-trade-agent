"""Merton 비중 + Grossman-Zhou 낙폭 쿠션 (순수 함수). 주문·한도 판정 경로에 연결하지 않는다."""
from __future__ import annotations

import numpy as np

from .portfolio_opt import grossman_zhou_scale

MAX_DRAWDOWN = 0.15


def merton_gz_weights(mu, cov, equity_curve, gamma: float, w_max: float, soft: float = 0.10,
                     gross_cap: float = 1.0) -> np.ndarray:
    """w = clip((1/gamma) * cov^-1 mu * cushion, 0, w_max). 자산별 비중.

    mu: 초과 기대수익 (n,), cov: (n,n), equity_curve: 시간순 자산(마지막이 현재).
    cushion 은 [0,1] (낙폭 soft 이하 1, 15% 이상 0). 음수 비중(공매도)은 0 으로 자른다.
    자른 뒤 다시 최적화하지 않으며, 총합이 gross_cap 을 넘으면 같은 비율로 줄인다(기본 1.0 = 무레버리지).
    입력 이상(NaN·비대칭·특이/비양정치 행렬·gamma<=0)은 전부 0 (fail-closed).
    """
    mu = np.asarray(mu, float).reshape(-1)
    zero = np.zeros(mu.size)
    cov = np.asarray(cov, float)
    if (not mu.size or cov.shape != (mu.size, mu.size) or not np.isfinite(mu).all()
            or not np.isfinite(cov).all() or not np.isfinite(gamma) or gamma <= 0
            or not np.isfinite(w_max) or w_max < 0
            or not np.isfinite(gross_cap) or gross_cap < 0 or not 0 <= soft < MAX_DRAWDOWN
            or not np.allclose(cov, cov.T)):
        return zero
    eig = np.linalg.eigvalsh(cov)
    if eig[0] <= 1e-10 * max(eig[-1], 0.0):
        return zero
    cushion = grossman_zhou_scale(equity_curve, floor=MAX_DRAWDOWN, soft=soft)
    # 부동소수점으로 낙폭 15% 가 0.1499999.. 가 되어도 0
    if cushion <= 1e-9:
        return zero
    w = np.linalg.solve(cov, mu) / gamma * cushion
    if not np.isfinite(w).all():
        return zero
    w = np.clip(w, 0.0, w_max)
    total = w.sum()
    return w * (gross_cap / total) if total > gross_cap else w
