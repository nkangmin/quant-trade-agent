"""인과추론·강건 추정 도구 (numpy/scipy 만 사용, 순수 함수, 난수는 seed 고정). 주문 경로에 연결하지 않는다.

- convergent_cross_mapping: Sugihara CCM. 라이브러리에 미래 시점도 쓰는 *사후 진단* 이며 매매 피처가 아니다.
- dml_partial_linear: 시간순(과거 학습) 교차적합 + gap 의 이중 머신러닝 부분선형 효과.
- sv_particle_filter: Student-t 잡음 확률변동성 부트스트랩 필터 (t 시점 출력은 t 까지만 사용).
- james_stein: 양의 부분(positive-part) 수축.
- hill_estimator / pickands_estimator: 오른쪽 꼬리지수 (손실 꼬리는 -returns 를 넣는다).
"""
from __future__ import annotations

import math

import numpy as np
from scipy.spatial.distance import cdist
from scipy.special import logsumexp


def _vec(x) -> np.ndarray:
    a = np.asarray(x, dtype=float)
    if a.ndim != 1 or a.size == 0 or not np.isfinite(a).all():
        raise ValueError("유한한 값의 비어 있지 않은 1차원 배열이 필요합니다")
    return a


# ---------- Convergent cross mapping ----------
def _shift_p(obs: float, null) -> float:
    """단측 순환이동 대조 p값. 관측값 자신을 포함해 0 이 나오지 않는다."""
    null = np.asarray(null)
    return float((1 + np.sum(null >= obs)) / (1 + null.size))


