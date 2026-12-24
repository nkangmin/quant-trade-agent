"""포트폴리오 최적화 순수 수학 라이브러리 (numpy/scipy). 주문·한도 판정은 하지 않는다."""
from __future__ import annotations

import math

import numpy as np
from scipy.cluster.hierarchy import fcluster, leaves_list, linkage, to_tree
from scipy.optimize import linprog, minimize
from scipy.special import logsumexp
from scipy.spatial.distance import squareform


def _sym(a):
    return (a + a.T) / 2.0


def _returns(returns):
    """(n,p) 유한 수익률만 받는다. 표본 1개·NaN 으로는 공분산을 만들지 않는다."""
    X = np.asarray(returns, float)
    if X.ndim != 2 or X.shape[0] < 2 or X.shape[1] < 1 or not np.isfinite(X).all():
        raise ValueError(f"공분산 입력 불가: 표본 2개 이상의 유한한 (n,p) 행렬이 필요 (shape={X.shape})")
    return X


def ledoit_wolf(returns, target: str = "identity"):
    """Ledoit-Wolf(2004) 축소 공분산. returns (n,p). 반환 (cov, shrinkage in [0,1]).

    target='identity': mu*I (mu=tr(S)/p), 'constant_corr': 평균상관 상수상관 행렬.
    """
    X = _returns(returns)
    n, p = X.shape
    flat = np.ptp(X, axis=0) == 0
    if flat.all() or (target == "constant_corr" and flat.any()):
        raise ValueError("공분산 입력 불가: 분산 0 인 자산")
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
    X = _returns(returns)
    n, p = X.shape
    if (np.ptp(X, axis=0) == 0).any():
        raise ValueError("공분산 입력 불가: 분산 0 인 자산")
    X = X - X.mean(axis=0)
    S = X.T @ X / n
    sd = np.sqrt(np.diag(S))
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
    R, w = np.asarray(scenarios, float), np.asarray(w, float)
    if not (np.isfinite(R).all() and np.isfinite(w).all()):
        raise ValueError("CVaR: NaN/inf 입력")   # NaN 위험값은 '한도 초과' 비교를 거짓으로 만든다
    loss = -R @ w
    S = len(loss)
    s = np.sort(loss)
    idx = min(max(int(math.ceil(alpha * S - 1e-9)) - 1, 0), S - 1)
    t = s[idx]
    return float(t + np.maximum(loss - t, 0).sum() / ((1 - alpha) * S))


def cvar_optimize(scenarios, target_cvar: float | None = None, alpha: float = 0.95,
                  long_only: bool = True, max_weight: float = 1.0):
    """CVaR LP. target_cvar 없으면 CVaR 최소화, 있으면 CVaR<=target 아래 기대수익 최대(불가능하면 최소화 해를 목표까지 줄이고 나머지 현금)."""
    R = _returns(scenarios)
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
    if mode == "target_infeasible_min_cvar":        # 목표 초과분은 줄이고 나머지는 현금(fail-closed)
        got = portfolio_cvar(w, R, alpha)
        if not target_cvar >= 0:                    # 음수·NaN 목표
            w = w * 0.0
        elif got > target_cvar:
            w = w * (target_cvar / got)
    return {"weights": w, "cvar": portfolio_cvar(w, R, alpha), "mode": mode}


def fractional_kelly(mu, sigma2, uncertainty: float = 0.0, jsd: float = 0.0,
                     cap: float = 0.5, lam: float = 2.0) -> float:
    """cap*(mu/sigma2)*(1-u)*exp(-lam*jsd), 음수는 0. u는 [0,1]로 자른다."""
    if not all(math.isfinite(float(x)) for x in (mu, sigma2, uncertainty, jsd, cap, lam)) or sigma2 <= 0:
        return 0.0
    u = min(max(float(uncertainty), 0.0), 1.0)
    f = cap * (mu / sigma2) * (1 - u) * math.exp(-lam * max(float(jsd), 0.0))
    return float(max(f, 0.0))


# --- V12: 롱온리 배분기. 비중 >= 0, <= max_weight(스칼라/벡터), 합 min(1, 상한합); 남는 몫은 현금. ---

def _finite(x, name):
    x = np.asarray(x, float)
    if not np.isfinite(x).all():
        raise ValueError(f"{name}: NaN/inf 입력")
    return x


def _caps(max_weight, n):
    c = np.broadcast_to(_finite(max_weight, "max_weight"), (n,))
    if (c < 0).any():
        raise ValueError("max_weight 는 0 이상")
    return np.minimum(c, 1.0)


