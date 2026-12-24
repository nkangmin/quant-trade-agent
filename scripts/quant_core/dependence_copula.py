"""꼬리 의존·상관 네트워크·교차자산 Hawkes 전염. 창 통계는 넘겨받은 표본만 쓴다."""
from __future__ import annotations

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy import optimize, signal, stats
from scipy.sparse.csgraph import minimum_spanning_tree, shortest_path
from scipy.special import gammaln


def _pairs(x, y):
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    ok = np.isfinite(x) & np.isfinite(y)
    return x[ok], y[ok]


def _pobs(x):
    return stats.rankdata(x, axis=-1) / (x.shape[-1] + 1)


MIN_TAIL_OBS = 3     # 경험적 추정: 기대 꼬리 표본 n*q 의 하한
MIN_FIT_N = 30       # 모수적 추정(t·Clayton)의 최소 표본


def _enough(x, y, need: float) -> bool:
    return len(x) >= need - 1e-9 and len(x) > 1 and np.ptp(x) > 0 and np.ptp(y) > 0


def empirical_lower_tail(x, y, q: float = 0.05) -> float:
    """lambda_L(q) = P(U<=q, V<=q)/q (의사관측)."""
    x, y = _pairs(x, y)
    if not _enough(x, y, MIN_TAIL_OBS / q):
        return float("nan")
    return float(min(np.mean((_pobs(x) <= q) & (_pobs(y) <= q)) / q, 1.0))


def rolling_lower_tail(x, y, window: int = 250, q: float = 0.05) -> np.ndarray:
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    out = np.full(len(x), np.nan)
    if len(x) >= window and window * q >= MIN_TAIL_OBS - 1e-9:
        xw, yw = sliding_window_view(x, window), sliding_window_view(y, window)
        hit = (_pobs(xw) <= q) & (_pobs(yw) <= q)
        lam = np.minimum(hit.mean(-1) / q, 1.0)
        ok = np.isfinite(xw).all(-1) & np.isfinite(yw).all(-1) & (np.ptp(xw, axis=-1) > 0) & (np.ptp(yw, axis=-1) > 0)
        out[window - 1:] = np.where(ok, lam, np.nan)
    return out


def student_t_lower_tail(x, y, nus=(2, 3, 4, 5, 6, 8, 10, 15, 20, 30, 50)) -> dict:
    """rho = sin(pi*tau/2), nu 는 격자 의사우도. lambda = 2 T_{nu+1}(-sqrt((nu+1)(1-rho)/(1+rho))).
    약한 꼬리(nu=10, rho=0.5, n=500)에서는 lambda 가 약 +0.01 높게 나온다(모의 300회)."""
    x, y = _pairs(x, y)
    if not _enough(x, y, MIN_FIT_N):
        return {"lambda_L": float("nan"), "rho": float("nan"), "nu": float("nan")}
    rho = float(np.clip(np.sin(np.pi / 2 * stats.kendalltau(x, y).statistic), -0.999, 0.999))
    u, v = _pobs(x), _pobs(y)

    def loglik(nu):
        a, b = stats.t.ppf(u, nu), stats.t.ppf(v, nu)
        quad = (a * a - 2 * rho * a * b + b * b) / (1 - rho * rho)
        const = gammaln((nu + 2) / 2) + gammaln(nu / 2) - 2 * gammaln((nu + 1) / 2) - 0.5 * np.log1p(-rho * rho)
        return np.sum(const - (nu + 2) / 2 * np.log1p(quad / nu)
                      + (nu + 1) / 2 * (np.log1p(a * a / nu) + np.log1p(b * b / nu)))

    nu = float(max(nus, key=loglik))
    lam = 2 * stats.t.cdf(-np.sqrt((nu + 1) * (1 - rho) / (1 + rho)), nu + 1)
    return {"lambda_L": float(lam), "rho": rho, "nu": nu}


def clayton_lower_tail(x, y) -> dict:
    """theta = 2 tau/(1-tau), lambda_L = 2^{-1/theta}. tau<=0 이면 0."""
    x, y = _pairs(x, y)
    if not _enough(x, y, MIN_FIT_N):
        return {"lambda_L": float("nan"), "theta": float("nan"), "tau": float("nan")}
    tau = float(stats.kendalltau(x, y).statistic)
    if tau <= 0:
        return {"lambda_L": 0.0, "theta": 0.0, "tau": tau}
    theta = 2 * tau / max(1 - tau, 1e-12)
    return {"lambda_L": float(2 ** (-1 / theta)), "theta": float(theta), "tau": tau}


