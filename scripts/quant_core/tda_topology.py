"""위상 데이터 분석(TDA) 조기경보 (numpy 만, 엄격 인과, 연구용). 주문·한도에 연결하지 않는다.

Takens 지연 임베딩 → Vietoris-Rips 필트레이션 → H0(MST)·H1(Z2 경계행렬 축약) → 지속 엔트로피·
랜드스케이프 노름 (Gidea & Katz 2018). 거리는 유클리드이며 단체의 탄생값은 지름(가장 긴 변)이다.
H1 축약은 O(n^3) 삼각형을 다루므로 작은 창(MAX_POINTS 이하)만 받는다.
"""
from __future__ import annotations

from itertools import combinations

import numpy as np

MAX_POINTS = 80


def takens_embedding(x, dim: int = 3, tau: int = 1) -> np.ndarray:
    """행 i = (x[i], x[i+tau], ..., x[i+(dim-1)tau])."""
    x = np.asarray(x, dtype=float)
    if x.ndim != 1 or dim < 1 or tau < 1:
        raise ValueError("1차원 입력과 dim >= 1, tau >= 1 이 필요합니다")
    n = x.size - (dim - 1) * tau
    if n < 1:
        raise ValueError("임베딩하기에 표본이 부족합니다")
    return np.stack([x[k * tau:k * tau + n] for k in range(dim)], axis=1)


def _distances(points) -> np.ndarray:
    p = np.asarray(points, dtype=float)
    if p.ndim != 2 or not np.isfinite(p).all():
        raise ValueError("points 는 유한한 (n, d) 배열이어야 합니다")
    return np.sqrt(((p[:, None, :] - p[None, :, :]) ** 2).sum(axis=-1))


def persistence_h0(points) -> np.ndarray:
    """(birth=0, death=MST 변 길이) n-1 개. 끝까지 남는 성분 1개는 제외."""
    d = _distances(points)
    n = len(d)
    deaths = []
    if n > 1:
        best, used = d[0].copy(), np.zeros(n, dtype=bool)
        used[0] = True
        for _ in range(n - 1):
            j = int(np.argmin(np.where(used, np.inf, best)))
            deaths.append(best[j])
            used[j] = True
            best = np.minimum(best, d[j])
    deaths = np.sort(np.asarray(deaths, dtype=float))
    return np.column_stack((np.zeros_like(deaths), deaths))


def persistence_h1(points) -> np.ndarray:
    """H1 (birth, death) 쌍. 수명 0 은 버린다. 전체 Rips 복합체라 모든 루프는 유한한 death 를 가진다."""
    d = _distances(points)
    n = len(d)
    if n > MAX_POINTS:
        raise ValueError(f"점은 {MAX_POINTS}개 이하여야 합니다")
    edges = sorted(combinations(range(n), 2), key=lambda e: d[e])
    rank = {e: i for i, e in enumerate(edges)}
    tris = []
    for a, b, c in combinations(range(n), 3):
        ids = (rank[a, b], rank[a, c], rank[b, c])
        tris.append((max(ids), ids))  # 최대 변 순번 = 필트레이션 순서
    tris.sort()
    pivots: dict[int, int] = {}  # 최하단 행(변 순번) -> 축약된 열(비트집합)
    out = []
    for top, (i, j, k) in tris:
        col = (1 << i) | (1 << j) | (1 << k)
        while col:
            low = col.bit_length() - 1
            other = pivots.get(low)
            if other is None:
                pivots[low] = col
                birth, death = d[edges[low]], d[edges[top]]
                if death > birth:
                    out.append((birth, death))
                break
            col ^= other
    return np.asarray(sorted(out), dtype=float).reshape(-1, 2)


def persistence_entropy(diagram) -> float:
    """-sum p log p, p = 수명/총수명. 빈 도표는 0."""
    dg = np.asarray(diagram, dtype=float).reshape(-1, 2)
    life = dg[:, 1] - dg[:, 0]
    life = life[life > 0]
    if not life.size:
        return 0.0
    p = life / life.sum()
    return float(-(p * np.log(p)).sum())


def landscape_norm(diagram, p: int = 1) -> float:
    """전체 랜드스케이프(모든 층 k)의 L^p 노름, 닫힌 식.

    각 t 에서 층들은 텐트 함수 값의 재배열이므로 sum_k int lambda_k^p = sum_i int tent_i^p
    = sum_i 2 h_i^(p+1)/(p+1), h = 수명/2.
    """
    if p not in (1, 2):
        raise ValueError("p 는 1 또는 2")
    dg = np.asarray(diagram, dtype=float).reshape(-1, 2)
    h = (dg[:, 1] - dg[:, 0]) / 2.0
    return float((2.0 * np.sum(h ** (p + 1)) / (p + 1)) ** (1.0 / p))


def rolling_early_warning(returns, window: int = 50, dim: int = 3, tau: int = 1,
                          baseline: int = 250, min_history: int = 60) -> dict:
    """t 시점 값은 returns[:t+1] 만 사용한다.

    l1, l2, entropy: 최근 window 개의 H1 지표. index: l2 를 직전 baseline 개(t 제외)로 표준화한 z.
    창에 NaN 이 있거나 과거가 min_history 미만이거나 과거 분산이 0 이면 NaN (값을 지어내지 않는다).
    """
    r = np.asarray(returns, dtype=float)
    if not 2 <= min_history <= baseline:
        raise ValueError("2 <= min_history <= baseline 이어야 합니다")
    if not 1 <= window - (dim - 1) * tau <= MAX_POINTS:
        raise ValueError("임베딩 점 개수가 범위를 벗어납니다")
    out = {k: np.full(r.size, np.nan) for k in ("l1", "l2", "entropy", "index")}
    for t in range(window - 1, r.size):
        w = r[t - window + 1:t + 1]
        if not np.isfinite(w).all():
            continue
        dg = persistence_h1(takens_embedding(w, dim, tau))
        out["l1"][t] = landscape_norm(dg, 1)
        out["l2"][t] = landscape_norm(dg, 2)
        out["entropy"][t] = persistence_entropy(dg)
        past = out["l2"][max(0, t - baseline):t]
        past = past[np.isfinite(past)]
        if past.size >= min_history and past.std() > 0:
            out["index"][t] = (out["l2"][t] - past.mean()) / past.std()
    return out