def _cov_in(cov):
    """유한·정방·양의 분산만 받는다. 특이행렬은 아주 작은 능선을 더해 푼다."""
    cov = np.atleast_2d(_finite(cov, "cov"))
    if cov.ndim != 2 or cov.shape[0] != cov.shape[1] or (np.diag(cov) <= 0).any():
        raise ValueError("cov: 분산이 양수인 정방행렬이 필요")
    return _sym(cov) + 1e-10 * np.diag(cov).mean() * np.eye(len(cov))


def _capped(raw, max_weight):
    """상한 초과분을 상한 미만 자산에 비례 재분배. raw 가 0 인 자산에는 주지 않는다."""
    raw = np.clip(np.asarray(raw, float), 0.0, None)
    cap = _caps(max_weight, len(raw))
    w = np.zeros(len(raw))
    free = (raw > 0) & (cap > 0)
    left = min(1.0, float(cap[free].sum()))
    while free.any():
        share = left * raw[free] / raw[free].sum()
        over = share > cap[free]
        if not over.any():
            w[free] = share
            break
        hit = np.where(free)[0][over]
        w[hit] = cap[hit]
        left -= float(cap[hit].sum())
        free[hit] = False
    return w


def garleanu_pedersen_step(w_prev, aim, trade_rate: float | None = None, cost: float | None = None,
                           risk_aversion: float = 1.0, discount: float = 0.0, decay=0.0,
                           no_trade_band: float = 0.0, max_weight=1.0):
    """Garleanu-Pedersen(2013) 부분 조정: w = w_prev + rate*(aim - w_prev).

    trade_rate 를 직접 주거나 cost(거래비용 = cost*Sigma)로 rate=a/cost 를 구한다.
    decay(신호 감쇠 속도)는 cost 방식에서만: aim /= 1 + decay*a/risk_aversion.
    |aim - w_prev| <= no_trade_band 인 자산은 거래하지 않는다. 상한·합<=1 이 밴드보다 우선.
    """
    w0, aim = _finite(w_prev, "w_prev"), _finite(aim, "aim")
    if (_finite(no_trade_band, "no_trade_band") < 0).any():
        raise ValueError("no_trade_band 는 0 이상")
    if w0.shape != aim.shape:
        raise ValueError("w_prev 와 aim 길이가 다름")
    if (trade_rate is None) == (cost is None):
        raise ValueError("trade_rate 와 cost 중 하나만 지정")
    if cost is not None:
        if not (cost >= 0 and risk_aversion > 0 and 0 <= discount < 1):
            raise ValueError("cost>=0, risk_aversion>0, 0<=discount<1 이어야 함")
        d = 1 - discount
        b = risk_aversion * d + cost * discount
        a = (-b + math.sqrt(b * b + 4 * risk_aversion * cost * d * d)) / (2 * d)
        trade_rate = a / cost if cost > 0 else 1.0
        aim = aim / (1 + np.clip(_finite(decay, "decay"), 0, None) * a / risk_aversion)
    elif np.any(decay):
        raise ValueError("decay 는 cost 방식에서만 사용")
    if not 0 <= trade_rate <= 1:
        raise ValueError("trade_rate 는 [0,1]")
    aim = np.clip(aim, 0.0, _caps(max_weight, len(aim)))
    gap = aim - w0
    w = np.where(np.abs(gap) <= no_trade_band, w0, w0 + trade_rate * gap)
    w = np.clip(w, 0.0, _caps(max_weight, len(w)))
    return w / max(1.0, float(w.sum()))


