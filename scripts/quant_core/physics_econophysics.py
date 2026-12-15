"""물리·경제물리 기반 퀀트 피처 (numpy/scipy 만 사용, 순수 함수).

인과(causal) 함수: 시점 t 의 값이 x[:t+1] 만 사용한다. 즉 f(x[:t])[-1] == f(x)[t-1].
  ou_kalman, ou_sscore, hawkes_intensity, fft_denoise_causal, wavelet_denoise_causal,
  kalman_trend, rolling_kl
비인과(전체 표본 사용, 사후 분석 전용): ou_fit_mle, dfa_hurst, multifractal_width, mfdfa_hq,
  hawkes_fit, rmt_denoise_cov, fft_denoise, hilbert_phase_amp, 엔트로피/MI/TE 일괄 추정.
"""
from __future__ import annotations

import math

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy import optimize, signal


def _arr(x) -> np.ndarray:
    return np.asarray(x, dtype=float).ravel()


# ---------------------------------------------------------------- 1. OU
def ou_fit_mle(x, dt: float = 1.0) -> dict:
    """OU 의 AR(1) 정확 조건부 MLE (= OLS). x_{t+1}=a+b x_t+e, b=exp(-theta dt). 비인과(전체 표본)."""
    x = _arr(x)
    x0, x1 = x[:-1], x[1:]
    vx = np.var(x0)
    b = float(np.cov(x0, x1, bias=True)[0, 1] / vx) if vx > 0 else float("nan")
    a = float(x1.mean() - b * x0.mean())
    res = x1 - a - b * x0
    s2 = float(np.mean(res ** 2))
    if not np.isfinite(b) or b >= 1.0:
        return {"theta": 0.0, "mu": float("nan"), "sigma": math.sqrt(s2 / dt), "half_life": float("inf")}
    if b <= 0.0:
        return {"theta": float("inf"), "mu": a, "sigma": float("nan"), "half_life": 0.0}
    theta = -math.log(b) / dt
    sigma = math.sqrt(s2 * 2 * theta / (1 - b * b))
    return {"theta": theta, "mu": a / (1 - b), "sigma": sigma, "half_life": math.log(2) / theta}


def ou_kalman(x, theta: float = 0.1, q: float = 1e-4, r: float = 1.0, dt: float = 1.0) -> np.ndarray:
    """장기평균 mu 를 랜덤워크 상태로 추적하는 인과 칼만. theta 는 외부 지정(인과성 유지).
    관측 z_t = x_t - b x_{t-1} = (1-b) mu + e, b=exp(-theta dt). 반환: mu_t 추정(길이 n, 첫 값 x[0])."""
    x = _arr(x)
    b = math.exp(-theta * dt)
    h = 1.0 - b
    mu = np.empty(len(x))
    m, p = x[0], r  # 초기 불확실성
    mu[0] = m
    for t in range(1, len(x)):
        p += q
        z = x[t] - b * x[t - 1]
        s = h * h * p + r
        k = p * h / s
        m += k * (z - h * m)
        p *= (1 - k * h)
        mu[t] = m
    return mu


def ou_sscore(x, window: int = 60) -> np.ndarray:
    """롤링 OU 적합 s-score = (x_t - mu)/sigma_eq. 창 안 AR(1) OLS, 인과. 앞 window-1 개는 NaN."""
    x = _arr(x)
    out = np.full(len(x), np.nan)
    if len(x) < window or window < 5:
        return out
    w = sliding_window_view(x, window)
    x0, x1 = w[:, :-1], w[:, 1:]
    m0, m1 = x0.mean(1), x1.mean(1)
    c0, c1 = x0 - m0[:, None], x1 - m1[:, None]
    v = (c0 ** 2).mean(1)
    with np.errstate(divide="ignore", invalid="ignore"):
        b = (c0 * c1).mean(1) / v
        a = m1 - b * m0
        res = x1 - a[:, None] - b[:, None] * x0
        s2 = (res ** 2).mean(1)
        mu = a / (1 - b)
        sd_eq = np.sqrt(s2 / (1 - b * b))
        s = (w[:, -1] - mu) / sd_eq
    s[~((b > 1e-6) & (b < 0.9999))] = np.nan
    out[window - 1:] = s
    return out


