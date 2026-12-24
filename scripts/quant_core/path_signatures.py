"""조각별 선형 경로의 절단 서명(Chen, 깊이 1~3). numpy 만 사용, 매매 로직에는 연결하지 않는다.

서명 벡터는 level 0(=1)을 빼고 [S1(d), S2(d^2), S3(d^3)] 를 C 순서로 편다.
"""
from __future__ import annotations

import numpy as np


def _as_path(path) -> np.ndarray:
    p = np.asarray(path, dtype=float)
    if p.ndim == 1:
        p = p[:, None]
    if p.ndim != 2 or len(p) < 1 or p.shape[1] < 1:
        raise ValueError("path 는 (n,) 또는 (n, d) 배열이어야 한다")
    if not np.isfinite(p).all():
        raise ValueError("path 에 NaN/inf 가 있다")
    return p


def _check_depth(depth: int) -> None:
    if depth not in (1, 2, 3):
        raise ValueError("depth 는 1, 2, 3 만 지원한다")


def _split(sig, d: int, depth: int) -> list[np.ndarray]:
    sig = np.asarray(sig, dtype=float)
    sizes = [d ** k for k in range(1, depth + 1)]
    if sig.shape != (sum(sizes),):
        raise ValueError("서명 길이가 d, depth 와 맞지 않는다")
    parts = np.split(sig, np.cumsum(sizes)[:-1])
    return [s.reshape((d,) * k) for k, s in enumerate(parts, 1)]


def signature(path, depth: int = 3) -> np.ndarray:
    """구간별 텐서 지수를 Chen 항등식으로 누적한다. 점이 하나면 0 벡터."""
    _check_depth(depth)
    p = _as_path(path)
    dx = np.diff(p, axis=0)
    n, d = dx.shape
    out = [dx.sum(axis=0)]
    if depth >= 2:
        # prev1[k], prev2[k]: k 번째 구간 직전까지의 level 1, 2
        prev1 = np.cumsum(dx, axis=0) - dx
        sq = np.einsum("ni,nj->nij", dx, dx)
        step2 = np.einsum("ni,nj->nij", prev1, dx) + sq / 2
        out.append(step2.sum(axis=0).ravel())
    if depth == 3:
        prev2 = np.cumsum(step2, axis=0) - step2
        step3 = (np.einsum("nij,nk->ijk", prev2, dx)
                 + np.einsum("ni,njk->ijk", prev1, sq) / 2
                 + np.einsum("nij,nk->ijk", sq, dx) / 6)
        out.append(step3.ravel())
    return np.concatenate(out)


def chen_product(a, b, d: int, depth: int = 3) -> np.ndarray:
    """S(X*Y) = S(X) ⊗ S(Y) (절단 텐서곱)."""
    _check_depth(depth)
    A, B = _split(a, d, depth), _split(b, d, depth)
    out = []
    for k in range(depth):
        level = A[k] + B[k]
        for i in range(k):
            level = level + np.multiply.outer(A[i], B[k - 1 - i])
        out.append(level.ravel())
    return np.concatenate(out)


def time_augment(path, t=None) -> np.ndarray:
    """시간 열을 앞에 붙인다. t 생략 시 [0, 1] 균등."""
    p = _as_path(path)
    t = np.linspace(0.0, 1.0, len(p)) if t is None else np.asarray(t, dtype=float)
    if t.shape != (len(p),) or not np.isfinite(t).all() or np.any(np.diff(t) <= 0):
        raise ValueError("t 는 경로와 길이가 같고 순증가해야 한다")
    return np.column_stack([t, p])


def lead_lag(path) -> np.ndarray:
    """(n, d) -> (2n-1, 2d). 앞 d 열이 lead(먼저 움직임), 뒤 d 열이 lag."""
    r = np.repeat(_as_path(path), 2, axis=0)
    return np.hstack([r[1:], r[:-1]])


def levy_area(path, i: int = 0, j: int = 1) -> float:
    """(S2[i,j] - S2[j,i]) / 2. 양수면 i 가 j 를 선행한다(i 가 먼저 움직이고 j 가 따라감)."""
    p = _as_path(path)
    d = p.shape[1]
    if not (0 <= i < d and 0 <= j < d):
        raise ValueError("좌표 번호가 범위를 벗어났다")
    s2 = _split(signature(p[:, [i, j]], 2), 2, 2)[1]
    return float((s2[0, 1] - s2[1, 0]) / 2)


def rolling_signature(x, windows=(20, 60), depth: int = 3,
                      time: bool = True, leadlag: bool = False) -> np.ndarray:
    """인과 롤링 서명. 행 t 는 x[t-w+1 : t+1] (관측치 w 개)만 쓴다.

    창별 결과를 windows 순서로 옆으로 붙이며, 창이 차기 전 값은 NaN.
    변환 순서는 lead-lag 다음 시간 증강(시간은 창마다 [0, 1]).
    """
    _check_depth(depth)
    p = _as_path(x)
    windows = tuple(windows)
    if not windows or any(not isinstance(w, (int, np.integer)) or w < 2 for w in windows):
        raise ValueError("windows 는 2 이상의 정수여야 한다")
    d = p.shape[1] * (2 if leadlag else 1) + (1 if time else 0)
    size = sum(d ** k for k in range(1, depth + 1))
    out = np.full((len(p), size * len(windows)), np.nan)
    for n, w in enumerate(windows):
        for t in range(w - 1, len(p)):
            seg = p[t - w + 1: t + 1]
            if leadlag:
                seg = lead_lag(seg)
            if time:
                seg = time_augment(seg)
            out[t, n * size:(n + 1) * size] = signature(seg, depth)
    return out
