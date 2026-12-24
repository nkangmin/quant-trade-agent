"""스트레스 몬테카를로(보고 전용): t-코퓰라 + GARCH(1,1) + 점프 + 위기 국면(상관 0.90).

어떤 위험 한도도 읽거나 바꾸지 않고 주문도 없다. 가정:
- 드리프트 0(과거 평균을 쓰지 않음), 매일 목표 비중으로 재조정, 남는 현금 수익 0.
- 위기 국면은 상관만 올린다(모든 쌍 >= crash_corr). 단일 자산에는 효과가 없다.
- 일간 손실 확률은 경로·일 단위 비율이며, 한 번이라도 발생한 경로 비율은 따로 낸다.
"""
from __future__ import annotations

import argparse
import json
from itertools import combinations

import numpy as np
from scipy.special import stdtr, stdtrit

from quant_core.dependence_copula import student_t_lower_tail

MDD_LIMIT, DAILY_LIMIT = 0.15, -0.025
MIN_ROWS = 30
_EPS = 1e-12


def calibrate(returns) -> dict:
    """(T, N) 일간 단순수익률 -> 상관, t 자유도, GARCH(1,1), 점프."""
    r = np.asarray(returns, dtype=float)
    if r.ndim != 2 or len(r) < MIN_ROWS or not np.isfinite(r).all():
        raise ValueError(f"수익률은 결측 없는 (T>={MIN_ROWS}, N) 행렬이어야 한다")
    t, n = r.shape
    e = r - r.mean(axis=0)
    e[:, np.ptp(r, axis=0) == 0] = 0.0
    # 점프: 로버스트 표준편차의 4배 초과
    dev = e - np.median(e, axis=0)
    scale = 1.4826 * np.median(np.abs(dev), axis=0)
    scale = np.where(scale > _EPS, scale, e.std(axis=0))
    is_jump = (np.abs(dev) > 4 * scale) & (scale > _EPS)
    jumps = [e[is_jump[:, i], i] for i in range(n)]
    diff = np.where(is_jump, 0.0, e)                     # 점프를 뺀 확산 성분
    var = np.mean(diff ** 2, axis=0)

    # GARCH: 분산 타기팅 + 격자 준우도
    grid = np.array([(a, b) for a in (0.02, 0.05, 0.08, 0.12, 0.18)
                     for b in (0.70, 0.80, 0.85, 0.90, 0.94) if a + b < 0.999])
    a, b = grid[:, :1], grid[:, 1:]
    omega = (1 - a - b) * var
    h = np.broadcast_to(var, omega.shape).copy()
    ll = np.zeros_like(h)
    for x2 in diff ** 2:
        safe = np.maximum(h, _EPS)
        ll -= np.log(safe) + x2 / safe
        h = omega + a * x2 + b * h
    best, col = ll.argmax(axis=0), np.arange(n)

    moving = var > _EPS
    corr = np.eye(n)
    idx = np.flatnonzero(moving)
    if len(idx) > 1:
        corr[np.ix_(idx, idx)] = np.corrcoef(e[:, idx], rowvar=False)
    nus = [student_t_lower_tail(e[:, i], e[:, j], nus=(3, 4, 5, 6, 8, 10, 15, 20, 30, 50))["nu"]
           for i, j in list(combinations(idx, 2))[:45]]
    return {"corr": corr, "nu": float(np.median(nus)) if nus else 5.0,
            "alpha": grid[best, 0], "beta": grid[best, 1], "omega": omega[best, col],
            "h0": h[best, col], "jump_p": is_jump.sum(axis=0) / t, "jumps": jumps}


def _root(corr: np.ndarray) -> np.ndarray:
    val, vec = np.linalg.eigh(corr)
    m = vec * np.sqrt(np.clip(val, 0, None))
    return m / np.linalg.norm(m, axis=1, keepdims=True)


def crash_correlation(corr: np.ndarray, target: float = 0.90) -> np.ndarray:
    """전부 1 인 행렬과 섞어 모든 쌍을 target 이상으로 올린다(PSD 유지)."""
    low = float(corr.min())
    w = max(0.0, (target - low) / (1 - low)) if low < 1 else 0.0
    return (1 - w) * corr + w


