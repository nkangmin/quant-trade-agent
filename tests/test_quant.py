import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import quant  # noqa: E402
import research  # noqa: E402

RNG = np.random.default_rng(7)


def days(n):
    return pd.bdate_range("2018-01-01", periods=n)


def ar1(b, n=4000, sigma=0.01):
    x = np.zeros(n)
    for i in range(1, n):
        x[i] = b * x[i - 1] + RNG.normal(0, sigma)
    return pd.Series(x, index=days(n))


def test_volatility_estimators_recover_known_volatility():
    r = pd.Series(RNG.normal(0, 0.02, 4000), index=days(4000))
    assert abs(quant.ewma_vol(r, 0.99).iloc[-500:].mean() - 0.02 * math.sqrt(252)) < 0.03
    c = 100 * np.exp(r.cumsum())
    o = c.shift(1).fillna(100)
    hi, lo = pd.concat([o, c], axis=1).max(axis=1) * 1.005, pd.concat([o, c], axis=1).min(axis=1) * 0.995
    assert 0.2 < quant.yang_zhang_vol(o, hi, lo, c, 250).iloc[-1] < 0.45
    assert quant.vol_weight(0.40) == 0.125 and quant.vol_weight(0.02) == 1.0


def test_kelly_is_zero_without_edge():
    assert quant.kelly_fraction(RNG.normal(-0.001, 0.02, 500)) == 0.0
    r = RNG.normal(0.002, 0.02, 100_000)
    assert abs(quant.kelly_fraction(r) - 0.002 / 0.02 ** 2 * 0.25) < 0.3 or quant.kelly_fraction(r) == 1.0


def test_ornstein_uhlenbeck_half_life_and_hurst():
    x = ar1(0.9)
    _, _, _, half = quant.ou_params(x, 2000)
    assert 4 < half.iloc[-1] < 10                                  # 이론값 6.6일
    walk = pd.Series(RNG.normal(0, 0.01, 4000), index=days(4000)).cumsum()
    assert 0.4 < quant.hurst(walk, 2000).iloc[-1] < 0.6
    assert quant.hurst(ar1(0.2), 2000).iloc[-1] < 0.25             # 강한 되돌림
    assert quant.s_score(x, 60).abs().median() < 2


def test_kalman_follows_a_trend_and_entropy_sees_order():
    t = pd.Series(np.arange(500) * 0.002 + RNG.normal(0, 0.005, 500), index=days(500))
    _, slope = quant.kalman_trend(t)
    assert 0.001 < slope.iloc[-1] < 0.003
    straight = pd.Series(np.arange(200.0), index=days(200))
    noise = pd.Series(RNG.normal(size=200), index=days(200))
    assert quant.permutation_entropy(straight).iloc[-1] < 0.01 < 0.8 < quant.permutation_entropy(noise).iloc[-1]


def test_formulas_do_not_look_ahead():
    x = pd.Series(RNG.normal(0, 0.01, 600), index=days(600)).cumsum()
    for fn in (lambda s: quant.s_score(s), lambda s: quant.hurst(s), lambda s: quant.kalman_trend(s)[1],
               lambda s: quant.permutation_entropy(s), lambda s: quant.ewma_vol(s.diff())):
        assert np.allclose(fn(x).iloc[:400].fillna(0), fn(x.iloc[:400]).fillna(0))


def test_deflated_sharpe_penalises_many_trials():
    r = RNG.normal(0.01, 0.05, 120)
    few, many = quant.deflated_sharpe(r, 2), quant.deflated_sharpe(r, 500)
    assert many["benchmark"] > few["benchmark"] and many["probability"] < few["probability"]
    assert quant.deflated_sharpe(np.zeros(5), 3)["probability"] == 0.0


def market(n=700, m=60):
    idx = days(n)
    names = [f"S{i}" for i in range(m)]
    c = pd.DataFrame(50 * np.exp(np.cumsum(RNG.normal(0, 0.02, (n, m)), axis=0)), index=idx, columns=names)
    return {"open": c.shift(1).fillna(c), "high": c * 1.01, "low": c * 0.99, "close": c,
            "volume": pd.DataFrame(1e6, index=idx, columns=names), "bench": pd.Series(100 * np.exp(np.cumsum(RNG.normal(0, 0.01, n))), index=idx)}


def test_research_finds_nothing_in_pure_noise():
    w = market()
    long_ = research.long_backtest(w, top=10)
    assert long_["passed"] == [] and "universe" in long_["table"] and long_["tried"] == 12
    swing = research.swing_backtest(w)
    assert swing["passed"] == [] and swing["tried"] == 6


def test_days_without_the_index_are_dropped():
    w = market(40, 3)
    bench = w.pop("bench").iloc[:-1]                       # 마지막 날은 일부 종목에만 있는 날
    out = research.on_benchmark_days(w, bench)
    assert len(out["close"]) == 39 and out["close"].index[-1] == out["bench"].index[-1]
