"""실증 자산가격 (연구용 순수 함수). 주문·한도 판정은 하지 않는다.

입력 수익률은 '초과수익률'이다. 모든 추정은 넘겨받은 구간 전체를 쓰므로,
예측에 쓰려면 호출자가 과거 구간만 잘라서 넘겨야 한다.
"""
from __future__ import annotations

import numpy as np


def _panel(x):
    x = np.asarray(x, float)
    x = x[:, None] if x.ndim == 1 else x
    if x.ndim != 2 or len(x) < x.shape[1] + 2 or not np.isfinite(x).all():
        raise ValueError(f"(T, N) 유한 행렬이며 T >= N+2 여야 한다 (shape={x.shape})")
    return x


def sdf_weights(factors, ridge=0.0):
    """M_t = 1 - b'(f_t - mu), b = (Σ + ridge·I)^-1 mu."""
    if not ridge >= 0:
        raise ValueError("ridge 는 0 이상이어야 한다")
    f = _panel(factors)
    mu = f.mean(0)
    S = np.atleast_2d(np.cov(f, rowvar=False, ddof=0))
    b = np.linalg.solve(S + ridge * np.eye(len(mu)), mu)
    return b, 1.0 - (f - mu) @ b


def hj_distance(sdf, test_assets):
    """Hansen-Jagannathan 거리 sqrt(g' E[RR']^-1 g), g = E[M R]."""
    R = _panel(test_assets)
    m = np.asarray(sdf, float)
    if m.shape != (len(R),) or not np.isfinite(m).all():
        raise ValueError("SDF 길이가 수익률과 다르거나 유한하지 않다")
    g = R.T @ m / len(R)
    return float(np.sqrt(max(g @ np.linalg.solve(R.T @ R / len(R), g), 0.0)))


def sdf_alpha(candidate, base):
    """기존 자산(base)의 SDF 가 설명하지 못하는 후보의 초과수익 E[M r].

    ridge=0 에서는 spanning 회귀의 절편과 같다. t 값은 iid 잔차 가정(HAC 아님).
    """
    F, r = _panel(base), np.asarray(candidate, float)
    if r.shape != (len(F),) or not np.isfinite(r).all():
        raise ValueError("후보 수익률 길이가 다르거나 유한하지 않다")
    _, m = sdf_weights(F)
    alpha = float(m @ r / len(r))
    X = np.column_stack([np.ones(len(F)), F])
    e = r - X @ np.linalg.lstsq(X, r, rcond=None)[0]
    var = e @ e / (len(r) - X.shape[1]) * np.linalg.inv(X.T @ X)[0, 0]
    return {"alpha": alpha, "t_iid": float(alpha / np.sqrt(var)) if var > 1e-24 else float("nan")}


def ipca(returns, chars, k, iters=500, tol=1e-9):
    """제약 IPCA(절편 없음): r[t,i] = z[t,i]' Γ f[t] + e. 교대최소제곱.

    chars (T, N, L) 의 chars[t] 는 returns[t] 가 실현되기 '전'에 알 수 있던 값이어야 한다.
    반환 gamma (L,k; 직교정규), factors (T,k), r2, converged.
    """
    R, Z = np.asarray(returns, float), np.asarray(chars, float)
    if R.ndim != 2 or Z.ndim != 3 or Z.shape[:2] != R.shape:
        raise ValueError("returns (T,N), chars (T,N,L) 형태여야 한다")
    T, N, L = Z.shape
    if not (1 <= k <= L <= N) or not (np.isfinite(R).all() and np.isfinite(Z).all()):
        raise ValueError("1 <= k <= L <= N, 결측 없는 입력이 필요하다")
    if not R.any():
        raise ValueError("수익률이 전부 0 이다")
    ZZ = np.einsum("tia,tib->tab", Z, Z)
    Zr = np.einsum("tia,ti->ta", Z, R)
    gamma = np.linalg.svd(Zr.T, full_matrices=False)[0][:, :k]
    if gamma.shape[1] < k:
        raise ValueError("k 가 기간 수보다 크다")

    def factors_for(g):
        return np.array([np.linalg.lstsq(g.T @ a @ g, g.T @ b, rcond=None)[0] for a, b in zip(ZZ, Zr)])

    converged = False
    for _ in range(iters):
        f = factors_for(gamma)
        A = np.einsum("tab,tc,td->acbd", ZZ, f, f).reshape(L * k, L * k)
        rhs = np.einsum("ta,tc->ac", Zr, f).reshape(L * k)
        new = np.linalg.qr(np.linalg.lstsq(A, rhs, rcond=None)[0].reshape(L, k))[0]
        gap = np.linalg.norm(new @ new.T - gamma @ gamma.T)  # 부호·회전 불변
        gamma = new
        if gap < tol:
            converged = True
            break
    f = factors_for(gamma)
    fit = np.einsum("tia,ak,tk->ti", Z, gamma, f)
    return {"gamma": gamma, "factors": f, "r2": float(1 - ((R - fit) ** 2).sum() / (R ** 2).sum()),
            "converged": converged}


def futures_carry(near, far, days_between):
    """연율 캐리 (근월/원월 - 1)·365/일수. 백워데이션이 양(+)."""
    if not (np.isfinite([near, far, days_between]).all() and min(near, far, days_between) > 0):
        raise ValueError("가격과 만기 간격은 양수여야 한다")
    return (near / far - 1.0) * 365.0 / days_between


def nss_loadings(tau, lam1, lam2):
    """Svensson 곡선의 (수준, 기울기, 곡률1, 곡률2) 적재값."""
    tau = np.asarray(tau, float)

    def parts(lam):
        x = tau / lam
        slope = -np.expm1(-x) / x
        return slope, slope - np.exp(-x)

    s1, c1 = parts(lam1)
    return np.column_stack([np.ones_like(tau), s1, c1, parts(lam2)[1]])


def fit_nss(tau, yields, grid=None):
    """한 시점의 수익률 곡선을 λ 격자 + OLS 로 맞춘다. tau 는 연 단위(>0).

    ponytail: 격자 탐색. λ 를 더 정밀하게 원하면 최적점에서 least_squares 로 다듬는다.
    """
    tau, y = np.asarray(tau, float), np.asarray(yields, float)
    ok = np.isfinite(y)  # FRED 는 일부 만기가 빈 날이 있다
    tau, y = tau[ok], y[ok]
    if len(y) < 5 or not (np.isfinite(tau) & (tau > 0)).all():
        raise ValueError("유효한 만기가 5개 이상이어야 한다")
    grid = np.geomspace(0.25, 10.0, 30) if grid is None else np.unique(np.asarray(grid, float))  # 정렬해 λ1<λ2 를 지킨다
    best = None
    for i, l1 in enumerate(grid):
        for l2 in grid[i + 1:]:
            X = nss_loadings(tau, l1, l2)
            if np.linalg.cond(X) > 1e6:  # 퇴화한 λ 쌍은 계수가 폭주한다
                continue
            beta = np.linalg.lstsq(X, y, rcond=None)[0]
            sse = float(((y - X @ beta) ** 2).sum())
            if best is None or sse < best[0]:
                best = (sse, beta, l1, l2)
    if best is None:
        raise ValueError("안정적인 λ 조합이 없다")
    sse, beta, l1, l2 = best
    return {"level": float(beta[0]), "slope": float(beta[1]), "curvature": float(beta[2]),
            "curvature2": float(beta[3]), "lambda1": float(l1), "lambda2": float(l2),
            "rmse": float(np.sqrt(sse / len(y)))}