# ---------------------------------------------------------------- 2. DFA
def _default_scales(n: int) -> np.ndarray:
    smax = max(n // 4, 16)
    return np.unique(np.round(np.logspace(math.log10(8), math.log10(smax), 12)).astype(int))


def _seg_f2(profile: np.ndarray, s: int) -> np.ndarray:
    """스케일 s 에서 구간별 1차 추세 제거 후 분산 F^2 (앞·뒤 양방향 구간)."""
    n = len(profile)
    m = n // s
    t = np.arange(s, dtype=float)
    X = np.stack([np.ones(s), t], axis=1)
    P = np.eye(s) - X @ np.linalg.pinv(X)
    segs = np.concatenate([profile[: m * s].reshape(m, s), profile[n - m * s:].reshape(m, s)])
    r = segs @ P
    return (r ** 2).mean(1)


def mfdfa_hq(x, qs=(-4, -2, 2, 4), scales=None) -> np.ndarray:
    """MF-DFA(차수1) 일반화 Hurst h(q). x 는 증분(수익률). 비인과."""
    x = _arr(x)
    profile = np.cumsum(x - x.mean())
    scales = _default_scales(len(x)) if scales is None else np.asarray(scales, dtype=int)
    ls = np.log(scales)
    hs = []
    for q in qs:
        logf = []
        for s in scales:
            f2 = _seg_f2(profile, int(s)) + 1e-300
            if q == 0:
                f = math.exp(0.5 * np.mean(np.log(f2)))
            else:
                f = np.mean(f2 ** (q / 2.0)) ** (1.0 / q)
            logf.append(math.log(f))
        hs.append(np.polyfit(ls, logf, 1)[0])
    return np.array(hs)


def dfa_hurst(x, scales=None) -> float:
    """DFA-1 Hurst 지수. x 는 증분(수익률): 백색잡음/랜덤워크 증분 ≈0.5, 지속적 >0.5. 비인과."""
    return float(mfdfa_hq(x, qs=(2,), scales=scales)[0])


def multifractal_width(x, qs=(-4, -2, 0, 2, 4), scales=None) -> float:
    """MF-DFA 일반화 Hurst 범위 max h(q)-min h(q) (다중프랙탈 폭 근사). 비인과."""
    h = mfdfa_hq(x, qs, scales)
    return float(h.max() - h.min())


# ---------------------------------------------------------------- 3. Hawkes
def hawkes_intensity(events, mu: float, alpha: float, beta: float) -> np.ndarray:
    """이산시간 지수커널 Hawkes 강도. lambda_t = mu + alpha*sum_{s<t} exp(-beta (t-s)) n_s.
    S_t = e^-beta (S_{t-1} + n_{t-1}) 재귀. lambda_t 는 n_{:t} 만 사용(엄격 인과)."""
    n = _arr(events)
    d = math.exp(-beta)
    S = signal.lfilter([0.0, d], [1.0, -d], n)
    return mu + alpha * S


def hawkes_branching_ratio(alpha: float, beta: float) -> float:
    """분기비 = alpha * sum_{k>=1} e^{-beta k} = alpha/(e^beta - 1). 1 이상이면 비정상(폭주)."""
    return float(alpha / math.expm1(beta))


def hawkes_fit(events) -> dict:
    """포아송 우도 MLE 로 (mu, alpha, beta) 적합. 반환에 branching 포함. 비인과."""
    n = _arr(events)
    mean = max(n.mean(), 1e-9)

    def nll(p):
        mu, alpha, beta = np.exp(p)
        lam = np.maximum(hawkes_intensity(n, mu, alpha, beta), 1e-12)
        return float(np.sum(lam - n * np.log(lam)))

    best = None
    for b0 in (0.3, 1.0, 2.0):
        p0 = np.log([mean * 0.5, mean * 0.3, b0])
        r = optimize.minimize(nll, p0, method="L-BFGS-B",
                              bounds=[(-12, 5), (-12, 5), (-3, 3)])
        if best is None or r.fun < best.fun:
            best = r
    mu, alpha, beta = (float(v) for v in np.exp(best.x))
    return {"mu": mu, "alpha": alpha, "beta": beta, "branching": hawkes_branching_ratio(alpha, beta)}


# ---------------------------------------------------------------- 4. RMT
def mp_bounds(n: int, t: int, sigma2: float = 1.0) -> tuple[float, float]:
    """Marchenko-Pastur 고유값 하·상한. q=n/t."""
    q = n / t
    return sigma2 * (1 - math.sqrt(q)) ** 2, sigma2 * (1 + math.sqrt(q)) ** 2


def rmt_denoise_cov(returns, return_cov: bool = False) -> np.ndarray:
    """상관행렬 고유값 중 MP 상한 이하(잡음)를 평균으로 대체. 대각 1 재정규화, 양정치.
    returns: (T, N). return_cov=True 면 원래 표준편차로 공분산 복원. 비인과(표본 전체)."""
    R = np.asarray(returns, dtype=float)
    t, n = R.shape
    sd = R.std(0, ddof=1)
    sd = np.where(sd > 0, sd, 1.0)
    C = np.corrcoef(R, rowvar=False)
    C = np.atleast_2d(C)
    w, v = np.linalg.eigh(C)
    _, hi = mp_bounds(n, t)
    noise = w <= hi
    if noise.any():
        w = w.copy()
        w[noise] = w[noise].mean()
    w = np.maximum(w, 1e-12)
    Cd = (v * w) @ v.T
    d = np.sqrt(np.diag(Cd))
    Cd = Cd / np.outer(d, d)
    Cd = (Cd + Cd.T) / 2
    return Cd * np.outer(sd, sd) if return_cov else Cd


def _eigs(cov) -> np.ndarray:
    w = np.linalg.eigvalsh(np.asarray(cov, dtype=float))
    return np.sort(np.maximum(w, 0.0))[::-1]


def absorption_ratio(cov, k: int = 1) -> float:
    """상위 k 고유값이 설명하는 분산 비율(시스템 위험 지표)."""
    w = _eigs(cov)
    return float(w[:k].sum() / w.sum())


def effective_rank(cov) -> float:
    """exp(고유값 정규화 엔트로피) (Roy-Vetterli). 1..N."""
    w = _eigs(cov)
    p = w / w.sum()
    p = p[p > 0]
    return float(np.exp(-(p * np.log(p)).sum()))


# ---------------------------------------------------------------- 5. 엔트로피
def _digitize(x: np.ndarray, bins: int) -> np.ndarray:
    lo, hi = x.min(), x.max()
    if hi <= lo:
        return np.zeros(len(x), dtype=int)
    return np.minimum(((x - lo) / (hi - lo) * bins).astype(int), bins - 1)


def _qbins(x: np.ndarray, bins: int) -> np.ndarray:
    """분위수(순위) 기반 이산화."""
    ranks = np.argsort(np.argsort(x, kind="stable"), kind="stable")
    return np.minimum(ranks * bins // len(x), bins - 1)


def _probs(x, bins: int) -> np.ndarray:
    c = np.bincount(_digitize(_arr(x), bins), minlength=bins).astype(float)
    p = c / c.sum()
    return p[p > 0]


def shannon_entropy(x, bins: int = 10) -> float:
    """히스토그램 Shannon 엔트로피(비트)."""
    p = _probs(x, bins)
    return float(-(p * np.log2(p)).sum())


def renyi_entropy(x, alpha: float = 2.0, bins: int = 10) -> float:
    """Renyi 엔트로피(비트). alpha→1 이면 Shannon."""
    if abs(alpha - 1.0) < 1e-9:
        return shannon_entropy(x, bins)
    p = _probs(x, bins)
    return float(np.log2((p ** alpha).sum()) / (1 - alpha))


def permutation_entropy(x, order: int = 3, delay: int = 1) -> float:
    """Bandt-Pompe 순열 엔트로피, log(order!) 로 정규화 [0,1]."""
    x = _arr(x)
    m = len(x) - (order - 1) * delay
    if m <= 0:
        return float("nan")
    idx = np.arange(m)[:, None] + delay * np.arange(order)[None, :]
    ranks = np.argsort(x[idx], axis=1, kind="stable")
    code = np.zeros(m, dtype=np.int64)
    for j in range(order):
        code = code * order + ranks[:, j]
    _, c = np.unique(code, return_counts=True)
    p = c / c.sum()
    return float(-(p * np.log(p)).sum() / math.log(math.factorial(order)))


def mutual_information(x, y, bins: int = 8) -> float:
    """히스토그램 상호정보량(비트)."""
    x, y = _arr(x), _arr(y)
    joint = np.bincount(_digitize(x, bins) * bins + _digitize(y, bins),
                        minlength=bins * bins).reshape(bins, bins).astype(float)
    pxy = joint / joint.sum()
    px, py = pxy.sum(1, keepdims=True), pxy.sum(0, keepdims=True)
    nz = pxy > 0
    return float((pxy[nz] * np.log2(pxy[nz] / (px @ py)[nz])).sum())


def transfer_entropy(src, dst, bins: int = 3, lag: int = 1) -> float:
    """TE(src→dst) (비트). 분위수 이산화, dst_t | dst_{t-1}, src_{t-lag}. 비인과(일괄 추정)."""
    s, d = _qbins(_arr(src), bins), _qbins(_arr(dst), bins)
    k = max(lag, 1)
    dn, dp, sp = d[k:], d[k - 1:-1] if k >= 1 else d[:-1], s[:len(s) - lag] if lag > 0 else s
    dp = d[k - 1: len(d) - 1]
    sp = s[k - lag: len(s) - lag]
    m = min(len(dn), len(dp), len(sp))
    dn, dp, sp = dn[:m], dp[:m], sp[:m]
    c = np.bincount((dn * bins + dp) * bins + sp, minlength=bins ** 3).reshape(bins, bins, bins).astype(float)
    p = c / c.sum()  # [dn, dp, sp]
    p_dp_sp = p.sum(0, keepdims=True)
    p_dn_dp = p.sum(2, keepdims=True)
    p_dp = p.sum((0, 2), keepdims=True)
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = (p / p_dp_sp) / (p_dn_dp / p_dp)
        te = np.where(p > 0, p * np.log2(ratio), 0.0)
    return float(np.nansum(te))


def rolling_kl(x, window: int = 50, bins: int = 8) -> np.ndarray:
    """KL(현재 창 || 직전 창) (nats). 빈 경계는 두 창 합집합의 min/max(과거 데이터만) → 인과.
    앞 2*window-1 개는 NaN."""
    x = _arr(x)
    out = np.full(len(x), np.nan)
    if len(x) < 2 * window:
        return out
    W = sliding_window_view(x, 2 * window)
    lo, hi = W.min(1, keepdims=True), W.max(1, keepdims=True)
    span = np.where(hi > lo, hi - lo, 1.0)
    idx = np.minimum(((W - lo) / span * bins).astype(int), bins - 1)
    m = len(W)
    row = np.arange(m)[:, None] * bins
    prev = np.bincount((idx[:, :window] + row).ravel(), minlength=m * bins).reshape(m, bins) + 0.5
    cur = np.bincount((idx[:, window:] + row).ravel(), minlength=m * bins).reshape(m, bins) + 0.5
    p, q = cur / cur.sum(1, keepdims=True), prev / prev.sum(1, keepdims=True)
    out[2 * window - 1:] = (p * np.log(p / q)).sum(1)
    return out


# ---------------------------------------------------------------- 6. 스펙트럼/필터
def _keep_mask(mag: np.ndarray, keep_frac: float) -> np.ndarray:
    k = max(1, int(round(keep_frac * mag.shape[-1])))
    thr = np.sort(mag, axis=-1)[..., -k][..., None]
    mask = mag >= thr
    mask[..., 0] = True  # DC 보존
    return mask


def fft_denoise(x, keep_frac: float = 0.1) -> np.ndarray:
    """전체 구간 FFT 에서 진폭 상위 keep_frac 성분만 유지. 비인과(미래 정보 사용): 사후 분석 전용."""
    x = _arr(x)
    F = np.fft.rfft(x)
    F = F * _keep_mask(np.abs(F), keep_frac)
    return np.fft.irfft(F, n=len(x))


def fft_denoise_causal(x, window: int = 64, keep_frac: float = 0.1) -> np.ndarray:
    """롤링 창마다 FFT 디노이즈 후 창의 마지막 값만 사용(인과). 앞 window-1 개는 NaN."""
    x = _arr(x)
    out = np.full(len(x), np.nan)
    if len(x) < window:
        return out
    W = sliding_window_view(x, window)
    F = np.fft.rfft(W, axis=1)
    F = F * _keep_mask(np.abs(F), keep_frac)
    out[window - 1:] = np.fft.irfft(F, n=window, axis=1)[:, -1]
    return out


def hilbert_phase_amp(x) -> tuple[np.ndarray, np.ndarray]:
    """힐베르트 해석신호의 (순간위상, 순간진폭). 전체 FFT 기반이라 비인과: 사후 분석 전용."""
    z = signal.hilbert(_arr(x))
    return np.unwrap(np.angle(z)), np.abs(z)


def wavelet_denoise_causal(x, window: int = 32, level: int = 3, k: float = 1.0) -> np.ndarray:
    """롤링 창 Haar DWT + 소프트 임계(universal, sigma=MAD(d1)/0.6745, thr=k*sigma*sqrt(2 ln w)),
    창의 마지막 값만 사용(인과). window 는 2**level 의 배수. 앞 window-1 개는 NaN."""
    x = _arr(x)
    if window % (2 ** level):
        raise ValueError("window 는 2**level 의 배수여야 한다")
    out = np.full(len(x), np.nan)
    if len(x) < window:
        return out
    a = sliding_window_view(x, window).copy()
    details = []
    for _ in range(level):
        e, o = a[:, 0::2], a[:, 1::2]
        details.append((e - o) / math.sqrt(2))
        a = (e + o) / math.sqrt(2)
    sigma = np.median(np.abs(details[0]), axis=1) / 0.6745
    thr = (k * sigma * math.sqrt(2 * math.log(window)))[:, None]
    for i in range(level - 1, -1, -1):
        d = details[i]
        d = np.sign(d) * np.maximum(np.abs(d) - thr, 0.0)
        rec = np.empty((a.shape[0], a.shape[1] * 2))
        rec[:, 0::2] = (a + d) / math.sqrt(2)
        rec[:, 1::2] = (a - d) / math.sqrt(2)
        a = rec
    out[window - 1:] = a[:, -1]
    return out


def kalman_trend(x, q: float = 1e-4, r: float = 1.0) -> np.ndarray:
    """국소선형추세 칼만. 상태 [level, velocity], F=[[1,1],[0,1]], Q=q*[[1/3,1/2],[1/2,1]], 관측잡음 r.
    인과. 반환 (n,2) = 필터 추정 [level_t, velocity_t]."""
    x = _arr(x)
    n = len(x)
    out = np.empty((n, 2))
    l, v = x[0], 0.0
    P = np.array([[r, 0.0], [0.0, 1.0]])
    F = np.array([[1.0, 1.0], [0.0, 1.0]])
    Q = q * np.array([[1 / 3, 0.5], [0.5, 1.0]])
    out[0] = (l, v)
    for t in range(1, n):
        l, v = l + v, v
        P = F @ P @ F.T + Q
        s = P[0, 0] + r
        K = P[:, 0] / s
        innov = x[t] - l
        l += K[0] * innov
        v += K[1] * innov
        P = P - np.outer(K, P[0])
        out[t] = (l, v)
    return out
