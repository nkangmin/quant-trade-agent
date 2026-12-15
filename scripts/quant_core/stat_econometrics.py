"""통계·계량 도구 모음 (numpy/pandas/scipy 만 사용, 순수 함수, 인과).

국면(HMM·BOCPD), 변동성(EWMA·범위 추정·GARCH·EGARCH·HAR), 공적분(EG·Johansen·칼만),
극단값(POT-GPD), 메타라벨링(Purged K-fold·횡단면 특징·L2 로지스틱)을 담는다.
'인과'란 시점 t 의 출력이 t 까지의 입력만 쓴다는 뜻이다. 모델 적합(fit)은 주어진 표본 전체를 쓰므로
실전·백테스트에서는 과거 구간으로만 적합해야 한다.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy import optimize, stats
from scipy.signal import lfilter
from scipy.special import gammaln, logsumexp

# ----------------------------------------------------------------------------------------------
# 1. 국면
# ----------------------------------------------------------------------------------------------


def _norm_logpdf(x, mu, var):
    return -0.5 * (np.log(2 * np.pi * var) + (x[:, None] - mu[None, :]) ** 2 / var[None, :])


def _emission(returns, mu, var):
    """(T,K) 정규화된 방출확률과 행별 로그 스케일."""
    lb = _norm_logpdf(returns, mu, var)
    m = lb.max(axis=1)
    return np.exp(lb - m[:, None]) + 1e-300, m


def _forward(B, A, pi):
    T, K = B.shape
    alpha = np.empty((T, K))
    c = np.empty(T)
    a = pi * B[0]
    c[0] = a.sum()
    alpha[0] = a / c[0]
    for t in range(1, T):
        a = (alpha[t - 1] @ A) * B[t]
        c[t] = a.sum()
        alpha[t] = a / c[t]
    return alpha, c


def _backward(B, A, c):
    T, K = B.shape
    beta = np.ones((T, K))
    for t in range(T - 2, -1, -1):
        beta[t] = A @ (B[t + 1] * beta[t + 1]) / c[t + 1]
    return beta


def _baum_welch(r, mu, var, A, pi, n_iter, var_floor):
    ll_old = -np.inf
    ll = -np.inf
    for _ in range(n_iter):
        B, m = _emission(r, mu, var)
        alpha, c = _forward(B, A, pi)
        beta = _backward(B, A, c)
        ll = float(np.log(c).sum() + m.sum())
        gamma = alpha * beta
        gamma /= gamma.sum(axis=1, keepdims=True)
        xi = A * (alpha[:-1].T @ (B[1:] * beta[1:] / c[1:, None]))
        A = xi / np.maximum(xi.sum(axis=1, keepdims=True), 1e-300)
        A = np.maximum(A, 1e-6)
        A /= A.sum(axis=1, keepdims=True)
        pi = gamma[0]
        w = gamma.sum(axis=0) + 1e-12
        mu = (gamma * r[:, None]).sum(axis=0) / w
        var = np.maximum((gamma * (r[:, None] - mu[None, :]) ** 2).sum(axis=0) / w, var_floor)
        if abs(ll - ll_old) < 1e-7 * (1 + abs(ll)):
            break
        ll_old = ll
    return mu, var, A, pi, ll


def gaussian_hmm_fit(returns, n_states: int = 3, n_iter: int = 100, seed: int = 0) -> dict:
    """가우시안 방출 HMM 을 Baum-Welch(스케일링)로 적합한다. 상태는 평균 오름차순으로 정렬한다.

    초기값 여러 개(분위수 + 시드 난수) 중 로그우도 최대를 고른다.
    반환: dict(mu, var, A, pi, loglik, n_states).
    """
    r = np.asarray(returns, dtype=float)
    K = int(n_states)
    v0 = max(float(r.var()), 1e-12)
    floor = 1e-6 * v0
    rng = np.random.default_rng(seed)
    inits = [(np.quantile(r, (np.arange(K) + 0.5) / K), np.full(K, v0))]
    for _ in range(3):
        inits.append((rng.choice(r, K, replace=False), v0 * rng.uniform(0.3, 1.5, K)))
    A0 = np.full((K, K), 0.1 / max(K - 1, 1))
    np.fill_diagonal(A0, 0.9)
    best = None
    for mu0, var0 in inits:
        res = _baum_welch(r, np.array(mu0, float), np.array(var0, float), A0.copy(), np.full(K, 1 / K),
                          n_iter, floor)
        if best is None or res[4] > best[4]:
            best = res
    mu, var, A, pi, ll = best
    o = np.argsort(mu)
    return {"mu": mu[o], "var": var[o], "A": A[np.ix_(o, o)], "pi": pi[o], "loglik": ll, "n_states": K}


def hmm_filter_posterior(model: dict, returns) -> np.ndarray:
    """전방 필터링 확률 P(s_t | r_1..t) (T×K). 미래를 쓰지 않으므로 인과."""
    r = np.asarray(returns, dtype=float)
    B, _ = _emission(r, np.asarray(model["mu"]), np.asarray(model["var"]))
    alpha, _ = _forward(B, np.asarray(model["A"]), np.asarray(model["pi"]))
    return alpha


def bocpd(x, hazard: float = 1 / 100, mu0: float = 0.0, kappa0: float = 1.0, alpha0: float = 1.0,
          beta0: float = 1.0, short_run: int = 3) -> np.ndarray:
    """Adams-MacKay 베이지안 온라인 변화점 탐지 (정규-역감마 공액, 스튜던트 t 예측).

    상수 해저드에서는 P(run=0) 가 항상 hazard 이므로, 변화확률은 P(run length <= short_run | x_1..t)
    로 정의한다(변화 직후 몇 관측 안에 급등). 앞 short_run 개 관측은 정의상 1 에 가깝다.
    관측 스케일에 맞춰 beta0(≈ alpha0·분산)를 정한다. 인과.
    """
    x = np.asarray(x, dtype=float)
    T = len(x)
    out = np.empty(T)
    logR = np.array([0.0])
    mu = np.array([mu0])
    kap = np.array([kappa0])
    al = np.array([alpha0])
    be = np.array([beta0])
    lh, l1h = math.log(hazard), math.log1p(-hazard)
    for t in range(T):
        xt = x[t]
        df = 2 * al
        scale2 = be * (kap + 1) / (al * kap)
        lp = (gammaln((df + 1) / 2) - gammaln(df / 2) - 0.5 * np.log(df * np.pi * scale2)
              - (df + 1) / 2 * np.log1p((xt - mu) ** 2 / (df * scale2)))
        lj = logR + lp
        newR = np.concatenate(([logsumexp(lj + lh)], lj + l1h))
        newR -= logsumexp(newR)
        mu_n = (kap * mu + xt) / (kap + 1)
        be_n = be + kap * (xt - mu) ** 2 / (2 * (kap + 1))
        mu = np.concatenate(([mu0], mu_n))
        kap = np.concatenate(([kappa0], kap + 1))
        al = np.concatenate(([alpha0], al + 0.5))
        be = np.concatenate(([beta0], be_n))
        logR = newR
        out[t] = np.exp(logsumexp(logR[: short_run + 1]))
    return out


def regime_posterior_4(returns, full: bool = False, n_iter: int = 60, seed: int = 0):
    """3상태 HMM 의 필터 확률을 BULL/SIDEWAYS/VOLATILE/CRASH 로 매핑한다(합 1).

    매핑: 상태 표준편차가 혼합 표준편차보다 크면 변동 상태(평균<0 → CRASH, 아니면 VOLATILE),
    작으면 평균>0 → BULL, 아니면 SIDEWAYS. 모델은 입력 전체로 적합한다(적합 구간 내 필터는 인과).
    full=False 면 마지막 시점 dict, True 면 키별 T 길이 배열 dict.
    """
    r = np.asarray(returns, dtype=float)
    m = gaussian_hmm_fit(r, 3, n_iter, seed)
    post = hmm_filter_posterior(m, r)
    pooled = float(np.sqrt(np.sum(post.mean(axis=0) * m["var"])))
    names = ("BULL", "SIDEWAYS", "VOLATILE", "CRASH")
    out = {k: np.zeros(len(r)) for k in names}
    for k in range(3):
        sd = math.sqrt(m["var"][k])
        if sd > pooled:
            key = "CRASH" if m["mu"][k] < 0 else "VOLATILE"
        else:
            key = "BULL" if m["mu"][k] > 0 else "SIDEWAYS"
        out[key] += post[:, k]
    return out if full else {k: float(v[-1]) for k, v in out.items()}


# ----------------------------------------------------------------------------------------------
# 2. 변동성
# ----------------------------------------------------------------------------------------------


def ewma_vol(returns, lam: float = 0.94) -> np.ndarray:
    """RiskMetrics EWMA 변동성(기간당 표준편차). t 시점 값은 r_0..r_t 만 사용."""
    r = np.asarray(returns, dtype=float)
    s2, _ = lfilter([1 - lam], [1, -lam], r ** 2, zi=[lam * r[0] ** 2])
    return np.sqrt(s2)


def _roll_mean(a, window):
    return pd.Series(a).rolling(window).mean().to_numpy()


def parkinson(high, low, window: int = 20) -> np.ndarray:
    """파킨슨 고저 변동성(롤링, 기간당)."""
    h, l = np.asarray(high, float), np.asarray(low, float)
    return np.sqrt(_roll_mean(np.log(h / l) ** 2 / (4 * math.log(2)), window))


def garman_klass(open_, high, low, close, window: int = 20) -> np.ndarray:
    """가먼-클래스 변동성(롤링, 기간당)."""
    o, h, l, c = (np.asarray(v, float) for v in (open_, high, low, close))
    v = 0.5 * np.log(h / l) ** 2 - (2 * math.log(2) - 1) * np.log(c / o) ** 2
    return np.sqrt(np.maximum(_roll_mean(v, window), 0))


def yang_zhang(open_, high, low, close, window: int = 20) -> np.ndarray:
    """양-장 변동성(갭·드리프트에 강건, 롤링, 기간당). 첫 행은 전일 종가가 없어 NaN."""
    o, h, l, c = (np.asarray(v, float) for v in (open_, high, low, close))
    prev_c = np.concatenate(([np.nan], c[:-1]))
    ov = pd.Series(np.log(o / prev_c))
    cv = pd.Series(np.log(c / o))
    rs = pd.Series(np.log(h / c) * np.log(h / o) + np.log(l / c) * np.log(l / o))
    k = 0.34 / (1.34 + (window + 1) / (window - 1))
    var = ov.rolling(window).var() + k * cv.rolling(window).var() + (1 - k) * rs.rolling(window).mean()
    return np.sqrt(np.maximum(var.to_numpy(), 0))


def _garch_var(e2, omega, alpha, beta, v0):
    x = omega + alpha * np.concatenate(([v0], e2[:-1]))
    s2, _ = lfilter([1.0], [1.0, -beta], x, zi=[beta * v0])
    return s2


def garch11_fit(returns) -> dict:
    """GARCH(1,1) 가우시안 QMLE (평균은 표본평균 제거). 반환: omega, alpha, beta, mu, last_var, last_e2."""
    r = np.asarray(returns, dtype=float)
    mu = float(r.mean())
    e = r - mu
    sc = float(e.std()) or 1.0
    z2 = (e / sc) ** 2
    v0 = float(z2.mean())

    def nll(p):
        s2 = np.maximum(_garch_var(z2, p[0], p[1], p[2], v0), 1e-12)
        return 0.5 * float(np.sum(np.log(s2) + z2 / s2))

    best = None
    for a0, b0 in ((0.05, 0.9), (0.1, 0.8), (0.15, 0.6)):
        res = optimize.minimize(nll, [max(1 - a0 - b0, 0.01), a0, b0], method="SLSQP",
                                bounds=[(1e-6, 5), (1e-6, 0.999), (1e-6, 0.999)],
                                constraints=[{"type": "ineq", "fun": lambda p: 0.9995 - p[1] - p[2]}])
        if best is None or res.fun < best.fun:
            best = res
    om, al, be = best.x
    s2 = _garch_var(z2, om, al, be, v0)
    return {"omega": float(om * sc ** 2), "alpha": float(al), "beta": float(be), "mu": mu,
            "last_var": float(s2[-1] * sc ** 2), "last_e2": float(e[-1] ** 2), "loglik": -float(best.fun)}


def garch11_forecast(model: dict, h: int = 1) -> np.ndarray:
    """향후 h 기간 조건부 분산 예측(1~h 스텝). 장기분산 omega/(1-alpha-beta)로 수렴."""
    a, b, w = model["alpha"], model["beta"], model["omega"]
    s = w + a * model["last_e2"] + b * model["last_var"]
    out = [s]
    for _ in range(h - 1):
        s = w + (a + b) * s
        out.append(s)
    return np.array(out)


_EZ = math.sqrt(2 / math.pi)


def _egarch_path(e, sc, omega, alpha, gamma, beta):
    T = len(e)
    lv = np.empty(T)
    cur = omega / (1 - beta)
    for t in range(T):
        lv[t] = cur
        z = e[t] / math.exp(0.5 * cur)
        cur = omega + beta * cur + alpha * (abs(z) - _EZ) + gamma * z
    return lv, cur


def egarch11_fit(returns, maxiter: int = 600) -> dict:
    """간단형 EGARCH(1,1): ln s2_t = w + b ln s2_{t-1} + a(|z|-E|z|) + g z (가우시안 QMLE, Nelder-Mead)."""
    r = np.asarray(returns, dtype=float)
    mu = float(r.mean())
    e = r - mu
    sc = float(e.std()) or 1.0
    es = e / sc

    def nll(p):
        if abs(p[3]) >= 0.999:
            return 1e12
        lv, _ = _egarch_path(es, 1.0, *p)
        if not np.all(np.isfinite(lv)) or np.max(np.abs(lv)) > 30:
            return 1e12
        return 0.5 * float(np.sum(lv + es ** 2 * np.exp(-lv)))

    res = optimize.minimize(nll, [0.0, 0.1, -0.02, 0.9], method="Nelder-Mead",
                            options={"maxiter": maxiter, "xatol": 1e-4, "fatol": 1e-6})
    om, al, ga, be = res.x
    lv, nxt = _egarch_path(es, 1.0, om, al, ga, be)
    return {"omega": float(om), "alpha": float(al), "gamma": float(ga), "beta": float(be), "mu": mu,
            "scale": sc, "next_logvar": float(nxt), "loglik": -float(res.fun)}


def egarch11_forecast(model: dict, h: int = 1) -> np.ndarray:
    """h 스텝 분산 예측. 1스텝은 정확, 이후는 충격 기댓값 0(Jensen 보정 생략)으로 로그분산을 전개한다."""
    lv = model["next_logvar"]
    out = []
    for _ in range(h):
        out.append(math.exp(lv) * model["scale"] ** 2)
        lv = model["omega"] + model["beta"] * lv
    return np.array(out)


def _har_features(rv):
    rv = np.asarray(rv, dtype=float)
    cs = np.concatenate(([0.0], np.cumsum(rv)))
    n = len(rv)
    idx = np.arange(21, n)  # 월 평균은 22개 필요
    d = rv[idx]
    w = (cs[idx + 1] - cs[idx - 4]) / 5
    m = (cs[idx + 1] - cs[idx - 21]) / 22
    return idx, np.column_stack([np.ones(len(idx)), d, w, m])


def har_rv_fit(rv) -> dict:
    """HAR-RV(Corsi): RV_{t+1} = c + b_d RV_t + b_w mean_5 + b_m mean_22, OLS."""
    rv = np.asarray(rv, dtype=float)
    idx, X = _har_features(rv)
    keep = idx[:-1] if idx[-1] == len(rv) - 1 else idx
    X = X[: len(keep)]
    y = rv[keep + 1]
    coef, *_ = np.linalg.lstsq(X, y, rcond=None)
    res = y - X @ coef
    r2 = 1 - float(res @ res) / max(float(((y - y.mean()) ** 2).sum()), 1e-300)
    return {"coef": coef, "r2": r2}


def har_rv_forecast(model: dict, rv) -> float:
    """주어진 rv 의 마지막 값 기준 다음 기간 RV 예측."""
    rv = np.asarray(rv, dtype=float)
    x = np.array([1.0, rv[-1], rv[-5:].mean(), rv[-22:].mean()])
    return float(x @ model["coef"])


# ----------------------------------------------------------------------------------------------
# 3. 공적분
# ----------------------------------------------------------------------------------------------


def _adf_stat(e, lags: int = 1) -> float:
    """상수·추세 없는 ADF(잔차용) t-통계량."""
    de = np.diff(e)
    T = len(de)
    y = de[lags:]
    cols = [e[lags:-1] if lags else e[:-1]]
    for i in range(1, lags + 1):
        cols.append(de[lags - i: T - i])
    X = np.column_stack(cols)
    coef, *_ = np.linalg.lstsq(X, y, rcond=None)
    res = y - X @ coef
    s2 = float(res @ res) / (len(y) - X.shape[1])
    cov = s2 * np.linalg.inv(X.T @ X)
    return float(coef[0] / math.sqrt(cov[0, 0]))


def engle_granger(y, x, lags: int = 1, crit: float = -3.34) -> dict:
    """Engle-Granger 2단계: y = a + b x + e 의 잔차에 ADF. 임계값은 MacKinnon 근사(5%, 2변수) -3.34.

    한계: 고정 임계값 근사이며 lags·표본 길이에 따른 보정은 없다.
    반환: alpha, beta, adf_stat, crit, cointegrated, resid.
    """
    y = np.asarray(y, float)
    x = np.asarray(x, float)
    X = np.column_stack([np.ones_like(x), x])
    coef, *_ = np.linalg.lstsq(X, y, rcond=None)
    e = y - X @ coef
    st = _adf_stat(e, lags)
    return {"alpha": float(coef[0]), "beta": float(coef[1]), "adf_stat": st, "crit": crit,
            "cointegrated": bool(st < crit), "resid": e}


_JOH_CRIT5 = {2: [15.41, 3.76], 3: [29.68, 15.41, 3.76], 4: [47.21, 29.68, 15.41, 3.76],
              5: [68.52, 47.21, 29.68, 15.41, 3.76]}


def johansen_trace(X, k_ar_diff: int = 1) -> dict:
    """Johansen 트레이스 검정 간이판(VECM, 차분 래그 k_ar_diff, 비제한 상수).

    한계: 임계값은 Osterwald-Lenum 5%(상수 없는 공적분 사례 근사) n=2..5 변수 고정표이고,
    결정론항 사례 선택·소표본 보정이 없다. 판정은 참고용이며 2변수에는 engle_granger 와 병행한다.
    반환: eigvals, trace, crit5, rank(순차 기각으로 추정한 공적분 계수), beta(고유벡터, 첫 열이 최대).
    """
    X = np.asarray(X, float)
    T0, n = X.shape
    dX = np.diff(X, axis=0)
    p = k_ar_diff
    Z0 = dX[p:]
    Z1 = X[p:-1]
    reg = [np.ones((len(Z0), 1))] + [dX[p - i: len(dX) - i] for i in range(1, p + 1)]
    W = np.hstack(reg)
    M = np.eye(len(W)) - W @ np.linalg.pinv(W)
    R0, R1 = M @ Z0, M @ Z1
    T = len(R0)
    S00, S11, S01 = R0.T @ R0 / T, R1.T @ R1 / T, R0.T @ R1 / T
    mat = np.linalg.solve(S11, S01.T @ np.linalg.solve(S00, S01))
    w, v = np.linalg.eig(mat)
    o = np.argsort(-w.real)
    lam = np.clip(w.real[o], 0, 1 - 1e-12)
    v = v.real[:, o]
    trace = np.array([-T * np.log1p(-lam[r:]).sum() for r in range(n)])
    crit = np.array(_JOH_CRIT5.get(n, [np.nan] * n))
    rank = 0
    while rank < n and trace[rank] > crit[rank]:
        rank += 1
    return {"eigvals": lam, "trace": trace, "crit5": crit, "rank": rank, "beta": v}


def kalman_hedge_ratio(y, x, delta: float = 1e-4, obs_var: float = 1e-2, p0: float = 1.0) -> dict:
    """시변 [alpha, beta] 를 랜덤워크 상태로 둔 칼만 필터 (y = alpha + beta x + v). 인과.

    상태 잡음 Q = delta/(1-delta)·I. 반환: alpha, beta, resid(사전 예측오차), spread_var.
    """
    y = np.asarray(y, float)
    x = np.asarray(x, float)
    T = len(y)
    th = np.zeros(2)
    P = np.eye(2) * p0
    Q = np.eye(2) * delta / (1 - delta)
    a, b, e, S = (np.empty(T) for _ in range(4))
    for t in range(T):
        P = P + Q
        h = np.array([1.0, x[t]])
        err = y[t] - h @ th
        s = h @ P @ h + obs_var
        K = P @ h / s
        th = th + K * err
        P = P - np.outer(K, h) @ P
        a[t], b[t], e[t], S[t] = th[0], th[1], err, s
    return {"alpha": a, "beta": b, "resid": e, "spread_var": S}


# ----------------------------------------------------------------------------------------------
# 4. EVT
# ----------------------------------------------------------------------------------------------


def pot_gpd_fit(losses, q: float = 0.95) -> dict:
    """초과분(POT)에 GPD 를 MLE 로 적합. 반환: xi, beta, threshold, n_exc, n."""
    L = np.asarray(losses, float)
    u = float(np.quantile(L, q))
    exc = L[L > u] - u
    c, _, scale = stats.genpareto.fit(exc, floc=0)
    return {"xi": float(c), "beta": float(scale), "threshold": u, "n_exc": int(len(exc)), "n": int(len(L))}


def evt_var_es(losses, p: float = 0.99, q: float = 0.95) -> dict:
    """GPD 꼬리 근사 VaR_p, ES_p (손실 양수 기준). xi>=1 이면 ES 는 inf."""
    m = pot_gpd_fit(losses, q)
    xi, beta, u = m["xi"], m["beta"], m["threshold"]
    ratio = m["n"] / m["n_exc"] * (1 - p)
    if abs(xi) < 1e-8:
        var = u - beta * math.log(ratio)
        es = var + beta
    else:
        var = u + beta / xi * (ratio ** (-xi) - 1)
        es = (var + beta - xi * u) / (1 - xi) if xi < 1 else float("inf")
    return {"var": float(var), "es": float(es), "xi": xi, "beta": beta, "threshold": u}


# ----------------------------------------------------------------------------------------------
# 5. 메타라벨링
# ----------------------------------------------------------------------------------------------


def purged_kfold_indices(n: int, k: int, label_end, embargo_frac: float = 0.01):
    """Purged K-fold + 엠바고 (López de Prado). label_end[i] = 표본 i 라벨이 확정되는 인덱스(>= i).

    시험 구간 [a, tmax] (tmax = 시험 라벨 끝의 최댓값)와 라벨 구간 [i, label_end[i]] 가 겹치는
    train 표본을 제거(purge)하고, tmax 뒤 ceil(n·embargo_frac) 개 표본도 제거한다.
    반환: [(train_idx, test_idx), ...].
    """
    le = np.asarray(label_end, dtype=int)
    folds = np.array_split(np.arange(n), k)
    emb = int(math.ceil(n * embargo_frac))
    idx = np.arange(n)
    out = []
    for test in folds:
        a, b = int(test[0]), int(test[-1])
        tmax = max(b, int(le[test].max()))
        bad = (idx <= tmax) & (le >= a)
        bad |= (idx > tmax) & (idx <= tmax + emb)
        out.append((idx[~bad], test))
    return out


def _cs_z(df: pd.DataFrame) -> pd.DataFrame:
    sd = df.std(axis=1, ddof=0).replace(0, np.nan)
    return df.sub(df.mean(axis=1), axis=0).div(sd, axis=0)


def cross_sectional_features(prices_df: pd.DataFrame, volume_df: pd.DataFrame, mom_win: int = 60,
                             skip: int = 5, rev_win: int = 5, vol_win: int = 20) -> dict:
    """횡단면 특징(날짜×종목 DataFrame dict): mom(skip 제외 모멘텀), rev(단기 역전), vol, amihud, volz.

    각 특징은 날짜별 횡단면 z-score 로 중립화한다. t 행은 t 까지의 데이터만 쓴다(인과).
    """
    P = prices_df.astype(float)
    V = volume_df.astype(float).reindex_like(P)
    ret = P.pct_change(fill_method=None)
    f = {
        "mom": P.shift(skip) / P.shift(mom_win) - 1,
        "rev": -(P / P.shift(rev_win) - 1),
        "vol": ret.rolling(vol_win).std(),
        "amihud": (ret.abs() / (P * V).replace(0, np.nan)).rolling(vol_win).mean(),
        "volz": (V - V.rolling(vol_win).mean()) / V.rolling(vol_win).std().replace(0, np.nan),
    }
    f["amihud"] = np.log1p(f["amihud"] * 1e6)
    return {k: _cs_z(v) for k, v in f.items()}


def _logistic_fit(X, y, l2: float = 1.0, n_iter: int = 50):
    """L2 로지스틱 회귀(IRLS/뉴턴). 절편은 벌점 제외. 표준화된 X 가정."""
    n, d = X.shape
    Xb = np.hstack([np.ones((n, 1)), X])
    w = np.zeros(d + 1)
    R = np.eye(d + 1) * l2
    R[0, 0] = 0
    for _ in range(n_iter):
        p = 1 / (1 + np.exp(-np.clip(Xb @ w, -30, 30)))
        g = Xb.T @ (p - y) + R @ w
        H = (Xb * (p * (1 - p) + 1e-9)[:, None]).T @ Xb + R + 1e-9 * np.eye(d + 1)
        step = np.linalg.solve(H, g)
        w -= step
        if np.max(np.abs(step)) < 1e-8:
            break
    return w


def _logistic_predict(w, X):
    return 1 / (1 + np.exp(-np.clip(np.hstack([np.ones((len(X), 1)), X]) @ w, -30, 30)))


def meta_label_fit_predict(X, y_primary_side, outcome, label_end=None, k: int = 5,
                           embargo_frac: float = 0.01, l2: float = 1.0) -> dict:
    """1차 모델 방향(side ∈ {-1,0,1})이 맞을지(side·outcome>0)를 2차 로지스틱으로 예측한다.

    Purged K-fold 로 표본별 OOS 확률을 낸다(훈련은 side != 0 인 표본만, 표준화는 train 통계).
    side == 0 인 표본의 proba 는 NaN. 반환: proba, meta_y, folds.
    """
    X = np.asarray(X, float)
    side = np.asarray(y_primary_side, float)
    out = np.asarray(outcome, float)
    n = len(X)
    meta = (side * out > 0).astype(float)
    le = np.arange(n) if label_end is None else np.asarray(label_end, int)
    act = side != 0
    proba = np.full(n, np.nan)
    folds = purged_kfold_indices(n, k, le, embargo_frac)
    for tr, te in folds:
        tr = tr[act[tr]]
        te_a = te[act[te]]
        if len(tr) < 5 or len(te_a) == 0 or meta[tr].min() == meta[tr].max():
            proba[te_a] = meta[tr].mean() if len(tr) else 0.5
            continue
        mu, sd = X[tr].mean(axis=0), X[tr].std(axis=0)
        sd[sd == 0] = 1.0
        w = _logistic_fit((X[tr] - mu) / sd, meta[tr], l2)
        proba[te_a] = _logistic_predict(w, (X[te_a] - mu) / sd)
    return {"proba": proba, "meta_y": meta, "folds": folds}