def entropy_pooling(prior, A_eq=None, b_eq=None, A_ub=None, b_ub=None, tol: float = 1e-6):
    """Meucci 엔트로피 풀링: min KL(p||prior) s.t. A_eq p = b_eq, A_ub p <= b_ub, p 는 확률.

    A 는 (뷰, 시나리오). 쌍대를 푼다. 만족할 수 없는 뷰는 ValueError.
    """
    q = _finite(prior, "prior").reshape(-1)
    if (q < 0).any() or q.sum() <= 0:
        raise ValueError("prior: 음수 없는 확률이 필요")
    q = q / q.sum()
    rows, n_eq = [], 0
    for A, b, eq in ((A_eq, b_eq, True), (A_ub, b_ub, False)):
        if A is None:
            continue
        A = np.atleast_2d(_finite(A, "A"))
        b = _finite(b, "b").reshape(-1)
        if A.shape != (len(b), len(q)):
            raise ValueError("뷰 차원 불일치")
        M = A - b[:, None]
        scale = np.abs(M).max(axis=1, keepdims=True)
        rows.append(M / np.where(scale > 0, scale, 1.0))
        n_eq += len(b) if eq else 0
    if not rows:
        return q
    M = np.vstack(rows)
    with np.errstate(divide="ignore"):
        logq = np.log(q)

    def post(lam):
        z = logq - lam @ M
        norm = logsumexp(z)
        return np.exp(z - norm), float(norm)

    def dual(lam):
        p, norm = post(lam)
        return norm, -(M @ p)

    res = minimize(dual, np.zeros(len(M)), jac=True, method="L-BFGS-B",
                   bounds=[(None, None)] * n_eq + [(0, None)] * (len(M) - n_eq),
                   options={"ftol": 1e-15, "gtol": 1e-10, "maxiter": 5000})
    p = post(res.x)[0]
    g = M @ p
    worst = max(np.abs(g[:n_eq]).max(initial=0.0), g[n_eq:].max(initial=0.0))
    if not worst <= tol:
        raise ValueError(f"엔트로피 풀링: 뷰를 만족할 수 없음 (위반 {worst:.2e})")
    return p


def herc_weights(cov, n_clusters: int | None = None, max_weight=1.0):
    """Raffinot HERC: Ward 덴드로그램 상위 분기에서 군집 위험 합에 반비례 배분, 군집 안은 역분산."""
    cov = _cov_in(cov)
    n = len(cov)
    if n == 1:
        return _capped(np.ones(1), max_weight)
    _, dist = _corr_dist(cov)
    np.fill_diagonal(dist, 0.0)
    link = linkage(squareform(_sym(dist), checks=False), method="ward")
    k = min(max(n_clusters or int(round(math.sqrt(n))), 2), n)
    first_split = 2 * n - k  # 이 id 이상인 노드(마지막 k-1 병합)만 가른다

    def risk(node):
        if node.id < first_split:
            return _cluster_var(cov, node.pre_order())
        return risk(node.left) + risk(node.right)

    w = np.zeros(n)

    def alloc(node, budget):
        if node.id < first_split:
            idx = node.pre_order()
            w[idx] = budget * _ivp(cov[np.ix_(idx, idx)])
            return
        r0, r1 = risk(node.left), risk(node.right)
        alloc(node.left, budget * r1 / (r0 + r1))
        alloc(node.right, budget * r0 / (r0 + r1))

    alloc(to_tree(link), 1.0)
    return _capped(w, max_weight)


def erc_weights(cov, max_weight=1.0, iters: int = 1000, tol: float = 1e-10):
    """동일 위험기여(좌표하강). 상한에 걸리면 초과분을 비례 재분배하므로 위험기여는 더 이상 같지 않다."""
    cov = _cov_in(cov)
    d = np.diag(cov)
    b = 1.0 / len(cov)
    x = 1.0 / np.sqrt(d)
    x /= math.sqrt(x @ cov @ x)
    for _ in range(iters):
        old = x.copy()
        for i in range(len(x)):
            c = cov[i] @ x - d[i] * x[i]
            x[i] = (-c + math.sqrt(c * c + 4 * d[i] * b)) / (2 * d[i])
        if np.abs(x - old).max() <= tol * x.max():
            break
    return _capped(x / x.sum(), max_weight)


def max_diversification_weights(cov, max_weight=1.0):
    """분산비율 w'sigma / sqrt(w'Cov w) 최대화(SLSQP). 실패하면 ValueError."""
    cov = _cov_in(cov)
    cov = cov / np.diag(cov).mean()
    sd = np.sqrt(np.diag(cov))
    cap = _caps(max_weight, len(sd))
    total = min(1.0, float(cap.sum()))
    if total <= 0:
        return np.zeros(len(sd))

    def neg_ratio(w):
        cw = cov @ w
        vol = math.sqrt(max(w @ cw, 1e-16))
        return -(w @ sd) / vol, -(sd / vol - (w @ sd) * cw / vol ** 3)

    res = minimize(neg_ratio, _capped(1.0 / sd, cap), jac=True, method="SLSQP",
                   bounds=[(0.0, c) for c in cap],
                   constraints={"type": "eq", "fun": lambda w: w.sum() - total},
                   options={"ftol": 1e-12, "maxiter": 1000})
    if not res.success:
        raise ValueError(f"최대분산화 실패: {res.message}")
    w = np.clip(res.x, 0.0, cap)
    return w * min(1.0, total / w.sum())


