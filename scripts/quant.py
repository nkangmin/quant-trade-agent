"""공개 논문의 수학·통계물리 공식 모음. 계산만 하고 판단은 하지 않는다. (퀀트 업체의 실제 사내 공식은 비공개라 알 수 없다.)

위험 크기
- ewma_vol           RiskMetrics(1996) 지수가중 변동성
- yang_zhang_vol     Yang & Zhang(2000) 시가·고가·저가·종가 변동성
- vol_weight         Moreira & Muir(2017), Barroso & Santa-Clara(2015): 변동성이 클수록 작게
- kelly_fraction     Kelly(1956). 추정 오차 때문에 4분의 1만 쓴다
시계열의 성질 (통계물리)
- ou_half_life, s_score   Ornstein-Uhlenbeck 평균회귀 (Avellaneda & Lee 2010)
- hurst              Hurst(1951): 0.5 아래면 되돌리고, 위면 추세가 이어지는 성향
- kalman_trend       Kalman(1960) 필터로 추정한 추세와 기울기
- permutation_entropy  Bandt & Pompe(2002): 1 이면 무질서, 낮을수록 순서에 규칙이 있다
유동성·검증
- amihud             Amihud(2002) 비유동성
- deflated_sharpe    Bailey & Lopez de Prado(2014): 여러 번 시험한 만큼 깎은 샤프
넓은 표(날짜×종목)와 한 종목(Series) 모두에 쓴다. 모든 값은 그날 종가까지만 본다.
"""
from __future__ import annotations

import math
from statistics import NormalDist

import numpy as np
import pandas as pd

YEAR = 252
POSITION_VOL = 0.05          # 한 종목이 계좌 변동성에 보태는 연간 몫의 상한
_N = NormalDist()


def ewma_vol(returns, lam: float = 0.94):
    return np.sqrt((returns ** 2).ewm(alpha=1 - lam, adjust=False).mean() * YEAR)


def yang_zhang_vol(o, h, l, c, n: int = 20):
    """밤사이 + 장중 + Rogers-Satchell 항을 섞은 연율 변동성."""
    prev = c.shift(1)
    overnight = np.log(o / prev)
    intraday = np.log(c / o)
    rs = np.log(h / c) * np.log(h / o) + np.log(l / c) * np.log(l / o)
    k = 0.34 / (1.34 + (n + 1) / (n - 1))
    var = overnight.rolling(n).var() + k * intraday.rolling(n).var() + (1 - k) * rs.rolling(n).mean()
    return np.sqrt(var.clip(lower=0) * YEAR)


def vol_weight(annual_vol: float, budget: float = POSITION_VOL, cap: float = 1.0) -> float:
    """연 변동성에 반비례하는 비중. 변동성 40% 종목은 12.5%."""
    if not annual_vol or annual_vol <= 0 or math.isnan(annual_vol):
        return cap
    return min(cap, budget / annual_vol)


def kelly_fraction(returns: list[float] | np.ndarray, fraction: float = 0.25) -> float:
    """거래 수익률 표본의 평균/분산(연속 근사 f*=μ/σ²)에 4분의 1. 우위가 없으면 0."""
    r = np.asarray(returns, dtype=float)
    r = r[~np.isnan(r)]
    if len(r) < 30 or r.var(ddof=1) <= 0 or r.mean() <= 0:
        return 0.0
    return float(min(r.mean() / r.var(ddof=1) * fraction, 1.0))


def ou_params(x, n: int = 60):
    """x_t = a + b x_{t-1} + e 를 굴려 맞춘다. (기울기 b, 평형 평균, 평형 표준편차, 반감기[일])."""
    lag = x.shift(1)
    mx, my = lag.rolling(n).mean(), x.rolling(n).mean()
    cov = (lag * x).rolling(n).mean() - mx * my
    var = (lag ** 2).rolling(n).mean() - mx ** 2
    b = cov / var.where(var > 0)
    b = b.where((b > 0) & (b < 0.999))
    a = my - b * mx
    resid_var = ((x ** 2).rolling(n).mean() - my ** 2) - b * cov
    mean = a / (1 - b)
    sigma_eq = np.sqrt(resid_var.clip(lower=0) / (1 - b ** 2))
    half_life = -math.log(2) / np.log(b)
    return b, mean, sigma_eq, half_life


def s_score(x, n: int = 60):
    """평형에서 몇 표준편차 떨어졌는가. 음수면 아래로 벗어남."""
    _, mean, sigma_eq, _ = ou_params(x, n)
    return (x - mean) / sigma_eq.where(sigma_eq > 0)


