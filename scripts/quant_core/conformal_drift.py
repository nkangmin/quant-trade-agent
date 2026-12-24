"""적응형 컨포멀 구간(ACI, Gibbs & Candès 2021)과 분포 드리프트(W1, RBF-MMD). 모두 과거 창만 쓴다."""
from __future__ import annotations

import numpy as np
from scipy.stats import wasserstein_distance


def aci_intervals(y, pred=None, alpha: float = 0.1, gamma: float = 0.01, horizon: int = 1,
                  window: int = 250, min_obs: int = 30) -> dict:
    """y[t] 의 예측구간. pred[t] 는 t-horizon 에 만든 예측(없으면 0).

    t 의 구간은 s <= t-horizon 의 점수 |y-pred| 와 적중 여부만 쓴다.
    반환 lo, hi, alpha(y 와 같은 모양). 자료 부족이면 NaN, alpha_t 가 너무 작으면 무한 구간.
    """
    if horizon < 1:
        raise ValueError("horizon must be >= 1")
    if not (0 < alpha < 1) or window < 1 or min_obs < 1:
        raise ValueError("need 0 < alpha < 1, window >= 1, min_obs >= 1")
    y = np.asarray(y, float)
    one = y.ndim == 1
    Y = y[:, None] if one else y
    P = np.zeros_like(Y) if pred is None else np.asarray(pred, float).reshape(Y.shape)
    T, N = Y.shape
    S = np.abs(Y - P)
    lo, hi, A = (np.full((T, N), np.nan) for _ in range(3))
    err = np.full((T, N), np.nan)
    a = np.full(N, float(alpha))
    for t in range(T):
        s = t - horizon
        if s >= 0:
            a = a + gamma * np.where(np.isnan(err[s]), 0.0, alpha - err[s])
        past = S[max(0, s - window + 1):s + 1] if s >= 0 else S[:0]
        n = np.sum(~np.isnan(past), axis=0)
        ok = n >= min_obs
        if not ok.any():
            continue
        srt = np.sort(past, axis=0)                      # NaN 은 뒤로
        rank = np.ceil((n + 1) * (1 - np.clip(a, 0, 1))).astype(int)
        q = srt[np.clip(rank - 1, 0, len(srt) - 1), np.arange(N)]
        q = np.where(rank > n, np.inf, q)
        q = np.where(rank <= 0, 0.0, q)
        lo[t] = np.where(ok, P[t] - q, np.nan)
        hi[t] = np.where(ok, P[t] + q, np.nan)
        A[t] = np.where(ok, a, np.nan)
        valid = ok & ~np.isnan(S[t])
        err[t] = np.where(valid, (S[t] > q).astype(float), np.nan)
    if one:
        lo, hi, A = lo[:, 0], hi[:, 0], A[:, 0]
    return {"lo": lo, "hi": hi, "alpha": A}


def _sqdist(a, b):
    return np.maximum((a * a).sum(1)[:, None] + (b * b).sum(1)[None, :] - 2 * a @ b.T, 0.0)


def rbf_mmd2(a, b, bandwidth: float | None = None) -> float:
    """불편 MMD^2 (RBF). bandwidth 가 없으면 기준표본 a 의 중앙값 거리."""
    if len(a) == 0 or len(b) == 0:
        return float("nan")
    a = np.asarray(a, float).reshape(len(a), -1)
    b = np.asarray(b, float).reshape(len(b), -1)
    daa, dbb, dab = _sqdist(a, a), _sqdist(b, b), _sqdist(a, b)
    if len(a) < 2 or len(b) < 2 or not (np.isfinite(a).all() and np.isfinite(b).all()):
        return float("nan")
    if bandwidth is not None and not bandwidth > 0:
        raise ValueError("bandwidth must be > 0")
    if bandwidth is None:
        d = daa[np.triu_indices(len(a), 1)]
        d = d[d > 0]
        bandwidth = float(np.sqrt(np.median(d))) if d.size else 1.0
    g = 1.0 / (2 * bandwidth ** 2)
    kaa, kbb = np.exp(-g * daa), np.exp(-g * dbb)
    n, m = len(a), len(b)
    return float((kaa.sum() - np.trace(kaa)) / (n * (n - 1)) + (kbb.sum() - np.trace(kbb)) / (m * (m - 1))
                 - 2 * np.exp(-g * dab).mean())


def drift_detector(x, ref: int = 250, test: int = 60, q: float = 0.99, calib: int = 250, min_calib: int = 60, gap: int | None = None) -> dict:
    """t 에서 최근 test 개를 그 직전 ref 개와 비교. x 는 [T] 또는 [T,D].

    기준창 평균·표준편차로 표준화한다. 임계값은 [t-gap-calib, t-gap) 통계량의 q 분위수
    (gap 기본 2*test: 막 시작된 드리프트가 자기 임계값을 끌어올리지 않게 한다).
    반환 w1, mmd2, w1_thr, mmd_thr, drift(bool).
    """
    x = np.asarray(x, float)
    x = x[:, None] if x.ndim == 1 else x
    T, D = x.shape
    if ref < 2 or test < 2 or (gap is not None and gap < 0):
        raise ValueError("need ref >= 2, test >= 2, gap >= 0")
    w1, mmd = np.full(T, np.nan), np.full(T, np.nan)
    for t in range(ref + test - 1, T):
        a = x[t - test - ref + 1:t - test + 1]
        b = x[t - test + 1:t + 1]
        a, b = a[np.isfinite(a).all(1)], b[np.isfinite(b).all(1)]
        if len(a) < max(2, ref / 2) or len(b) < max(2, test / 2):   # 결측이 절반 넘으면 판정 보류(NaN)
            continue
        mu, sd = a.mean(0), a.std(0)
        sd = np.where(sd > 1e-12, sd, 1.0)
        a, b = (a - mu) / sd, (b - mu) / sd
        w1[t] = np.mean([wasserstein_distance(a[:, j], b[:, j]) for j in range(D)])
        mmd[t] = rbf_mmd2(a, b)
    gap = 2 * test if gap is None else gap
    thr = []
    for s in (w1, mmd):
        out = np.full(T, np.nan)
        for t in range(T):
            h = s[max(0, t - gap - calib):max(0, t - gap)]
            h = h[~np.isnan(h)]
            if h.size >= min_calib:
                out[t] = np.quantile(h, q)
        thr.append(out)
    return {"w1": w1, "mmd2": mmd, "w1_thr": thr[0], "mmd_thr": thr[1], "drift": (w1 > thr[0]) | (mmd > thr[1])}