def portfolio_cdar(w, returns, alpha: float = 0.95) -> float:
    """누적(비복리) 수익 낙폭의 CDaR_alpha (양수=낙폭). 시작점 0 을 첫 고점으로 둔다."""
    path = np.cumsum(np.asarray(returns, float) @ np.asarray(w, float))
    dd = np.maximum(np.maximum.accumulate(path), 0.0) - path
    return portfolio_cvar(np.ones(1), -dd[:, None], alpha)


def cdar_optimize(returns, target_cdar: float | None = None, alpha: float = 0.95, max_weight=1.0):
    """CDaR LP(Chekhlov et al.). returns (T,n) 시간순. 반환 형식은 cvar_optimize 와 같다."""
    R = _returns(returns)
    T, n = R.shape
    cap = _caps(max_weight, n)
    total = min(1.0, float(cap.sum()))
    I = np.eye(T)
    O = np.zeros((T, T))
    z = np.zeros((T, 1))
    # 변수: w(n), u(T) 낙폭, t, s(T)
    A_ub = np.vstack([
        np.hstack([-R, np.eye(T, k=-1) - I, z, O]),          # u_{k-1} - r_k.w - u_k <= 0
        np.hstack([np.zeros((T, n)), I, z - 1.0, -I]),       # u_k - t - s_k <= 0
    ])
    b_ub = np.zeros(2 * T)
    cmin = np.concatenate([np.zeros(n + T), [1.0], np.full(T, 1.0 / ((1 - alpha) * T))])
    A_eq = np.concatenate([np.ones(n), np.zeros(2 * T + 1)])[None, :]
    bounds = [(0.0, c) for c in cap] + [(0, None)] * T + [(None, None)] + [(0, None)] * T

    def solve(c, Aub, bub):
        return linprog(c, A_ub=Aub, b_ub=bub, A_eq=A_eq, b_eq=[total], bounds=bounds, method="highs")

    res, mode = None, "min_cdar"
    if target_cdar is not None:
        cret = np.concatenate([-R.mean(axis=0), np.zeros(2 * T + 1)])
        res = solve(cret, np.vstack([A_ub, cmin]), np.append(b_ub, target_cdar))
        mode = "target"
        if res.status != 0:
            res, mode = None, "target_infeasible_min_cdar"
    if res is None:
        res = solve(cmin, A_ub, b_ub)
    if res.status != 0:
        raise ValueError(f"CDaR LP 실패: {res.message}")
    w = np.clip(res.x[:n], 0.0, cap)
    if mode == "target_infeasible_min_cdar":        # 목표 초과분은 줄이고 나머지는 현금(fail-closed)
        got = portfolio_cdar(w, R, alpha)
        if not target_cdar >= 0:                    # 음수·NaN 목표
            w = w * 0.0
        elif got > target_cdar:
            w = w * (target_cdar / got)
    return {"weights": w, "cdar": portfolio_cdar(w, R, alpha), "mode": mode}


def grossman_zhou_scale(equity_curve, floor: float = 0.15, soft: float = 0.10) -> float:
    """낙폭 기반 총노출 배수 [0,1] (줄이기만). soft 이하 1, floor 이상 0, 사이는 GZ 쿠션 비율.

    빈 곡선·NaN·0 이하 자산은 0 (fail-closed).
    """
    if not 0 <= soft < floor < 1:
        raise ValueError("0 <= soft < floor < 1 이어야 함")
    e = np.asarray(equity_curve, float).reshape(-1)
    if not len(e) or not np.isfinite(e).all() or (e <= 0).any():
        return 0.0
    dd = 1.0 - float(e[-1] / e.max())
    if dd <= soft:
        return 1.0
    m = ((floor - dd) / (1 - dd)) / ((floor - soft) / (1 - soft))
    return float(min(max(m, 0.0), 1.0))


def fractional_kelly_uncertainty(mu, sigma2, mu_se, max_fraction: float = 0.5,
                                 max_weight: float = 1.0) -> float:
    """Baker-McHale(2013) 축소: k = mu^2/(mu^2 + se^2), f = min(k, max_fraction)*mu/sigma2.

    mu_se 는 mu 추정 표준오차. 음수 엣지·비유한 입력은 0, 결과는 [0, max_weight].
    """
    if (not all(map(math.isfinite, (mu, sigma2, mu_se, max_fraction, max_weight))) or mu <= 0 or sigma2 <= 0
            or mu_se < 0 or max_fraction < 0 or max_weight < 0):
        return 0.0
    k = 1.0 / (1.0 + (mu_se / mu) ** 2)
    return float(min(max(min(k, max_fraction) * mu / sigma2, 0.0), max_weight))
