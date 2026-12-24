"""옵션 파생 도구: BSM 가격·그릭스, 내재변동성, SABR(Hagan), Breeden-Litzenberger 위험중립 밀도,
분산 위험 프리미엄, 딜러 GEX. numpy/scipy 만 쓴다.

주의: 위험중립 확률은 가격에 위험 프리미엄이 섞인 값이지 실제 확률이 아니다. 잡음 있는 호가를
그대로 두 번 미분하면 음의 밀도가 생기며, 숨기지 않고 그 질량을 보고한다. GEX 는 딜러 포지션
가정에 전적으로 의존한다. 옵션은 유럽형으로 본다. 연구용이며 매매에 연결하지 않는다."""
from __future__ import annotations

import numpy as np
from scipy.optimize import brentq, least_squares
from scipy.special import ndtr


def _finite(name, x, positive=False) -> np.ndarray:
    a = np.asarray(x, dtype=float)
    if a.size == 0 or not np.isfinite(a).all():
        raise ValueError(f"{name}: 비었거나 비정상 값이 있음")
    if positive and not (a > 0).all():
        raise ValueError(f"{name}: 모두 양수여야 함")
    return a


def _is_call(kind) -> np.ndarray:
    k = np.asarray(kind)
    if not np.isin(k, ("call", "put")).all():
        raise ValueError("kind 는 'call' 또는 'put'")
    return k == "call"


def _d1d2(S, K, T, r, sigma, q):
    S, K = _finite("S", S, True), _finite("K", K, True)
    T, sigma = _finite("T", T, True), _finite("sigma", sigma, True)
    r, q = _finite("r", r), _finite("q", q)
    vt = sigma * np.sqrt(T)
    d1 = (np.log(S / K) + (r - q + 0.5 * sigma ** 2) * T) / vt
    return S, K, T, r, sigma, q, d1, d1 - vt


def bsm_price(S, K, T, r, sigma, q=0.0, kind="call") -> np.ndarray:
    """Black-Scholes-Merton 가격(연속 배당 q). T 는 연 단위."""
    w = np.where(_is_call(kind), 1.0, -1.0)
    S, K, T, r, sigma, q, d1, d2 = _d1d2(S, K, T, r, sigma, q)
    return w * (S * np.exp(-q * T) * ndtr(w * d1) - K * np.exp(-r * T) * ndtr(w * d2))


def bsm_greeks(S, K, T, r, sigma, q=0.0, kind="call") -> dict:
    """vega·vanna 는 변동성 1.0 당. theta=dV/dt, charm=dDelta/dt 는 달력 시간 1년당(= -d/dT)."""
    w = np.where(_is_call(kind), 1.0, -1.0)
    S, K, T, r, sigma, q, d1, d2 = _d1d2(S, K, T, r, sigma, q)
    dq, dr, sq = np.exp(-q * T), np.exp(-r * T), np.sqrt(T)
    pdf = np.exp(-0.5 * d1 ** 2) / np.sqrt(2 * np.pi)
    return {
        "delta": w * dq * ndtr(w * d1),
        "gamma": dq * pdf / (S * sigma * sq),
        "vega": S * dq * pdf * sq,
        "theta": (-S * dq * pdf * sigma / (2 * sq) - w * r * K * dr * ndtr(w * d2)
                  + w * q * S * dq * ndtr(w * d1)),
        "vanna": -dq * pdf * d2 / sigma,
        "charm": w * q * dq * ndtr(w * d1)
        - dq * pdf * (2 * (r - q) * T - d2 * sigma * sq) / (2 * T * sigma * sq),
    }


