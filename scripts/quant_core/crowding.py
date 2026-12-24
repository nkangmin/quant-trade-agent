"""쏠림 취약도 지수 (엄격 인과, 연구용). 주문·한도에 연결하지 않는다.

부호 규약: 모든 입력은 '클수록 취약'하게 넣는다(예: 롱 쏠림, 공매도 거래 비중, 신용 스프레드).
숏 쏠림처럼 반대 방향이 위험하면 호출자가 부호를 바꾼다. 입력은 이미 공표 시점에 맞춰 정렬돼
있어야 한다(공표 지연 보정은 호출자 책임). 없는 입력은 건너뛰며 채워 넣지 않는다.
"""
from __future__ import annotations

import numpy as np

from .physics_econophysics import absorption_ratio

Z_CAP = 4.0


def _causal_z(x: np.ndarray, window: int, min_history: int) -> np.ndarray:
    """x_t 를 직전 window 개(t 제외) 유한값의 평균·표준편차로 표준화."""
    out = np.full(x.size, np.nan)
    for t in range(x.size):
        past = x[max(0, t - window):t]
        past = past[np.isfinite(past)]
        if np.isfinite(x[t]) and past.size >= min_history:
            sd = past.std()
            if sd > 0:
                out[t] = (x[t] - past.mean()) / sd
    return out


def _rolling_absorption(returns: np.ndarray, window: int) -> np.ndarray:
    """최근 window 일(t 포함) 상관행렬의 상위 max(1, N//5) 고유값 비중."""
    t_len, n = returns.shape
    out = np.full(t_len, np.nan)
    for t in range(window - 1, t_len):
        w = returns[t - window + 1:t + 1]
        if np.isfinite(w).all() and (np.ptp(w, axis=0) > 0).all():
            out[t] = absorption_ratio(np.corrcoef(w, rowvar=False), max(1, n // 5))
    return out


def crowding_fragility_index(positioning=None, short_volume=None, asset_returns=None,
                             credit_spread=None, z_window: int = 252, corr_window: int = 63,
                             velocity: int = 5, min_history: int = 60) -> dict:
    """반환: index(0..1, 가용 성분의 clip(z, 0, 4)/4 평균), n_used(시점별 성분 수), z(성분별 z).

    asset_returns 는 (T, N>=2) 배열, 나머지는 길이 T 1차원. 성분이 하나도 없는 시점은 NaN.
    n_used 가 다른 시점끼리는 index 를 그대로 비교하지 않는다.
    """
    if not 2 <= min_history <= z_window or velocity < 1 or corr_window < 3:
        raise ValueError("창 설정이 잘못됐습니다")
    series = {}
    for name, x in (("positioning", positioning), ("short_volume", short_volume),
                    ("credit_velocity", credit_spread)):
        if x is None:
            continue
        a = np.asarray(x, dtype=float)
        if a.ndim != 1:
            raise ValueError(f"{name} 는 1차원이어야 합니다")
        if name == "credit_velocity":
            v = np.full(a.size, np.nan)
            v[velocity:] = a[velocity:] - a[:-velocity]
            a = v
        series[name] = a
    if asset_returns is not None:
        m = np.asarray(asset_returns, dtype=float)
        if m.ndim != 2 or m.shape[1] < 2:
            raise ValueError("asset_returns 는 (T, N>=2) 이어야 합니다")
        series["absorption"] = _rolling_absorption(m, corr_window)
    if not series:
        raise ValueError("입력이 하나도 없습니다")
    if len({s.size for s in series.values()}) != 1:
        raise ValueError("입력 길이가 서로 다릅니다")

    z = {k: _causal_z(s, z_window, min_history) for k, s in series.items()}
    stack = np.stack(list(z.values()))
    used = np.isfinite(stack)
    n_used = used.sum(axis=0)
    total = np.where(used, np.clip(np.nan_to_num(stack), 0.0, Z_CAP) / Z_CAP, 0.0).sum(axis=0)
    index = np.divide(total, n_used, out=np.full(n_used.size, np.nan), where=n_used > 0)
    return {"index": index, "n_used": n_used, "z": z}
