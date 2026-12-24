import numpy as np
import pandas as pd

from scripts import behavioral_ic_report as r


def _ohlc(n=700, seed=1):
    g = np.random.default_rng(seed)
    idx = pd.bdate_range("2018-01-01", periods=n)
    return pd.DataFrame({"close": 100 * np.exp(np.cumsum(g.normal(0, 0.01, n))),
                         "volume": g.integers(1_000, 9_000, n)}, index=idx)


def test_features_causal():
    df = _ohlc()
    cols = ["cgo", "mom", "high52", "max5"]
    pd.testing.assert_frame_equal(r.features(df.iloc[:600])[cols], r.features(df)[cols].iloc[:600])
    f = r.features(df)
    assert np.isclose(f["fwd"].iloc[10], df.close.iloc[32] / df.close.iloc[11] - 1)


def test_planted_signal_detected_and_wrong_sign_rejected():
    g = np.random.default_rng(0)
    rows = []
    for d in range(60):
        s = g.normal(size=80)
        rows.append(pd.DataFrame({"date": d, "cgo": g.normal(size=80), "mom": g.normal(size=80),
                                  "high52": s, "max5": s, "fwd": s + g.normal(size=80)}))
    out = r.ic_panel(pd.concat(rows))
    assert out["high52"]["pass"] and not out["max5"]["pass"] and not out["cgo_resid"]["pass"]


def test_momentum_control_removes_pure_momentum_effect():
    g = np.random.default_rng(2)
    rows = []
    for d in range(60):
        m = g.normal(size=80)
        rows.append(pd.DataFrame({"date": d, "cgo": m + 0.5 * g.normal(size=80), "mom": m,
                                  "high52": g.normal(size=80), "max5": g.normal(size=80),
                                  "fwd": m + g.normal(size=80)}))
    assert not r.ic_panel(pd.concat(rows))["cgo_resid"]["pass"]
