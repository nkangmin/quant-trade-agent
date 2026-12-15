"""포트폴리오 최적화 순수 수학 라이브러리 (numpy/scipy). 주문·한도 판정은 하지 않는다."""
from __future__ import annotations

import math

import numpy as np
from scipy.cluster.hierarchy import fcluster, leaves_list, linkage
from scipy.optimize import linprog
from scipy.spatial.distance import squareform


def _sym(a):
    return (a + a.T) / 2.0


def ledoit_wolf(returns, target: str = "identity"):
    """Ledoit-Wolf(2004) 축소 공분산. returns (n,p). 반환 (cov, shrinkage in [0,1]).

    target='identity': mu*I (mu=tr(S)/p), 'constant_corr': 평균상관 상수상관 행렬.
    """
    X = np.asarray(returns, float)
    n, p = X.shape
    X = X - X.mean(axis=0)
    S = X.T @ X / n
    if target == "constant_corr":
        sd = np.sqrt(np.diag(S))
        C = S / np.outer(sd, sd)
        rbar = (C.sum() - p) / (p * (p - 1)) if p > 1 else 0.0
        F = rbar * np.outer(sd, sd)
        np.fill_diagonal(F, np.diag(S))
    else:
        F = np.trace(S) / p * np.eye(p)
    d2 = float(((S - F) ** 2).sum())
    if d2 <= 0:
        return S, 0.0
    b2 = sum(float(((np.outer(x, x) - S) ** 2).sum()) for x in X) / n ** 2
    sh = float(min(max(b2 / d2, 0.0), 1.0))
    return _sym(sh * F + (1 - sh) * S), sh


def rmt_clean_cov(returns):
    """Marchenko-Pastur 상한 이하 고유값을 평균으로 치환한 공분산(상관행렬 기준, 대각 보존)."""
    X = np.asarray(returns, float)
    n, p = X.shape
    X = X - X.mean(axis=0)
    S = X.T @ X / n
    sd = np.sqrt(np.diag(S))
    sd = np.where(sd > 0, sd, 1.0)
    C = S / np.outer(sd, sd)
    vals, vecs = np.linalg.eigh(_sym(C))
    lam_max = (1 + math.sqrt(p / n)) ** 2
    noise = vals <= lam_max
    if noise.any() and not noise.all():
        vals = vals.copy()
        vals[noise] = vals[noise].mean()
    Cc = (vecs * vals) @ vecs.T
    d = np.sqrt(np.diag(Cc))
    Cc = Cc / np.outer(d, d)
    return _sym(Cc * np.outer(sd, sd))


def _ivp(cov):
    iv = 1.0 / np.diag(cov)
    return iv / iv.sum()


def _cluster_var(cov, idx):
    sub = cov[np.ix_(idx, idx)]
    w = _ivp(sub)
    return float(w @ sub @ w)


def _corr_dist(cov):
    sd = np.sqrt(np.diag(cov))
    corr = np.clip(cov / np.outer(sd, sd), -1, 1)
    return corr, np.sqrt(np.clip((1 - corr) / 2.0, 0, None))


