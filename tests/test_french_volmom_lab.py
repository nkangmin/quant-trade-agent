import numpy as np
import pandas as pd

import french_volmom_lab as lab


def _series(n=900):
    rng = np.random.default_rng(1)
    return pd.Series(rng.normal(0.0003, 0.008, n), index=pd.bdate_range("2000-01-03", periods=n))


def test_managed_is_causal():
    s = _series()
    pd.testing.assert_frame_equal(lab.managed(s.iloc[:500]), lab.managed(s).loc[:s.index[499]])


def test_weight_uses_only_past_and_is_capped():
    s = _series()
    shocked = s.copy()
    shocked.iloc[-1] = -0.3
    a, b = lab.managed(s), lab.managed(shocked)
    assert a["w"].iloc[-1] == b["w"].iloc[-1]
    assert a["w"].max() <= lab.CAP


def test_verdict_needs_two_eras():
    assert lab.report(_series())["verdict"] == "INSUFFICIENT"


def test_ci_zero_for_identical_series_and_reproducible():
    s = _series()
    assert lab.sharpe_diff_ci(s, s, reps=50) == [0.0, 0.0]
    assert lab.sharpe_diff_ci(s, s * 0.5 + 0.001, reps=50) == lab.sharpe_diff_ci(s, s * 0.5 + 0.001, reps=50)


def test_factor_cost_penalises_higher_weight():
    df = lab.managed(_series())
    df["w"] = 2.0
    out = lab.cost_sensitivity(df)
    assert out["0.04"] < out["0.00"]