def simulate(weights, returns, paths: int = 10_000, horizon: int = 252, seed: int = 0,
             crash_corr: float = 0.90, p_crash: float = 0.01, p_recover: float = 0.10,
             copula_nu: float | None = None, marginal_nu: float | None = None) -> np.ndarray:
    """레버리지 1 의 포트폴리오 일간 수익률 (paths, horizon).

    copula_nu 는 자산 간 의존성, marginal_nu 는 각 자산 분포의 t 자유도(>2). None 이면 적합값."""
    w = np.asarray(weights, dtype=float)
    m = calibrate(returns)
    n = len(m["omega"])
    if w.shape != (n,) or not np.isfinite(w).all():
        raise ValueError("비중 수가 자산 수와 다르거나 유한하지 않다")
    rng = np.random.default_rng(seed)
    calm, crash = _root(m["corr"]), _root(crash_correlation(m["corr"], crash_corr))
    nu = m["nu"] if copula_nu is None else float(copula_nu)
    nu_marg = m["nu"] if marginal_nu is None else float(marginal_nu)
    for given in (copula_nu, marginal_nu):
        if given is not None and not (np.isfinite(given) and given > 2):
            raise ValueError("copula_nu, marginal_nu 는 2 보다 큰 유한값이어야 한다")
    h = np.tile(m["h0"], (paths, 1))
    stationary = p_crash / (p_crash + p_recover) if p_crash > 0 else 0.0
    in_crash = rng.random(paths) < stationary
    out = np.empty((paths, horizon))
    for d in range(horizon):
        g = rng.standard_normal((paths, n))
        z = np.where(in_crash[:, None], g @ crash.T, g @ calm.T)
        chi = rng.chisquare(nu, paths)[:, None]
        if nu_marg == nu:
            z *= np.sqrt((nu - 2) / chi)                             # 단위분산 다변량 t
        else:   # t(nu) 코퓰라 -> t(nu_marg) 주변분포. 아래꼬리로 접어 정밀도 유지
            x = z * np.sqrt(nu / chi)
            q = stdtrit(nu_marg, stdtr(nu, -np.abs(x)))
            z = np.copysign(q, x) * np.sqrt((nu_marg - 2) / nu_marg)
        eps = np.sqrt(h) * z
        h = m["omega"] + m["alpha"] * eps ** 2 + m["beta"] * h
        hit = rng.random((paths, n)) < m["jump_p"]
        for i in range(n):
            if len(m["jumps"][i]):
                eps[:, i] += np.where(hit[:, i], rng.choice(m["jumps"][i], paths), 0.0)
        out[:, d] = np.maximum(eps, -1.0) @ w
        u = rng.random(paths)
        in_crash = np.where(in_crash, u >= p_recover, u < p_crash)
    return out


def metrics(port: np.ndarray, leverage: float = 1.0) -> dict:
    r = np.maximum(port * leverage, -1.0)
    wealth = np.cumprod(1 + r, axis=1)
    peak = np.maximum(np.maximum.accumulate(wealth, axis=1), 1.0)
    dd = 1 - wealth / peak
    under = dd > 1e-12
    day = np.arange(1, r.shape[1] + 1)
    last_dry = np.maximum.accumulate(np.where(under, 0, day), axis=1)
    breach = r <= DAILY_LIMIT
    return {"p_mdd_ge_15": float(np.mean(dd.max(axis=1) >= MDD_LIMIT)),
            "p_daily_loss_le_2_5": float(breach.mean()),
            "p_any_daily_loss_in_path": float(breach.any(axis=1).mean()),
            "median_time_under_water_days": float(np.median((day - last_dry).max(axis=1)))}


def safe_leverage(port: np.ndarray, max_p_mdd: float = 0.05, max_p_daily: float = 0.01,
                  cap: float = 1.0, step: float = 0.01) -> float:
    """0 부터 올리며 두 확률 한도를 연속으로 만족하는 가장 큰 배수."""
    best = 0.0
    for lev in np.append(np.arange(step, cap - 1e-9, step), cap):
        x = metrics(port, lev)
        if x["p_mdd_ge_15"] > max_p_mdd or x["p_daily_loss_le_2_5"] > max_p_daily:
            break
        best = float(lev)
    return round(best, 6)


def stress(weights, returns, max_p_mdd: float = 0.05, max_p_daily: float = 0.01,
           cap: float = 1.0, **sim) -> dict:
    port = simulate(weights, returns, **sim)
    return {**metrics(port), "safe_leverage": safe_leverage(port, max_p_mdd, max_p_daily, cap),
            "max_p_mdd": max_p_mdd, "max_p_daily": max_p_daily, "leverage_cap": cap,
            "paths": port.shape[0], "horizon_days": port.shape[1], "report_only": True}


def load_csv(path: str):
    """헤더=종목, 첫 열이 날짜 문자열이면 버린다. 결측 행은 제외."""
    import pandas as pd

    df = pd.read_csv(path)
    if len(df.columns) and not pd.api.types.is_numeric_dtype(df.iloc[:, 0]):
        df = df.iloc[:, 1:]
    df = df.apply(pd.to_numeric, errors="raise").dropna()
    return list(df.columns), df.to_numpy(dtype=float)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="스트레스 몬테카를로(보고 전용)")
    ap.add_argument("csv", help="일간 단순수익률 CSV")
    ap.add_argument("--weights", required=True, help="0.5,0.3 (열 순서) 또는 AAA=0.5,BBB=0.3")
    ap.add_argument("--paths", type=int, default=10_000)
    ap.add_argument("--horizon", type=int, default=252)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--max-p-mdd", type=float, default=0.05)
    ap.add_argument("--max-p-daily", type=float, default=0.01)
    ap.add_argument("--cap", type=float, default=1.0)
    a = ap.parse_args(argv)
    names, returns = load_csv(a.csv)
    parts = a.weights.split(",")
    if "=" in a.weights:
        given = {k.strip(): float(v) for k, v in (p.split("=") for p in parts)}
        if set(given) - set(names):
            ap.error(f"CSV 에 없는 종목: {sorted(set(given) - set(names))}")
        weights = [given.get(k, 0.0) for k in names]
    else:
        weights = [float(p) for p in parts]
    print(json.dumps(stress(weights, returns, a.max_p_mdd, a.max_p_daily, a.cap,
                            paths=a.paths, horizon=a.horizon, seed=a.seed), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