def hrp_weights(cov):
    """López de Prado HRP: 상관거리 -> 연결 -> quasi-diag -> 재귀 이분."""
    cov = np.asarray(cov, float)
    p = len(cov)
    if p == 1:
        return np.ones(1)
    _, dist = _corr_dist(cov)
    np.fill_diagonal(dist, 0.0)
    link = linkage(squareform(_sym(dist), checks=False), method="single")
    order = list(leaves_list(link))
    w = np.ones(p)
    items = [order]
    while items:
        items = [c[j:k] for c in items for j, k in ((0, len(c) // 2), (len(c) // 2, len(c))) if len(c) > 1]
        for i in range(0, len(items), 2):
            c0, c1 = items[i], items[i + 1]
            v0, v1 = _cluster_var(cov, c0), _cluster_var(cov, c1)
            a = 1 - v0 / (v0 + v1)
            w[c0] *= a
            w[c1] *= 1 - a
    return w / w.sum()


def _min_var(cov, mu=None):
    inv = np.linalg.pinv(cov)
    one = np.ones(len(cov))
    v = inv @ (one if mu is None else mu)
    s = v.sum()
    return v / s if abs(s) > 1e-12 else one / len(cov)


def nco_weights(cov, n_clusters: int | None = None, mu=None):
    """NCO: 군집 내 최소분산 + 군집 간 최소분산. 합 1 (mu 주면 최대 샤프 방향)."""
    cov = np.asarray(cov, float)
    p = len(cov)
    if p == 1:
        return np.ones(1)
    _, dist = _corr_dist(cov)
    np.fill_diagonal(dist, 0.0)
    link = linkage(squareform(_sym(dist), checks=False), method="ward")
    k = n_clusters or max(2, int(round(math.sqrt(p))))
    k = min(k, p)
    labels = fcluster(link, k, criterion="maxclust")
    groups = [np.where(labels == g)[0] for g in np.unique(labels)]
    W = np.zeros((p, len(groups)))
    for j, g in enumerate(groups):
        sub_mu = None if mu is None else np.asarray(mu, float)[g]
        W[g, j] = _min_var(cov[np.ix_(g, g)], sub_mu)
    cc = W.T @ cov @ W
    cmu = None if mu is None else W.T @ np.asarray(mu, float)
    wi = _min_var(cc, cmu) if len(groups) > 1 else np.ones(1)
    w = W @ wi
    return w / w.sum()


def black_litterman(cov, w_mkt, risk_aversion=2.5, tau=0.05, P=None, Q=None, Omega=None):
    """Black-Litterman. 반환 (mu_post, cov_post). 뷰 없으면 mu=pi(균형수익률)."""
    cov = np.asarray(cov, float)
    w_mkt = np.asarray(w_mkt, float)
    pi = risk_aversion * cov @ w_mkt
    tS = tau * cov
    if P is None or len(np.atleast_2d(P)) == 0:
        return pi, cov + tS
    P = np.atleast_2d(np.asarray(P, float))
    Q = np.asarray(Q, float).reshape(-1)
    Om = np.asarray(Omega, float)
    if Om.ndim == 1:
        Om = np.diag(Om)
    A = P @ tS @ P.T + Om
    K = tS @ P.T @ np.linalg.pinv(A)
    mu = pi + K @ (Q - P @ pi)
    M = tS - K @ P @ tS
    return mu, cov + _sym(M)


def anip_views(beliefs, assets=None, k: float = 1.0):
    """ANIP 믿음 -> (P, Q, Omega). Omega_ii = std^2 * (1 + k*uncertainty) (소수 단위, bps/1e4).

    beliefs 항목: symbol(또는 asset), expected_return_bps, return_std_bps, epistemic_uncertainty.
    assets 주면 해당 자산 열에 1, 없으면 믿음 순서대로 단위행렬.
    """
    rows, Q, om = [], [], []
    for i, b in enumerate(beliefs):
        if assets is not None:
            sym = b.get("symbol", b.get("asset"))
            if sym not in assets:
                continue
            j = list(assets).index(sym)
            n = len(assets)
        else:
            j, n = i, len(beliefs)
        r = np.zeros(n)
        r[j] = 1.0
        rows.append(r)
        Q.append(float(b["expected_return_bps"]) / 1e4)
        u = max(float(b.get("epistemic_uncertainty", 0.0)), 0.0)
        om.append((float(b["return_std_bps"]) / 1e4) ** 2 * (1 + k * u))
    if not rows:
        return np.zeros((0, len(assets) if assets is not None else 0)), np.zeros(0), np.zeros((0, 0))
    return np.array(rows), np.array(Q), np.diag(om)


def portfolio_cvar(w, scenarios, alpha: float = 0.95) -> float:
    """시나리오 수익 (S,n) 기준 CVaR_alpha(손실, 양수=손실). Rockafellar-Uryasev 최소화 해."""
    loss = -np.asarray(scenarios, float) @ np.asarray(w, float)
    S = len(loss)
    s = np.sort(loss)
    idx = min(max(int(math.ceil(alpha * S - 1e-9)) - 1, 0), S - 1)
    t = s[idx]
    return float(t + np.maximum(loss - t, 0).sum() / ((1 - alpha) * S))


def cvar_optimize(scenarios, target_cvar: float | None = None, alpha: float = 0.95,
                  long_only: bool = True, max_weight: float = 1.0):
    """CVaR LP. target_cvar 없으면 CVaR 최소화, 있으면 CVaR<=target 아래 기대수익 최대(불가능하면 최소화)."""
    R = np.asarray(scenarios, float)
    S, n = R.shape
    c_ = 1.0 / ((1 - alpha) * S)
    # 변수: w(n), t, u(S)
    A_ub = np.hstack([-R, -np.ones((S, 1)), -np.eye(S)])  # -r.w - t - u <= 0
    b_ub = np.zeros(S)
    A_eq = np.concatenate([np.ones(n), [0.0], np.zeros(S)])[None, :]
    bounds = [((0.0 if long_only else -max_weight), max_weight)] * n + [(None, None)] + [(0, None)] * S
    cmin = np.concatenate([np.zeros(n), [1.0], np.full(S, c_)])

    def solve(c, Aub, bub):
        return linprog(c, A_ub=Aub, b_ub=bub, A_eq=A_eq, b_eq=[1.0], bounds=bounds, method="highs")

    res, mode = None, "min_cvar"
    if target_cvar is not None:
        cret = np.concatenate([-R.mean(axis=0), [0.0], np.zeros(S)])
        Aub = np.vstack([A_ub, cmin[None, :]])
        bub = np.concatenate([b_ub, [target_cvar]])
        res = solve(cret, Aub, bub)
        mode = "target"
        if res.status != 0:
            res = None
    if res is None:
        res = solve(cmin, A_ub, b_ub)
        mode = "min_cvar" if target_cvar is None else "target_infeasible_min_cvar"
    if res.status != 0:
        raise ValueError(f"CVaR LP 실패: {res.message}")
    w = res.x[:n]
    return {"weights": w, "cvar": portfolio_cvar(w, R, alpha), "mode": mode}


def fractional_kelly(mu, sigma2, uncertainty: float = 0.0, jsd: float = 0.0,
                     cap: float = 0.5, lam: float = 2.0) -> float:
    """cap*(mu/sigma2)*(1-u)*exp(-lam*jsd), 음수는 0. u는 [0,1]로 자른다."""
    if sigma2 <= 0:
        return 0.0
    u = min(max(float(uncertainty), 0.0), 1.0)
    f = cap * (mu / sigma2) * (1 - u) * math.exp(-lam * max(float(jsd), 0.0))
    return float(max(f, 0.0))
