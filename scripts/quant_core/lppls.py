"""JLS LPPLS 거품 진단 (Filimonov-Sornette 재정식화). numpy/scipy 만 사용, 결정적.

  ln p(t) = A + B f + C1 f cos(w ln(tc-t)) + C2 f sin(w ln(tc-t)),   f = (tc-t)^m
A,B,C1,C2 는 선형 최소제곱, (tc,m,w) 는 고정 격자에서 고른 시작점들의 유계 최적화.
시간 단위는 봉(bar)이며 창의 첫 값이 t=0 이다. 진단값일 뿐이고 매매 코드에는 연결하지 않았다.
  fit, ds_lppls_confidence
"""
from __future__ import annotations

import numpy as np
from scipy import optimize

MIN_WINDOW = 30
# 탐색 범위는 판정 범위보다 넓다: 경계에 붙은 해는 판정에서 떨어진다.
_M_BOUNDS = (0.01, 1.2)
_W_BOUNDS = (2.0, 25.0)
_TC_AHEAD = (0.005, 0.5)          # tc - t2, 창 길이 대비
_STARTS = 5
# 판정 기준
M_OK = (0.1, 0.9)
W_OK = (6.0, 13.0)
TC_OK = 0.2                       # 0 < tc - t2 <= TC_OK * (t2 - t1)
DAMPING_MIN = 1.0                 # m|B| / (w|C|)


def _basis(t: np.ndarray, tc, m, w) -> np.ndarray:
    """(..., n, 4) 설계행렬. tc, m, w 는 스칼라 또는 (k,1) 배열."""
    d = tc - t
    f = d ** m
    ang = w * np.log(d)
    return np.stack([np.ones_like(f), f, f * np.cos(ang), f * np.sin(ang)], axis=-1)


def fit(log_price) -> dict:
    """log 가격 창 하나에 LPPLS 를 적합한다.

    반환: tc(창 첫 값 기준 봉 번호), m, omega, A, B, C1, C2, C, damping, sse, rmse, n, qualified.
    """
    y = np.asarray(log_price, dtype=float)
    if y.ndim != 1 or y.size < MIN_WINDOW:
        raise ValueError(f"log_price 는 길이 {MIN_WINDOW} 이상의 1차원 배열이어야 한다")
    if not np.all(np.isfinite(y)):
        raise ValueError("log_price 에 NaN/inf 가 있다")
    if np.ptp(y) <= 0:
        raise ValueError("log_price 가 상수라 적합할 수 없다")
    n = y.size
    t = np.arange(n, dtype=float)
    t2, span = t[-1], t[-1]
    yc = y - y.mean()

    lo = np.array([t2 + _TC_AHEAD[0] * span, _M_BOUNDS[0], _W_BOUNDS[0]])
    hi = np.array([t2 + _TC_AHEAD[1] * span, _M_BOUNDS[1], _W_BOUNDS[1]])
    grid = np.array(np.meshgrid(
        t2 + span * np.geomspace(*_TC_AHEAD, 12),
        np.linspace(0.1, 0.9, 7),
        np.arange(3.0, 21.0, 1.0),
        indexing="ij")).reshape(3, -1).T
    q = np.linalg.qr(_basis(t, grid[:, :1], grid[:, 1:2], grid[:, 2:3]))[0]
    sse_grid = yc @ yc - np.sum(np.einsum("kni,n->ki", q, yc) ** 2, axis=1)

    def resid(p):
        x = _basis(t, *p)
        return x @ np.linalg.lstsq(x, yc, rcond=None)[0] - yc

    best = None
    for k in np.argsort(sse_grid, kind="stable")[:_STARTS]:
        r = optimize.least_squares(resid, grid[k], bounds=(lo, hi), x_scale=(0.05 * span, 0.2, 2.0),
                                   max_nfev=60)
        if best is None or r.cost < best.cost:
            best = r
    tc, m, w = (float(v) for v in best.x)
    a, b, c1, c2 = (float(v) for v in np.linalg.lstsq(_basis(t, tc, m, w), yc, rcond=None)[0])
    a += float(y.mean())
    c = float(np.hypot(c1, c2))
    damping = m * abs(b) / (w * c) if c > 0 else float("inf")
    sse = float(2 * best.cost)
    out = {"tc": tc, "m": m, "omega": w, "A": a, "B": b, "C1": c1, "C2": c2, "C": c,
           "damping": damping, "sse": sse, "rmse": float(np.sqrt(sse / n)), "n": n}
    out["qualified"] = bool(
        M_OK[0] <= m <= M_OK[1] and W_OK[0] <= w <= W_OK[1] and b < 0
        and 0 < tc - t2 <= TC_OK * span and damping >= DAMPING_MIN)
    return out


def ds_lppls_confidence(price, windows=tuple(range(60, 253, 24)), step: int = 5) -> np.ndarray:
    """DS LPPLS Confidence: t 에서 끝나는 창들 중 양(+)의 거품 조건을 만족한 비율.

    price 는 가격(로그 아님). 반환은 price 와 같은 길이이며, t = max(windows)-1 부터 step 봉마다
    계산하고 나머지는 NaN 이다. 값 t 는 price[:t+1] 만 사용한다(평가 시점도 앞에서부터 고정).
    """
    p = np.asarray(price, dtype=float)
    if p.ndim != 1:
        raise ValueError("price 는 1차원 배열이어야 한다")
    if not np.all(np.isfinite(p)) or np.any(p <= 0):
        raise ValueError("price 는 유한한 양수여야 한다")
    wins = [int(w) for w in windows]
    if not wins or min(wins) < MIN_WINDOW:
        raise ValueError(f"windows 는 {MIN_WINDOW} 이상이어야 한다")
    if int(step) < 1:
        raise ValueError("step 은 1 이상이어야 한다")
    y = np.log(p)
    out = np.full(p.size, np.nan)
    for t in range(max(wins) - 1, p.size, int(step)):
        segs = [y[t + 1 - w:t + 1] for w in wins]
        # 상수 창(거래정지 등)은 거품이 아니다.
        out[t] = np.mean([np.ptp(s) > 0 and fit(s)["qualified"] for s in segs])
    return out
