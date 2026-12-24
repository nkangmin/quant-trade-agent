import numpy as np
import pandas as pd

from scripts import micro_spread_report as ms
from scripts import rough_ensemble_report as re_


def _bars(n, seed=0):
    g = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(g.normal(0, 0.01, n)))
    return pd.DataFrame({"high": close * (1 + g.uniform(0, 0.01, n)), "low": close * (1 - g.uniform(0, 0.01, n)),
                         "close": close, "volume": g.integers(1000, 5000, n).astype(float)})


def _var(n, seed=0):
    g = np.random.default_rng(seed)
    x = np.zeros(n)
    for i in range(1, n):
        x[i] = 0.9 * x[i - 1] + 0.4 * g.normal()
    return np.exp(x - 9)


def test_spread_estimates_are_causal():
    d = _bars(300)
    pd.testing.assert_frame_equal(ms.estimates(d.iloc[:200]), ms.estimates(d).iloc[:200])


def test_spread_stats_and_summary():
    stats = [ms.symbol_stats(_bars(600, s)) for s in range(10)]
    out = ms.summarize(stats)
    assert out["symbols"] == 10 and out["window_negative_share"] == {k: 0.0 for k in ("cs", "ar2", "arm", "roll")}
    assert set(out["median_bp_by_liquidity_group"]) == {1, 2, 3, 4, 5}
    assert out["rank_corr_cross_section"]["cs"]["cs"] == 1.0


def test_ensemble_is_causal():
    v = _var(800)
    full, part = re_.forecasts(v), re_.forecasts(v[:650])
    for k in full:
        np.testing.assert_allclose(part[k], full[k][:650], rtol=1e-10)


def test_components_match_rough_vol():
    v = _var(800, 1)
    base = re_.rv.compare_qlike(v, re_.START, re_.REFIT, re_.WINDOW, re_.BURN)
    f = re_.forecasts(v)
    for k in ("rough", "har"):
        np.testing.assert_allclose(re_.rv.qlike(v[re_.START + 1:], f[k][re_.START:-1]), base["loss"][k])
    w = f["w"][re_.START:-1]
    assert ((w > 0) & (w < 1)).all()
