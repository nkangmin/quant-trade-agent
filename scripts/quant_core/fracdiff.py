"""분수 차분(FFD, López de Prado). 고정폭 창이라 값은 과거만 쓰며 접두 불변이다."""
from __future__ import annotations

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view


def _ffd_weights(d: float, thresh: float, max_width: int) -> np.ndarray:
    k = np.arange(1, max_width)
    w = np.concatenate(([1.0], np.cumprod(-(d - k + 1) / k)))
    small = np.flatnonzero(np.abs(w) < thresh)
    return w[: small[0]] if len(small) else w


def fracdiff_ffd(x, d: float, thresh: float = 1e-4, max_width: int = 10_000) -> np.ndarray:
    """(1-L)^d x. 창이 차기 전(첫 width-1 개)은 NaN. 창 폭은 d·thresh 로만 정해진다."""
    x = np.asarray(x, dtype=float)
    w = _ffd_weights(d, thresh, max_width)
    out = np.full(len(x), np.nan)
    if len(x) >= len(w):
        out[len(w) - 1:] = sliding_window_view(x, len(w)) @ w[::-1]
    return out


def _adf_const(y: np.ndarray, lags: int) -> float:
    """상수항 있는 ADF t-통계량."""
    dy = np.diff(y)
    T = len(dy)
    cols = [np.ones(T - lags), y[lags:-1]] + [dy[lags - i: T - i] for i in range(1, lags + 1)]
    X = np.column_stack(cols)
    target = dy[lags:]
    coef, *_ = np.linalg.lstsq(X, target, rcond=None)
    res = target - X @ coef
    s2 = float(res @ res) / (len(target) - X.shape[1])
    se = np.sqrt(s2 * np.linalg.pinv(X.T @ X)[1, 1])
    return float(coef[1] / se) if se > 0 else float("nan")


def find_min_d_stationary(x, ds=None, thresh: float = 1e-4, crit: float = -2.86,
                          lags: int = 1, min_obs: int = 50) -> dict:
    """ADF t < crit(5% 상수항 임계값)인 최소 d. 없으면 d=None.
    넘겨받은 표본 전체로 고르므로, 백테스트에서는 시점 t 까지의 값만 넘겨야 한다."""
    ds = np.linspace(0.0, 1.0, 21) if ds is None else np.sort(np.asarray(ds, dtype=float))
    table = {}
    for d in ds:
        y = fracdiff_ffd(x, d, thresh)
        y = y[np.isfinite(y)]
        if len(y) < min_obs:
            continue
        t = _adf_const(y, lags)
        table[float(d)] = t
        if t < crit:
            return {"d": float(d), "adf": t, "passed": True, "table": table}
    return {"d": None, "adf": None, "passed": False, "table": table}
