"""점프·변동성 지표. 일중 수익률은 마지막 축이 하루(1D=하루, 2D=(일, 봉)).
분산 단위는 소수 수익률의 제곱이며, 롤링 값은 t 까지의 값만 쓴다."""
from __future__ import annotations

import math

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy import stats

_MU43 = 2 ** (2 / 3) * math.gamma(7 / 6) / math.gamma(1 / 2)


def realized_var(r):
    return np.sum(np.asarray(r, dtype=float) ** 2, axis=-1)


def bipower_var(r):
    """BV = pi/2 * M/(M-1) * sum |r_i||r_{i-1}| (점프에 강건)."""
    a = np.abs(np.asarray(r, dtype=float))
    m = a.shape[-1]
    if m < 2:
        return np.full(a.shape[:-1], np.nan)[()]
    return math.pi / 2 * m / (m - 1) * np.sum(a[..., 1:] * a[..., :-1], axis=-1)


def bns_jump_ratio(r, alpha: float = 0.001) -> dict:
    """BNS/Huang-Tauchen 비율 검정(단측). jump=0 이면 J=0, C=RV."""
    r = np.asarray(r, dtype=float)
    m = r.shape[-1]
    if m < 3:                        # 자료 부족은 값 없음
        nan = np.full(r.shape[:-1], np.nan)[()]
        return {"z": nan, "pvalue": nan, "jump": np.zeros(r.shape[:-1], bool)[()], "rv": nan, "bv": nan, "J": nan, "C": nan}
    rv, bv = realized_var(r), bipower_var(r)
    a = np.abs(r) ** (4 / 3)
    tq = m * _MU43 ** -3 * m / (m - 2) * np.sum(a[..., 2:] * a[..., 1:-1] * a[..., :-2], axis=-1)
    theta = math.pi ** 2 / 4 + math.pi - 5
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = np.where(rv > 0, 1 - bv / rv, 0.0)
        q = np.where(bv > 0, tq / bv ** 2, 1.0)
    z = ratio / np.sqrt(theta / m * np.maximum(1.0, q))
    z = np.where(np.isfinite(rv), z, np.nan)[()]      # 결측은 "점프 없음"이 아니다
    p = stats.norm.sf(z)
    jump = p < alpha
    with np.errstate(invalid="ignore"):
        j = np.where(jump, np.maximum(rv - bv, 0.0), 0.0)
        j = np.where(np.isfinite(rv), j, np.nan)[()]
    with np.errstate(invalid="ignore"):
        c = rv - j
    return {"z": z, "pvalue": p, "jump": jump, "rv": rv, "bv": bv, "J": j, "C": c}


def rs_up(r):
    r = np.asarray(r, dtype=float)
    return np.sum(np.where(r > 0, r, 0.0) ** 2, axis=-1)


def rs_down(r):
    r = np.asarray(r, dtype=float)
    return np.sum(np.where(r < 0, r, 0.0) ** 2, axis=-1)


def _roll(x, window: int, fn) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    out = np.full(len(x), np.nan)
    if len(x) >= window:
        out[window - 1:] = fn(sliding_window_view(x, window))
    return out


def vrp(vix, rv_daily, window: int = 22, periods: int = 252) -> np.ndarray:
    """분산위험프리미엄 = (VIX/100)^2 - periods*직전 window 일평균 RV. 둘 다 연율 분산(소수).
    vix 는 지수 포인트(예: 18.5), rv_daily 는 일간 분산."""
    return (np.asarray(vix, dtype=float) / 100) ** 2 - periods * _roll(rv_daily, window, lambda w: w.mean(-1))


def vol_of_vol(vol, window: int = 22) -> np.ndarray:
    """log 변동성 1차 차분의 롤링 표준편차(ddof=1)."""
    v = np.asarray(vol, dtype=float)
    out = np.full(len(v), np.nan)
    out[1:] = _roll(np.diff(np.log(v)), window, lambda w: w.std(-1, ddof=1))
    return out


def rolling_skew(x, window: int = 60) -> np.ndarray:
    return _roll(x, window, lambda w: stats.skew(w, axis=-1))


def rolling_kurtosis(x, window: int = 60) -> np.ndarray:
    """초과 첨도(정규분포=0)."""
    return _roll(x, window, lambda w: stats.kurtosis(w, axis=-1))


def _harj_design(rv, jump) -> np.ndarray:
    """행 t = [1, RV_t, mean5, mean22, J_t]. 첫 21행은 NaN."""
    rv = np.asarray(rv, dtype=float)
    return np.column_stack([np.ones(len(rv)), rv, _roll(rv, 5, lambda w: w.mean(-1)),
                            _roll(rv, 22, lambda w: w.mean(-1)), np.asarray(jump, dtype=float)])


def har_rvj_fit(rv, jump) -> dict:
    """HAR-RV-J: RV_{t+1} = c + b_d RV_t + b_w RV5 + b_m RV22 + b_j J_t (OLS)."""
    rv = np.asarray(rv, dtype=float)
    X, y = _harj_design(rv, jump)[21:-1], rv[22:]
    ok = np.isfinite(X).all(axis=1) & np.isfinite(y)
    X, y = X[ok], y[ok]
    if len(y) < X.shape[1]:          # 표본 부족: 0 분산 예측(r2=1)을 만들지 않는다
        return {"coef": np.full(X.shape[1], np.nan), "r2": float("nan")}
    coef, *_ = np.linalg.lstsq(X, y, rcond=None)
    res = y - X @ coef
    r2 = 1 - float(res @ res) / max(float(((y - y.mean()) ** 2).sum()), 1e-300)
    return {"coef": coef, "r2": r2}


def har_rvj_forecast(model: dict, rv, jump) -> float:
    X = _harj_design(rv, jump)
    return float(X[-1] @ model["coef"]) if len(X) else float("nan")


def har_rvj_walk_forward(rv, jump, min_train: int = 60) -> np.ndarray:
    """out[t] = t 까지만으로 다시 적합한 RV_{t+1} 예측(확장창). 학습 부족 구간은 NaN."""
    rv = np.asarray(rv, dtype=float)
    X = _harj_design(rv, jump)
    out = np.full(len(rv), np.nan)
    first = 21 + min_train
    if len(rv) <= first:
        return out
    Z, y = X[21:-1], rv[22:]  # 행 s 의 타깃 RV_{s+1} 은 s+1 시점에 알려진다
    xtx = np.cumsum(Z[:, :, None] * Z[:, None, :], axis=0)[min_train - 1:]
    xty = np.cumsum(Z * y[:, None], axis=0)[min_train - 1:]
    s = np.sqrt(np.diagonal(xtx, axis1=1, axis2=2))
    s = np.where(s > 0, s, 1.0)
    inv = np.linalg.pinv(xtx / (s[:, :, None] * s[:, None, :]), hermitian=True)
    coef = np.einsum("tij,tj->ti", inv, xty / s) / s
    out[first:] = np.sum(X[first:] * coef, axis=1)
    return out
