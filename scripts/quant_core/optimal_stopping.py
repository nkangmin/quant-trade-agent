"""OU 과정의 최적 이중 정지 (Leung & Li 2015). numpy/scipy 순수 함수, 주문·매매 코드와 미연결.

dX = kappa (mean - X) dt + sigma dW, 할인율 r>0, 거래당 비용 c>=0 (진입·청산 각각 c).
청산  V(x) = sup E[e^{-r tau} (X_tau - c)]
진입  J(x) = sup E[e^{-r nu} (V(X_nu) - X_nu - c)]
손절 L 이 있으면 청산은 L 도달 시 강제 매도, 진입 구간은 [a, d] (L < a < d < b).
X 는 가격(또는 스프레드) 수준이며 kappa, sigma, r 의 시간 단위는 같아야 한다.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy import optimize
from scipy.special import logsumexp, roots_legendre

from .physics_econophysics import ou_fit_mle

_NODES, _WEIGHTS = roots_legendre(128)
_GRID = 400


def _check(kappa, mean, sigma, r, c=0.0, stop_loss=None) -> None:
    vals = [kappa, mean, sigma, r, c] + ([] if stop_loss is None else [stop_loss])
    if not all(np.isfinite(v) for v in vals):
        raise ValueError("parameters must be finite")
    if kappa <= 0 or sigma <= 0 or r <= 0 or c < 0:
        raise ValueError("need kappa>0, sigma>0, r>0, c>=0")


def _log_phi(nu: float, z: float) -> float:
    """log int_0^inf u^{nu-1} exp(z u - u^2/2) du. u=e^s 치환 뒤 구간별 Gauss-Legendre, 로그 합산."""
    root = math.hypot(z, 2.0 * math.sqrt(nu))
    peak = (z + root) / 2 if z >= 0 else 2 * nu / (root - z)  # 자릿수 소실 방지
    top = math.log(peak + 10.0)  # phi'' <= -1 이므로 peak+-10 밖은 e^-50 이하
    tail = []
    if peak > 10.0:
        cuts = [math.log(peak - 10.0), math.log(peak), top]
    else:
        s1 = math.log(peak)
        s0 = min(math.log(1e-18 / (1.0 + abs(z))), s1 - 20.0)
        cuts = [s0] + [s for s in (s1 - 12, s1 - 6, s1 - 2, s1, s1 + 2, s1 + 4, s1 + 7) if s0 < s < top] + [top]
        tail = [nu * s0 - math.log(nu)]  # s<s0 에서 지수항=1 → 해석적 적분
    lo, hi = np.array(cuts[:-1])[:, None], np.array(cuts[1:])[:, None]
    half = (hi - lo) / 2
    s = (lo + hi) / 2 + half * _NODES
    u = np.exp(s)
    terms = nu * s + z * u - 0.5 * u * u + np.log(half * _WEIGHTS)
    return float(logsumexp(np.concatenate([terms.ravel(), tail])))


class _OU:
    def __init__(self, kappa, mean, sigma, r):
        self.mean, self.nu = mean, r / kappa
        self.k = math.sqrt(2.0 * kappa) / sigma

    def logF(self, x, sign=1.0):
        return _log_phi(self.nu, sign * self.k * (x - self.mean))

    def logG(self, x):
        return self.logF(x, -1.0)

    def dlogF(self, x, sign=1.0):
        z = sign * self.k * (x - self.mean)
        return sign * self.k * math.exp(_log_phi(self.nu + 1, z) - _log_phi(self.nu, z))

    def dlogG(self, x):
        return self.dlogF(x, -1.0)


def _fundamental(x, kappa, mean, sigma, r, sign):
    _check(kappa, mean, sigma, r)
    ou = _OU(kappa, mean, sigma, r)
    arr = np.asarray(x, dtype=float)
    if not np.all(np.isfinite(arr)):
        raise ValueError("x must be finite")
    out = np.exp([ou.logF(float(v), sign) for v in arr.ravel()]).reshape(arr.shape)
    return float(out) if arr.ndim == 0 else out


def ou_F(x, kappa, mean, sigma, r):
    """증가 기본해: sigma^2/2 F'' + kappa(mean-x) F' - r F = 0."""
    return _fundamental(x, kappa, mean, sigma, r, 1.0)


def ou_G(x, kappa, mean, sigma, r):
    """감소 기본해."""
    return _fundamental(x, kappa, mean, sigma, r, -1.0)


