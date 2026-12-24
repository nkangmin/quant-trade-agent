"""행동재무 신호 (엄격 인과, 연구용). 주문·한도에 연결하지 않는다.

각 신호의 상대방 / 기각 조건:
- CGO(Grinblatt-Han 2005): 이익 보유자의 조기 매도·손실 보유자의 매도 회피(BEHAVIORAL_BIAS).
  CGO 상위-하위 선행수익 차이가 모멘텀 통제 후 0 이하이면 기각.
- MAX(Bali-Cakici-Whitelaw 2011): 복권형 종목 과다 지불(BEHAVIORAL_BIAS). MAX 상위의 선행수익이 낮지 않으면 기각.
- 52주 고가(George-Hwang 2004): 고가 기준점 과소반응(INFORMATION_PROCESSING_LAG). 근접 종목이 우위가 아니면 기각.
- 외삽 지수(Barberis 외 2015): 추세 추종자의 과잉 외삽(BEHAVIORAL_BIAS). 극단값 뒤 반전이 없으면 기각.
"""
from __future__ import annotations

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view


def capital_gains_overhang(price, turnover, window: int = 252) -> np.ndarray:
    """(P_t - R_t)/P_t. R_t 는 t-1 이전 window 일의 회전율 가중 매입가(가중치 합으로 정규화)."""
    p = np.asarray(price, dtype=float)
    v = np.clip(np.asarray(turnover, dtype=float), 0.0, 1.0)
    if p.shape != v.shape or p.ndim != 1 or window < 1:
        raise ValueError("price 와 turnover 는 같은 길이의 1차원이어야 합니다")
    out = np.full(p.size, np.nan)
    if p.size <= window:
        return out
    pw = sliding_window_view(p[:-1], window)[:, ::-1]  # 열 0 = t-1
    vw = sliding_window_view(v[:-1], window)[:, ::-1]
    surv = np.cumprod(1.0 - vw, axis=1)
    surv = np.concatenate((np.ones((len(vw), 1)), surv[:, :-1]), axis=1)
    w = vw * surv
    tot = w.sum(axis=1)
    ref = np.divide((w * pw).sum(axis=1), tot, out=np.full(len(tot), np.nan), where=tot > 0)
    out[window:] = (p[window:] - ref) / p[window:]
    return out


def max_effect(returns, window: int = 21, top: int = 5) -> np.ndarray:
    """최근 window 일(t 포함) 상위 top 개 일간수익의 평균."""
    r = np.asarray(returns, dtype=float)
    if not 1 <= top <= window:
        raise ValueError("1 <= top <= window 이어야 합니다")
    out = np.full(r.size, np.nan)
    if r.size >= window:
        w = np.sort(sliding_window_view(r, window), axis=1)
        out[window - 1:] = np.where(np.isnan(w[:, -1]), np.nan, w[:, -top:].mean(axis=1))
    return out


def high_52w_ratio(price, window: int = 252) -> np.ndarray:
    """P_t / 최근 window 일(t 포함) 최고가."""
    p = np.asarray(price, dtype=float)
    out = np.full(p.size, np.nan)
    if p.size >= window:
        out[window - 1:] = p[window - 1:] / sliding_window_view(p, window).max(axis=1)
    return out


def extrapolation_index(returns, lam: float = 0.9) -> np.ndarray:
    """X_t = (1-lam) sum lam^k R_{t-k}. 재귀식."""
    r = np.asarray(returns, dtype=float)
    if not 0.0 <= lam < 1.0 or not np.isfinite(r).all():
        raise ValueError("0 <= lam < 1 과 유한 수익률이 필요합니다")
    out, x = np.empty(r.size), 0.0
    for i, ri in enumerate(r):
        x = lam * x + (1.0 - lam) * ri
        out[i] = x
    return out