def hurst(log_price, n: int = 120, lags: tuple = (2, 4, 8, 16)):
    """std(x_t - x_{t-k}) ~ k^H 의 기울기."""
    xs = np.log(np.array(lags, dtype=float))
    xs = xs - xs.mean()
    total = None
    for weight, k in zip(xs, lags):
        spread = (log_price - log_price.shift(k)).rolling(n).std()
        part = np.log(spread.where(spread > 0)) * weight
        total = part if total is None else total + part
    return total / float((xs ** 2).sum())


def kalman_trend(log_price: pd.DataFrame | pd.Series, q_level: float = 1e-5, q_slope: float = 1e-7, r: float = 4e-4):
    """상태 = (수준, 기울기). (수준, 하루 기울기)를 돌려준다. 결측일은 예측만 한다."""
    frame = log_price.to_frame() if isinstance(log_price, pd.Series) else log_price
    z = frame.to_numpy(dtype=float)
    n, m = z.shape
    level, slope = np.full(m, np.nan), np.zeros(m)
    p11, p12, p22 = np.ones(m), np.zeros(m), np.ones(m) * 1e-4
    out_level, out_slope = np.full((n, m), np.nan), np.full((n, m), np.nan)
    for i in range(n):
        fresh = np.isnan(level) & ~np.isnan(z[i])
        level[fresh] = z[i][fresh]
        level = level + slope
        p11, p12, p22 = p11 + 2 * p12 + p22 + q_level, p12 + p22, p22 + q_slope
        seen = ~np.isnan(z[i]) & ~np.isnan(level)
        gain1, gain2 = p11 / (p11 + r), p12 / (p11 + r)
        error = np.where(seen, z[i] - level, 0.0)
        level = level + np.where(seen, gain1, 0) * error
        slope = slope + np.where(seen, gain2, 0) * error
        p22 = p22 - np.where(seen, gain2 * p12, 0)
        p12 = p12 * (1 - np.where(seen, gain1, 0))
        p11 = p11 * (1 - np.where(seen, gain1, 0))
        out_level[i], out_slope[i] = level, slope
    a = pd.DataFrame(out_level, index=frame.index, columns=frame.columns)
    b = pd.DataFrame(out_slope, index=frame.index, columns=frame.columns)
    return (a.iloc[:, 0], b.iloc[:, 0]) if isinstance(log_price, pd.Series) else (a, b)


def permutation_entropy(price, n: int = 60):
    """연속 3일의 순서 모양 6가지의 빈도로 만든 엔트로피 (0~1)."""
    a, b, c = price.shift(2), price.shift(1), price
    patterns = ((a < b) & (b < c), (a < c) & (c <= b), (b <= a) & (a < c), (b < c) & (c <= a), (c <= a) & (a < b), (c <= b) & (b <= a))
    total = None
    for p in patterns:
        share = p.astype(float).where(a.notna()).rolling(n).mean()
        part = -(share * np.log(share.where(share > 0))).fillna(0).where(share.notna())
        total = part if total is None else total + part
    return total / math.log(len(patterns))


def amihud(returns, dollar_volume, n: int = 20):
    return (returns.abs() / dollar_volume.where(dollar_volume > 0)).rolling(n).mean() * 1e9


def deflated_sharpe(returns, trials: int, trial_sharpe_std: float | None = None) -> dict:
    """(관측 샤프, 우연으로 기대되는 최고 샤프, 진짜일 확률). returns 는 같은 간격의 수익률."""
    r = np.asarray(returns, dtype=float)
    r = r[~np.isnan(r)]
    n = len(r)
    if n < 10 or r.std(ddof=1) <= 0:
        return {"sharpe": 0.0, "benchmark": 0.0, "probability": 0.0, "n": n}
    sr = r.mean() / r.std(ddof=1)
    z = (r - r.mean()) / r.std()
    skew, kurt = float((z ** 3).mean()), float((z ** 4).mean())
    spread = trial_sharpe_std if trial_sharpe_std is not None else 1 / math.sqrt(n - 1)
    trials = max(int(trials), 2)
    gamma = 0.5772156649
    benchmark = spread * ((1 - gamma) * _N.inv_cdf(1 - 1 / trials) + gamma * _N.inv_cdf(1 - 1 / (trials * math.e)))
    denominator = math.sqrt(max(1 - skew * sr + (kurt - 1) / 4 * sr ** 2, 1e-12))
    return {"sharpe": float(sr), "benchmark": float(benchmark), "probability": float(_N.cdf((sr - benchmark) * math.sqrt(n - 1) / denominator)), "n": n}