def _shifts(n: int, gap: int) -> np.ndarray:
    """너무 가까운 이동(원 정렬과 거의 같음)을 뺀 순환이동 폭."""
    g = min(gap, n // 4)
    return np.arange(max(g, 1), n - g + 1)


def _cross_map_skill(source, target, E, tau, lib_sizes, n_samples, rng, period=None):
    """source 의 지연 매니폴드로 target 을 복원한 상관(라이브러리 크기별 평균)과 p값.

    p값은 전체 라이브러리 상관을 target 순환이동(자기상관 보존, 관계 파괴) 분포와 비교한다.
    """
    start = (E - 1) * tau
    M = np.column_stack([source[start - i * tau: len(source) - i * tau] for i in range(E)])
    y = target[start:]
    D = cdist(M, M)
    # 자기 자신과 지연좌표가 겹치는 시간 이웃은 제외 (Theiler window)
    idx = np.arange(len(y))
    D[np.abs(idx[:, None] - idx[None, :]) <= max(start, 1)] = np.inf
    out = []
    for L in lib_sizes:
        rhos = []
        for _ in range(n_samples if L < len(y) else 1):
            lib = rng.choice(len(y), size=L, replace=False)
            sub = D[:, lib]
            nn = np.argpartition(sub, E, axis=1)[:, :E + 1]
            d = np.take_along_axis(sub, nn, axis=1)
            d_min = np.maximum(d.min(axis=1, keepdims=True), 1e-12)
            w = np.exp(-d / d_min)  # 제외된 이웃(inf)은 가중치 0
            total = w.sum(axis=1)
            ok = total > 0
            pred = (w * y[lib][nn]).sum(axis=1)[ok] / total[ok]
            flat = np.ptp(pred) == 0 or np.ptp(y[ok]) == 0
            rhos.append(0.0 if flat else float(np.corrcoef(pred, y[ok])[0, 1]))
        out.append(float(np.mean(rhos)))
    nn = np.argpartition(D, E, axis=1)[:, :E + 1]
    d = np.take_along_axis(D, nn, axis=1)
    w = np.exp(-d / np.maximum(d.min(axis=1, keepdims=True), 1e-12))
    w /= np.maximum(w.sum(axis=1, keepdims=True), 1e-300)

    def skill(t):
        pred = (w * t[nn]).sum(axis=1)
        return 0.0 if np.ptp(pred) == 0 or np.ptp(t) == 0 else float(np.corrcoef(pred, t)[0, 1])

    clim = np.zeros_like(y)
    if period:  # 계절 대조: 위상별 평균은 두고 잔차만 이동한다
        for i in range(period):
            clim[i::period] = y[i::period].mean()
    p = _shift_p(skill(y), [skill(clim + np.roll(y - clim, k)) for k in _shifts(y.size, 20)])
    return np.array(out), p


def convergent_cross_mapping(x, y, E: int = 3, tau: int = 1, lib_sizes=None,
                             n_samples: int = 10, seed: int = 0, period: int | None = None) -> dict:
    """CCM. 'x_to_y' 는 x 가 y 를 구동한다는 증거 = y 의 매니폴드로 x 를 복원한 능력.

    라이브러리가 커질수록 상승(수렴)해야 인과 증거다. 강한 동기화에서는 방향 판별이 안 된다.
    상관·수렴 곡선만으로 판정하지 말 것: 지속성이 큰 독립 계열도 올라간다. 'p_*' 로 판정한다.
    p 는 전체 라이브러리 상관만 본다(수렴은 검정하지 않음). 공통 구동 요인은 걸러내지 못한다.
    공통 계절성은 주기(period, 관측치 수)를 알 때만 계절 대조로 거른다. 주지 않으면 거짓 양성이 매우 잦다.
    """
    x, y = _vec(x), _vec(y)
    if x.size != y.size or E < 1 or tau < 1:
        raise ValueError("x, y 길이가 같고 E, tau >= 1 이어야 합니다")
    if period is not None and not (isinstance(period, (int, np.integer)) and 2 <= period <= x.size // 3):
        raise ValueError("period 는 2 이상 정수, 표본의 1/3 이하여야 합니다")
    start = (E - 1) * tau
    n = x.size - start
    if n < 2 * start + E + 3:
        raise ValueError("표본이 너무 짧습니다")
    if lib_sizes is None:
        lo = min(max(10, E + 2 * start + 2), n)
        lib_sizes = np.unique(np.linspace(lo, n, 5).astype(int))
    lib_sizes = np.asarray(lib_sizes, dtype=int)
    if lib_sizes.min() < E + 1 or lib_sizes.max() > n:
        raise ValueError(f"lib_sizes 는 {E + 1}..{n} 범위여야 합니다")
    rng = np.random.default_rng(seed)
    x_to_y, p_xy = _cross_map_skill(y, x, E, tau, lib_sizes, n_samples, rng, period)
    y_to_x, p_yx = _cross_map_skill(x, y, E, tau, lib_sizes, n_samples, rng, period)
    return {"lib_sizes": lib_sizes, "x_to_y": x_to_y, "y_to_x": y_to_x,
            "p_x_to_y": p_xy, "p_y_to_x": p_yx}


# ---------- Double machine learning ----------
# 귀무 모의(M=1000, phi=0.95)에서 p<=.05 기각률: n=600 8.1%, n=2000 5.4%
DML_MIN_N = 2000


def _ridge_predict(X_tr, t_tr, X_te, lam):
    mu, sd = X_tr.mean(axis=0), X_tr.std(axis=0)
    sd = np.where(sd > 0, sd, 1.0)
    Z, Zt = (X_tr - mu) / sd, (X_te - mu) / sd
    beta = np.linalg.solve(Z.T @ Z + lam * np.eye(Z.shape[1]), Z.T @ (t_tr - t_tr.mean()))
    return t_tr.mean() + Zt @ beta


def _past_center(x, horizon):
    """x[i] 에서 x[:i-horizon+1] (그 시점에 결과가 확정된 과거) 평균을 뺀다. 과거가 없으면 그대로 둔다."""
    n = np.maximum(np.arange(x.size) - horizon + 1, 0)
    return x - np.r_[0.0, np.cumsum(x)][n] / np.maximum(n, 1)


def dml_partial_linear(y, d, X, n_folds: int = 5, gap: int = 5, lam: float = 1.0,
                       hac_lags: int | None = None, lags: int = 1,
                       label_horizon: int = 1) -> dict:
    """y = theta*d + g(X) + e 의 theta. 행은 시간순이어야 한다.

    표본을 n_folds+1 블록으로 나눠 각 블록을 그보다 gap 이상 앞선 과거로만 학습해 잔차화한다
    (첫 블록은 학습 전용). 표준오차는 Neyman 직교 점수의 Newey-West(기본 lags=gap).
    y 의 라벨 기간이 겹치면 gap 을 그 길이 이상으로 잡고 label_horizon 에 그 길이를 준다.

    y, d 의 시차 lags 개를 통제에 넣는다(지속 계열의 허위 회귀 방지). 'u', 'v' 는 결과·처치의 표본외 잔차이며
    폴드 안에서 앞선 잔차 평균으로 중심화해 미래 행을 쓰지 않는다.
    'p' 는 처치 잔차 순환이동 대조의 양측 p값이며 유의성 판정은 se/ci95 가 아니라 p 로 한다.
    한계: 지속 계열에서 ci95 는 좁게 나온다. 이동 폭 제외(20) 때문에 n 이 작으면 p 하한이 커진다(보수적).
    """
    y, d = _vec(y), _vec(d)
    n_input = y.size  # 아래에서 시차만큼 잘리기 전 길이
    X = np.asarray(X, dtype=float)
    if X.ndim == 1:
        X = X[:, None]
    if X.shape[0] != y.size or d.size != y.size or not np.isfinite(X).all():
        raise ValueError("y, d, X 의 행 수가 같고 X 는 유한해야 합니다")
    if n_folds < 1 or gap < 0 or lam <= 0:
        raise ValueError("n_folds >= 1, gap >= 0, lam > 0 이어야 합니다")
    if lags < 0 or label_horizon < 1:
        raise ValueError("lags >= 0, label_horizon >= 1 이어야 합니다")
    if label_horizon > 1 and lags > 0:  # y[t-1] 라벨이 t 이후를 포함한다
        raise ValueError("겹치는 라벨(label_horizon>1)은 lags=0 이어야 합니다")
    if label_horizon > 1 and (gap < label_horizon or (hac_lags is not None and hac_lags < label_horizon - 1)):
        raise ValueError("label_horizon 이 겹치면 gap >= label_horizon, hac_lags >= label_horizon-1 이어야 합니다")
    for k in range(1, lags + 1):  # 앞부분은 첫 값으로 채운다(미래 값 미사용)
        X = np.column_stack([X, np.r_[np.full(k, y[0]), y[:-k]], np.r_[np.full(k, d[0]), d[:-k]]])
    if np.ptp(d) == 0:
        raise ValueError("처치 d 가 상수입니다")
    y, d, X = y[lags:], d[lags:], X[lags:]  # 채운 행은 특징값이 정답과 같아지므로 버린다
    edges = np.linspace(0, y.size, n_folds + 2).astype(int)
    if edges[1] - gap < 10:
        raise ValueError("첫 학습 구간이 너무 짧습니다")
    u, v = [], []
    for a, b in zip(edges[1:-1], edges[2:]):
        tr, te = slice(0, a - gap), slice(a, b)
        eu = y[te] - _ridge_predict(X[tr], y[tr], X[te], lam)
        ev = d[te] - _ridge_predict(X[tr], d[tr], X[te], lam)
        # 폴드 전체 평균은 미래를 쓰고, 절편이 있는 학습 잔차 평균은 항상 0 이라 폴드 안 과거 평균을 뺀다.
        u.append(_past_center(eu, label_horizon))
        v.append(_past_center(ev, 1))
    u, v = np.concatenate(u), np.concatenate(v)
    J = float(v @ v) / v.size
    if J <= 1e-12 * max(float(np.var(d)), 1e-300):
        raise ValueError("처치의 잔차 변동이 없어 효과를 식별할 수 없습니다")
    theta = float(v @ u) / float(v @ v)
    psi = v * (u - theta * v)
    psi = psi - psi.mean()
    L = min(gap if hac_lags is None else hac_lags, psi.size - 1)
    S = float(psi @ psi) / psi.size
    for k in range(1, L + 1):
        S += 2 * (1 - k / (L + 1)) * float(psi[k:] @ psi[:-k]) / psi.size
    se = math.sqrt(max(S, 0.0) / psi.size) / J
    p = _shift_p(abs(float(v @ u)), [abs(float(np.roll(v, k) @ u)) for k in _shifts(v.size, 20)])
    return {"theta": theta, "se": se, "ci95": (theta - 1.96 * se, theta + 1.96 * se),
            "p": p, "n": int(v.size), "u": u, "v": v,
            "small_sample": bool(n_input < DML_MIN_N)}


# ---------- Stochastic volatility particle filter ----------
def sv_particle_filter(returns, mu: float, phi: float = 0.95, sigma_eta: float = 0.2,
                       nu: float = 8.0, n_particles: int = 2000, seed: int = 0) -> dict:
    """h_t = mu + phi (h_{t-1} - mu) + sigma_eta * N(0,1), r_t = exp(h_t/2) * 단위분산 t(nu).

    파라미터는 호출자가 과거 자료로 정한다(여기서 전 표본 추정을 하지 않는다).
    vol_pred[t] 는 t-1 까지, vol[t] 는 t 까지의 정보. NaN 수익률은 갱신을 건너뛴다.
    """
    r = np.asarray(returns, dtype=float)
    if r.ndim != 1 or np.isinf(r).any():
        raise ValueError("returns 는 1차원이고 inf 가 없어야 합니다")
    if not (math.isfinite(mu) and abs(phi) < 1 and sigma_eta > 0 and nu > 2 and n_particles >= 2):
        raise ValueError("|phi|<1, sigma_eta>0, nu>2, n_particles>=2 가 필요합니다")
    rng = np.random.default_rng(seed)
    N = n_particles
    scale2 = (nu - 2) / nu
    h = mu + sigma_eta / math.sqrt(1 - phi ** 2) * rng.standard_normal(N)
    vol, vol_pred, ess = np.empty(r.size), np.empty(r.size), np.empty(r.size)
    loglik = 0.0
    const = math.lgamma((nu + 1) / 2) - math.lgamma(nu / 2) - 0.5 * math.log(nu * math.pi * scale2)
    for t, rt in enumerate(r):
        h = mu + phi * (h - mu) + sigma_eta * rng.standard_normal(N)
        sig = np.exp(h / 2)
        vol_pred[t] = sig.mean()
        if math.isnan(rt):
            vol[t], ess[t] = vol_pred[t], N
            continue
        logw = const - h / 2 - (nu + 1) / 2 * np.log1p((rt / sig) ** 2 / (nu * scale2))
        total = logsumexp(logw)
        if not np.isfinite(total):
            raise ValueError(f"모든 입자의 우도가 0 입니다 (t={t}). mu·sigma_eta 를 확인하세요")
        loglik += float(total) - math.log(N)
        w = np.exp(logw - total)
        vol[t], ess[t] = float(w @ sig), 1.0 / float(w @ w)
        u = (rng.random() + np.arange(N)) / N  # systematic resampling
        h = h[np.minimum(np.searchsorted(np.cumsum(w), u), N - 1)]
    return {"vol": vol, "vol_pred": vol_pred, "ess": ess, "loglik": loglik}


# ---------- James-Stein ----------
def james_stein(means, var, target: float | None = None) -> np.ndarray:
    """양의 부분 James-Stein. var 는 각 평균 추정치의 공통(알려진/추정) 분산 = sigma^2/n.

    target 이 없으면 총평균으로 수축(p>=4, 계수 p-3), 있으면 그 값으로 수축(p>=3, 계수 p-2).
    """
    x = _vec(means)
    dof = x.size - (3 if target is None else 2)
    if dof < 1 or not (math.isfinite(var) and var >= 0):
        raise ValueError("평균 개수가 부족하거나 var 가 잘못되었습니다")
    center = x.mean() if target is None else float(target)
    dev = x - center
    ss = float(dev @ dev)
    factor = max(0.0, 1.0 - dof * var / ss) if ss > 0 else 0.0
    return center + factor * dev


# ---------- Tail index ----------
def hill_estimator(x, k: int) -> float:
    """상위 k 개 순서통계량의 Hill 꼬리지수 alpha (P(X>t) ~ t^-alpha)."""
    s = np.sort(_vec(x))[::-1]
    if not 1 <= k < s.size or s[k] <= 0:
        raise ValueError("1 <= k < n 이고 상위 k+1 개가 양수여야 합니다")
    gamma = float(np.mean(np.log(s[:k] / s[k])))
    if gamma <= 0:
        raise ValueError("꼬리가 동률이라 추정할 수 없습니다")
    return 1.0 / gamma


def pickands_estimator(x, k: int) -> float:
    """Pickands 극값지수 gamma (=1/alpha, gamma<=0 이면 얇은/유계 꼬리). 4k <= n."""
    s = np.sort(_vec(x))[::-1]
    if k < 1 or 4 * k > s.size:
        raise ValueError("1 <= k 이고 4k <= n 이어야 합니다")
    a, b = s[k - 1] - s[2 * k - 1], s[2 * k - 1] - s[4 * k - 1]
    if a <= 0 or b <= 0:
        raise ValueError("순서통계량이 동률이라 추정할 수 없습니다")
    return math.log(a / b) / math.log(2)