def implied_vol(price, S, K, T, r, q=0.0, kind="call", lo=1e-6, hi=10.0) -> float:
    """스칼라 내재변동성. 무차익 범위 밖이거나 [lo,hi] 로 풀 수 없으면 ValueError."""
    price = float(_finite("price", price))

    def gap(v):
        return float(bsm_price(S, K, T, r, v, q, kind)) - price

    g_lo, g_hi = gap(lo), gap(hi)
    if not g_lo < 0 < g_hi:
        raise ValueError("가격이 무차익 범위 밖이거나 시간가치가 너무 작아 내재변동성을 정할 수 없음")
    return float(brentq(gap, lo, hi, xtol=1e-12))


def sabr_vol(F, K, T, alpha, beta, rho, nu) -> np.ndarray:
    """Hagan et al.(2002) 로그정규 SABR 근사. 긴 만기·먼 행사가·큰 nu 에서는 부정확하다."""
    F, K = _finite("F", F, True), _finite("K", K, True)
    T = _finite("T", T, True)
    if not (alpha > 0 and 0 <= beta <= 1 and -1 < rho < 1 and nu >= 0):
        raise ValueError("alpha>0, 0<=beta<=1, |rho|<1, nu>=0 이어야 함")
    b, L = 1 - beta, np.log(F / K)
    fk = (F * K) ** (b / 2)
    z = nu / alpha * fk * L
    x = np.log((np.sqrt(1 - 2 * rho * z + z ** 2) + z - rho) / (1 - rho))
    small = np.abs(z) < 1e-7
    zx = np.where(small, 1 - rho * z / 2, z / np.where(small, 1.0, x))
    den = fk * (1 + b ** 2 / 24 * L ** 2 + b ** 4 / 1920 * L ** 4)
    corr = 1 + T * (b ** 2 / 24 * alpha ** 2 / fk ** 2 + rho * beta * nu * alpha / (4 * fk)
                    + (2 - 3 * rho ** 2) / 24 * nu ** 2)
    return alpha / den * zx * corr


def sabr_calibrate(F, strikes, T, vols, beta=0.5) -> dict:
    """beta 고정, (alpha,rho,nu) 를 변동성 최소제곱으로 적합(여러 시작점). rmse 는 변동성 단위."""
    F = float(_finite("F", F, True))
    K, v = _finite("strikes", strikes, True), _finite("vols", vols, True)
    if K.ndim != 1 or K.shape != v.shape or len(np.unique(K)) < 3:
        raise ValueError("서로 다른 행사가 3개 이상과 같은 길이의 vols 가 필요")
    a0 = float(v[np.argmin(np.abs(K - F))]) * F ** (1 - beta)
    fits = [least_squares(lambda p: sabr_vol(F, K, T, p[0], beta, p[1], p[2]) - v,
                          (a0, rho0, nu0), bounds=([1e-8, -0.999, 1e-8], [np.inf, 0.999, 20.0]),
                          x_scale=(a0, 0.5, 0.5), xtol=1e-14, ftol=1e-14, gtol=1e-14)
            for rho0 in (-0.5, 0.0, 0.5) for nu0 in (0.2, 1.0)]
    best = min(fits, key=lambda s: s.cost)
    a, rho, nu = (float(p) for p in best.x)
    return {"alpha": a, "beta": float(beta), "rho": rho, "nu": nu,
            "rmse": float(np.sqrt(np.mean(best.fun ** 2))), "success": bool(best.success)}


def breeden_litzenberger(strikes, calls, T, r) -> dict:
    """f(K)=e^{rT} d2C/dK2. 불균등 격자 가능. 내부 행사가마다 밀도와 확률질량(mass)을 돌려준다.

    음의 질량은 자르지 않고 negative_mass 로 보고한다. left_tail/right_tail 은 격자 밖 질량이다.
    """
    K, C = _finite("strikes", strikes, True), _finite("calls", calls)
    T, r = float(_finite("T", T, True)), float(_finite("r", r))
    if K.ndim != 1 or K.shape != C.shape or len(K) < 3 or not (np.diff(K) > 0).all() or (C < 0).any():
        raise ValueError("strikes 는 3개 이상 순증가, calls 는 같은 길이의 0 이상")
    h = np.diff(K)
    slope = np.exp(r * T) * np.diff(C) / h          # 구간 중점에서 P(S_T<=m)-1
    mass = np.diff(slope)
    return {
        "strikes": K[1:-1], "density": mass / ((h[:-1] + h[1:]) / 2), "mass": mass,
        "negative_mass": float(-mass[mass < 0].sum()), "total_mass": float(mass.sum()),
        "left_tail": float(1 + slope[0]), "right_tail": float(-slope[-1]),
        "cdf_strikes": (K[:-1] + K[1:]) / 2, "cdf": 1 + slope,
    }


