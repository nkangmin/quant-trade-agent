"""정보기하 거리(가우시안) 순수 수학 (numpy/scipy). 주문·한도 판정은 하지 않는다.

Fisher-Rao: 1변량은 정확한 닫힌 식, 다변량은 평균이 같을 때만 정확하다.
평균이 다른 다변량 가우시안의 일반 닫힌 식은 없으므로 fisher_rao_approx 는 '근사'다.
특이 공분산: Bures-Wasserstein 은 정의되고, Fisher-Rao·Jeffreys 는 ValueError(몰래 정칙화하지 않음).
"""
from __future__ import annotations

import math

import numpy as np
from scipy.linalg import eigh

from .portfolio_opt import _returns, _sym, rmt_clean_cov

_TOL = 1e-12


def _cov(S):
    """유한한 대칭 PSD 행렬만 받는다(스칼라는 1x1)."""
    S = np.atleast_2d(np.asarray(S, float))
    if S.ndim != 2 or S.shape[0] != S.shape[1] or not np.isfinite(S).all():
        raise ValueError(f"공분산은 유한한 정방행렬이어야 한다 (shape={S.shape})")
    scale = np.abs(S).max()
    if not np.allclose(S, S.T, rtol=0, atol=1e-8 * scale):
        raise ValueError("공분산이 대칭이 아니다")
    S = _sym(S)
    if np.linalg.eigvalsh(S)[0] < -1e-8 * scale:
        raise ValueError("공분산이 양의 준정부호가 아니다")
    return S


def _spd(S):
    """가역(SPD) 공분산. 판정은 상관행렬 기준이라 자산별 단위에 좌우되지 않는다."""
    S = _cov(S)
    d = np.diag(S)
    if (d <= 0).any() or np.linalg.eigvalsh(S / np.sqrt(np.outer(d, d)))[0] <= _TOL:
        raise ValueError("특이 공분산: Fisher-Rao/Jeffreys 거리가 정의되지 않는다")
    return S


def _pair(S1, S2, check):
    S1, S2 = check(S1), check(S2)
    if S1.shape != S2.shape:
        raise ValueError("두 공분산의 차원이 다르다")
    return S1, S2


def _dmu(mu1, mu2, p):
    a, b = np.atleast_1d(np.asarray(mu1, float)), np.atleast_1d(np.asarray(mu2, float))
    if a.shape != (p,) or b.shape != (p,) or not np.isfinite(a).all() or not np.isfinite(b).all():
        raise ValueError("평균 벡터의 차원 또는 값이 잘못됐다")
    return a - b


def fisher_rao_1d(mu1, sd1, mu2, sd2) -> float:
    """1변량 가우시안 Fisher-Rao 거리(정확). 인자는 표준편차(분산 아님)."""
    if not (np.isfinite([mu1, sd1, mu2, sd2]).all() and sd1 > 0 and sd2 > 0):
        raise ValueError("평균은 유한, 표준편차는 양수여야 한다")
    x = ((mu1 - mu2) ** 2 / 2.0 + (sd1 - sd2) ** 2) / (4.0 * sd1 * sd2)
    return 2.0 * math.sqrt(2.0) * math.asinh(math.sqrt(x))


def spd_distance(S1, S2) -> float:
    """SPD 아핀불변 거리 ||log(S1^-1/2 S2 S1^-1/2)||_F (정확)."""
    S1, S2 = _pair(S1, S2, _spd)
    lam = eigh(S2, S1, eigvals_only=True)
    return float(np.linalg.norm(np.log(lam)))


def fisher_rao_same_mean(S1, S2) -> float:
    """평균이 같은 다변량 가우시안의 Fisher-Rao 거리(정확) = spd_distance / sqrt(2)."""
    return spd_distance(S1, S2) / math.sqrt(2.0)


def fisher_rao_approx(mu1, S1, mu2, S2) -> float:
    """[근사] sqrt(공분산 거리^2 + 평균 차의 Mahalanobis^2, 평균 공분산 기준).

    평균이 같으면 정확. 그 외에는 Fisher-Rao 거리가 아니며 삼각부등식도 보장하지 않는다.
    """
    S1, S2 = _pair(S1, S2, _spd)
    d = _dmu(mu1, mu2, len(S1))
    m2 = float(d @ np.linalg.solve((S1 + S2) / 2.0, d))
    return math.sqrt(fisher_rao_same_mean(S1, S2) ** 2 + m2)


def jeffreys_divergence(mu1, S1, mu2, S2) -> float:
    """KL(1||2) + KL(2||1). 대칭·아핀불변이지만 거리(metric)는 아니다."""
    S1, S2 = _pair(S1, S2, _spd)
    d = _dmu(mu1, mu2, len(S1))
    lam = eigh(S2, S1, eigvals_only=True)
    cov_term = np.sum((lam - 1.0) ** 2 / lam)  # = tr(S1^-1 S2 + S2^-1 S1) - 2p, 상쇄 오차 없음
    mean_term = d @ (np.linalg.solve(S1, d) + np.linalg.solve(S2, d))
    return float(0.5 * (cov_term + mean_term))


def _sqrtm_psd(S):
    vals, vecs = np.linalg.eigh(S)
    return (vecs * np.sqrt(np.clip(vals, 0.0, None))) @ vecs.T


def bures_wasserstein2(mu1, S1, mu2, S2) -> float:
    """가우시안 2-Wasserstein 거리(정확, 특이 공분산 허용). 직교 Procrustes 형태."""
    S1, S2 = _pair(S1, S2, _cov)
    d = _dmu(mu1, mu2, len(S1))
    A, B = _sqrtm_psd(S1), _sqrtm_psd(S2)
    U, _, Vt = np.linalg.svd(B.T @ A)
    return math.hypot(np.linalg.norm(d), np.linalg.norm(A - B @ (U @ Vt)))


def _moments(X, clean):
    Z = X - X.mean(axis=0)
    # 분산 0 자산은 RMT 정제가 불가 -> 표본 공분산(특이)을 그대로 둔다.
    if clean and X.shape[1] > 1 and (np.ptp(X, axis=0) > 0).all():
        return X.mean(axis=0), rmt_clean_cov(X)
    return X.mean(axis=0), _sym(Z.T @ Z / len(X))


def rolling_break_score(returns, window: int, metric: str = "bw2", clean: bool = True):
    """인접한 두 창 [t-2w+1, t-w] 와 [t-w+1, t] 의 거리. t 시점까지의 자료만 쓴다.

    returns: (n,) 또는 (n,p). metric: 'bw2' | 'jeffreys' | 'fisher_approx'.
    앞 2w-1 칸과 거리가 정의되지 않는(특이 공분산) 시점은 NaN(0 이 아니다).
    """
    fns = {"bw2": bures_wasserstein2, "jeffreys": jeffreys_divergence,
           "fisher_approx": fisher_rao_approx}
    if metric not in fns:
        raise ValueError(f"알 수 없는 metric: {metric}")
    X = np.asarray(returns, float)
    X = _returns(X[:, None] if X.ndim == 1 else X)
    if window < 2:
        raise ValueError("window 는 2 이상")
    out = np.full(len(X), np.nan)
    for t in range(2 * window - 1, len(X)):
        m1, S1 = _moments(X[t - 2 * window + 1:t - window + 1], clean)
        m2, S2 = _moments(X[t - window + 1:t + 1], clean)
        if metric != "bw2":
            try:
                _spd(S1), _spd(S2)
            except ValueError:
                continue
        out[t] = fns[metric](m1, S1, m2, S2)
    return out