def _exit_vd(ou: _OU, x: float, b: float, c: float, L):
    """임계값 b(와 손절 L)를 쓸 때의 청산 가치와 x 에 대한 미분."""
    if x >= b or (L is not None and x <= L):
        return x - c, 1.0
    if L is None:
        v = (b - c) * math.exp(ou.logF(x) - ou.logF(b))
        return v, v * ou.dlogF(x)
    lFx, lGx, lFb, lGb, lFL, lGL = ou.logF(x), ou.logG(x), ou.logF(b), ou.logG(b), ou.logF(L), ou.logG(L)
    Rx = math.exp(lFL - lFx + lGx - lGL)
    Sx = math.exp(lFx - lFb + lGb - lGx)
    den = -math.expm1(lFL - lFb + lGb - lGL)
    p0, q0 = math.exp(lFx - lFb) / den, math.exp(lGx - lGL) / den
    dF, dG = ou.dlogF(x), ou.dlogG(x)
    v = (b - c) * p0 * (1 - Rx) + (L - c) * q0 * (1 - Sx)
    dv = (b - c) * p0 * (dF - Rx * dG) + (L - c) * q0 * (dG - Sx * dF)
    return v, dv


def _h_vd(ou, x, b, c, L):
    v, dv = _exit_vd(ou, x, b, c, L)
    return v - x - c, dv - 1.0


def exit_value(x, b, kappa, mean, sigma, r, c, stop_loss=None) -> float:
    """청산 임계값 b 를 쓰는 전략의 가치 (b=b* 이면 V(x))."""
    _check(kappa, mean, sigma, r, c, stop_loss)
    if not (np.isfinite(x) and np.isfinite(b)) or (stop_loss is not None and b <= stop_loss):
        raise ValueError("x, b must be finite and b > stop_loss")
    return float(_exit_vd(_OU(kappa, mean, sigma, r), float(x), float(b), c, stop_loss)[0])


def entry_value(x, d, b, kappa, mean, sigma, r, c, stop_loss=None, a=None) -> float:
    """진입: x<=d 면 즉시(손절형은 [a,d] 안에서), 청산은 b. (d,a,b 가 최적이면 J(x))"""
    _check(kappa, mean, sigma, r, c, stop_loss)
    if not all(np.isfinite(v) for v in (x, d, b)) or d >= b:
        raise ValueError("x, d, b must be finite and d < b")
    if (stop_loss is None) != (a is None) or (a is not None and not stop_loss < a < d):
        raise ValueError("a is required exactly with stop_loss, and stop_loss < a < d")
    ou = _OU(kappa, mean, sigma, r)
    if x > d:
        return float(_h_vd(ou, d, b, c, stop_loss)[0] * math.exp(ou.logG(x) - ou.logG(d)))
    if a is not None and x < a:
        return float(_h_vd(ou, a, b, c, stop_loss)[0] * math.exp(ou.logF(x) - ou.logF(a)))
    return float(_h_vd(ou, float(x), b, c, stop_loss)[0])


@dataclass(frozen=True)
class DoubleStop:
    kappa: float
    mean: float
    sigma: float
    r: float
    c: float
    stop_loss: float | None
    exit_level: float          # b*: X >= b* 에서 청산
    entry_level: float         # d*: X <= d* 에서 진입
    entry_lower: float | None  # a*: 손절형만. a* <= X <= d* 에서 진입

    def value_exit(self, x: float) -> float:
        return exit_value(x, self.exit_level, self.kappa, self.mean, self.sigma, self.r, self.c, self.stop_loss)

    def value_entry(self, x: float) -> float:
        return entry_value(x, self.entry_level, self.exit_level, self.kappa, self.mean, self.sigma, self.r,
                           self.c, self.stop_loss, self.entry_lower)