def mst_fragility(returns) -> dict:
    """Mantegna 거리 sqrt(2(1-rho)) 의 MST. returns=(T, N).
    avg_path_length: 트리 위 모든 쌍의 평균 거리.
    fragility: 1 - (평균 간선 거리)/sqrt(2), [0,1]. 무상관≈0, 완전 동조=1."""
    r = np.asarray(returns, dtype=float)
    r = r[np.isfinite(r).all(axis=1)]
    n = r.shape[1]
    if n < 2 or len(r) < 3 or not (np.ptp(r, axis=0) > 0).all():
        return {"avg_path_length": float("nan"), "fragility": float("nan"), "edges": []}
    rho = np.clip(np.corrcoef(r, rowvar=False), -1, 1)
    d = np.maximum(np.sqrt(2 * (1 - rho)), 1e-7)  # csgraph 는 1e-8 이하를 간선 없음으로 본다
    np.fill_diagonal(d, 0.0)
    tree = minimum_spanning_tree(d).toarray()
    paths = shortest_path(tree, directed=False)
    edges = tree[tree > 0]
    return {"avg_path_length": float(paths.sum() / (n * (n - 1))),
            "fragility": float(np.clip(1 - edges.mean() / np.sqrt(2), 0, 1)),
            "edges": [(int(i), int(j)) for i, j in zip(*np.nonzero(tree))]}


def rolling_mst_fragility(returns, window: int = 60) -> np.ndarray:
    r = np.asarray(returns, dtype=float)
    out = np.full(len(r), np.nan)
    for t in range(window, len(r) + 1):  # 창마다 그래프 문제라 반복한다
        w = r[t - window:t]
        if np.isfinite(w).all():
            out[t - 1] = mst_fragility(w)["fragility"]
    return out


def _excite(events: np.ndarray, beta: float) -> np.ndarray:
    """S_t = sum_{s<t} exp(-beta(t-s)) n_s (자산별)."""
    d = np.exp(-beta)
    return signal.lfilter([0.0, d], [1.0, -d], events, axis=0)


def hawkes_contagion(events, mu, alpha, beta: float) -> dict:
    """다변량 이산시간 Hawkes. events=(T,N), alpha[i,j]= j 사건이 i 강도에 주는 영향.
    lambda_t 는 n_{<t} 만 쓴다. cross 는 타 자산 유래 강도."""
    n = np.asarray(events, dtype=float)
    a = np.asarray(alpha, dtype=float)
    mu = np.asarray(mu, dtype=float)
    if not all(np.isfinite(v).all() for v in (n, a, mu)):
        raise ValueError("Hawkes 입력에 NaN/inf")
    S = _excite(n, beta)
    lam = mu + S @ a.T
    cross = S @ (a - np.diag(np.diag(a))).T
    with np.errstate(divide="ignore", invalid="ignore"):
        share = np.where(lam > 0, cross / lam, 0.0)
    radius = float(np.max(np.abs(np.linalg.eigvals(a / np.expm1(beta)))))
    return {"intensity": lam, "cross": cross, "cross_share": share, "spectral_radius": radius}


def hawkes_contagion_fit(events, beta: float = 1.0) -> dict:
    """beta 고정, 자산별 포아송 우도 MLE(mu>0, alpha>=0). 표본 전체를 쓰므로 학습 구간만 넘긴다."""
    n = np.asarray(events, dtype=float)
    if not np.isfinite(n).all():
        raise ValueError("Hawkes 입력에 NaN/inf")
    X = np.column_stack([np.ones(len(n)), _excite(n, beta)])
    k = n.shape[1]
    if len(n) < 2:                   # 자료 부족은 값 없음
        return {"mu": np.full(k, np.nan), "alpha": np.full((k, k), np.nan), "beta": beta}
    coef = np.empty((k, k + 1))
    for i in range(k):
        y = n[:, i]

        def nll(p, y=y):
            lam = np.maximum(X @ p, 1e-12)
            return np.sum(lam - y * np.log(lam)), X.T @ (1 - y / lam)

        p0 = np.r_[max(y.mean(), 1e-6), np.full(k, 1e-3)]
        coef[i] = optimize.minimize(nll, p0, jac=True, method="L-BFGS-B",
                                    bounds=[(1e-8, None)] + [(0, None)] * k).x
    return {"mu": coef[:, 0], "alpha": coef[:, 1:], "beta": beta}