def rn_moments(rnd: dict) -> dict:
    """log S_T 의 위험중립 평균·표준편차·왜도·초과첨도. 격자 안 질량으로 정규화(꼬리 절단 편향 있음)."""
    total = rnd["total_mass"]
    if total <= 0:
        raise ValueError("총 질량이 0 이하")
    x, p = np.log(rnd["strikes"]), rnd["mass"] / total
    mean = float(p @ x)
    m2, m3, m4 = (float(p @ (x - mean) ** n) for n in (2, 3, 4))
    if m2 <= 0:
        raise ValueError("분산이 0 이하(음의 밀도가 과다)")
    return {"mean": mean, "std": m2 ** 0.5, "skew": m3 / m2 ** 1.5, "excess_kurtosis": m4 / m2 ** 2 - 3,
            "covered_mass": total, "negative_mass": rnd["negative_mass"]}


def prob_below(rnd: dict, k: float) -> float:
    """위험중립 P(S_T<k). 콜 기울기의 선형보간이며 외삽하지 않는다. 차익이 있으면 [0,1] 밖일 수 있다."""
    x = rnd["cdf_strikes"]
    k = float(_finite("k", k, True))
    if not x[0] <= k <= x[-1]:
        raise ValueError(f"k 는 [{x[0]}, {x[-1]}] 안이어야 함")
    return float(np.interp(k, x, rnd["cdf"]))


def variance_risk_premium(implied_vol_, returns, periods: int = 252) -> float:
    """연율 분산 단위 IV^2 - mean(r^2)*periods. 사전 프리미엄을 보려면 returns 는 옵션 만기까지의
    사후 수익률이어야 하고, 과거 수익률을 넣으면 대용치일 뿐이다."""
    iv = float(_finite("implied_vol", implied_vol_, True))
    x = _finite("returns", returns)
    if periods <= 0:
        raise ValueError("periods>0 이어야 함")
    return float(iv ** 2 - np.mean(x ** 2) * periods)


def dealer_gex(spot, strikes, T, vols, open_interest, kinds, r=0.0, q=0.0, multiplier=100) -> dict:
    """기초자산 1% 변동당 딜러 감마 노출(달러).

    가정(관측 사실 아님): 고객이 콜을 팔고 풋을 사서 딜러는 콜 롱(+), 풋 숏(-)이다.
    실제 딜러 재고는 알 수 없으며 가정이 틀리면 부호가 뒤집힌다.
    """
    spot = float(_finite("spot", spot, True))
    K, oi = _finite("strikes", strikes, True), _finite("open_interest", open_interest)
    kinds = np.asarray(kinds)
    if K.ndim != 1 or not K.shape == oi.shape == kinds.shape or (oi < 0).any() or multiplier <= 0:
        raise ValueError("체인 열의 길이가 같아야 하고 OI>=0, multiplier>0")
    call = _is_call(kinds)
    gamma = bsm_greeks(spot, K, T, r, vols, q, kinds)["gamma"]
    gex = np.where(call, 1.0, -1.0) * gamma * oi * multiplier * spot ** 2 * 0.01
    u, inv = np.unique(K, return_inverse=True)
    return {"total": float(gex.sum()), "call": float(gex[call].sum()), "put": float(gex[~call].sum()),
            "strikes": u, "by_strike": np.bincount(inv, weights=gex),
            "assumption": "dealer long calls, short puts"}