def _solve_exit(ou, kappa, mean, r, c, L, sd) -> float:
    pivot = (kappa * mean + r * c) / (kappa + r)
    if L is not None and L >= pivot:
        raise ValueError(f"stop_loss must be below {pivot:.6g}")

    def smooth_fit(b):
        if L is None:
            return (b - c) * ou.dlogF(b) - 1.0
        lFb, lGb, lFL, lGL = ou.logF(b), ou.logG(b), ou.logF(L), ou.logG(L)
        e = lFL - lFb + lGb - lGL
        R, den = math.exp(e), -math.expm1(e)
        dF, dG = ou.dlogF(b), ou.dlogG(b)
        return ((b - c) * (dF - R * dG) + (L - c) * math.exp(lGb - lGL) * (dG - dF)) / den - 1.0

    lo = c if L is None else max(pivot, L + 1e-6 * sd)
    if smooth_fit(lo) >= 0:
        raise ValueError("no exit threshold found (stop_loss too close to the continuation region)")
    step = sd
    for _ in range(60):
        hi = lo + step
        if smooth_fit(hi) > 0:
            return float(optimize.brentq(smooth_fit, lo, hi, xtol=1e-12 * max(sd, 1e-12), rtol=1e-14))
        lo, step = hi, step * 1.5
    raise ValueError("exit threshold could not be bracketed")


def _argmax_ratio(ou, lo, hi, b, c, L, sd, log_psi, dlog_psi) -> float:
    """h/psi (psi=F 또는 G) 를 최대화하는 점 = smooth-fit h' = h psi'/psi 의 근."""
    xs = np.linspace(lo, hi, _GRID)[1:-1]
    h = np.array([_h_vd(ou, x, b, c, L)[0] for x in xs])
    pos = np.flatnonzero(h > 0)
    if not len(pos):
        raise ValueError("entry is never optimal (cost or stop_loss too large)")
    score = [math.log(h[i]) - log_psi(xs[i]) for i in pos]
    i = int(pos[int(np.argmax(score))])
    if i in (0, len(xs) - 1):
        raise ValueError("entry threshold not inside the search interval")

    def fit(x):
        v, dv = _h_vd(ou, x, b, c, L)
        return dv - v * dlog_psi(x)

    return float(optimize.brentq(fit, xs[i - 1], xs[i + 1], xtol=1e-12 * sd, rtol=1e-14))


def solve_double_stop(kappa, mean, sigma, r, c, stop_loss=None) -> DoubleStop:
    """b*, d* (손절형은 a* 포함). 해가 없으면 ValueError."""
    _check(kappa, mean, sigma, r, c, stop_loss)
    ou = _OU(kappa, mean, sigma, r)
    sd = sigma / math.sqrt(2 * kappa)
    L = stop_loss
    b = _solve_exit(ou, kappa, mean, r, c, L, sd)
    a = None
    if L is None:
        # d* < (kappa*mean - r*c)/(kappa+r). 그 아래로 최댓값이 안에 들 때까지 넓힌다.
        hi = min(b, (kappa * mean - r * c) / (kappa + r) + 0.05 * sd)
        width = 8 * sd + 2 * c
        for _ in range(8):
            try:
                d = _argmax_ratio(ou, hi - width, hi, b, c, L, sd, ou.logG, ou.dlogG)
                break
            except ValueError:
                width *= 2
        else:
            raise ValueError("entry is never optimal within the search range")
    else:
        d = _argmax_ratio(ou, L, b, b, c, L, sd, ou.logG, ou.dlogG)
        a = _argmax_ratio(ou, L, b, b, c, L, sd, ou.logF, ou.dlogF)
        if not L < a < d:
            raise ValueError("no valid entry interval")
    return DoubleStop(float(kappa), float(mean), float(sigma), float(r), float(c), L, b, d, a)


def fit_ou_causal(x, t: int | None = None, window: int | None = None, dt: float = 1.0) -> dict:
    """시점 t 까지(x[:t+1], window 지정 시 마지막 window 개)만 쓰는 AR(1) OU 적합.

    반환 {"kappa","mean","sigma"}. 평균회귀가 아니거나 표본이 부족하면 ValueError.
    """
    x = np.asarray(x, dtype=float).ravel()
    t = len(x) - 1 if t is None else t
    if not 0 <= t < len(x) or not np.isfinite(dt) or dt <= 0 or (window is not None and window < 10):
        raise ValueError("bad t, dt or window")
    seg = x[: t + 1] if window is None else x[max(0, t + 1 - window): t + 1]
    if len(seg) < 10 or not np.all(np.isfinite(seg)):
        raise ValueError("need at least 10 finite observations")
    f = ou_fit_mle(seg, dt)
    if not (0 < f["theta"] < math.inf and f["sigma"] > 0 and np.isfinite(f["mu"])):
        raise ValueError("series is not mean reverting")
    return {"kappa": f["theta"], "mean": f["mu"], "sigma": f["sigma"]}
