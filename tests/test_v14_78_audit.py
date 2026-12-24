import numpy as np
import pytest

import cot_crowding_report as cot
from quant_core import causal_stats as cs


def test_dml_rejects_constant_treatment():
    rng = np.random.default_rng(0)
    with pytest.raises(ValueError):
        cs.dml_partial_linear(rng.standard_normal(200), np.full(200, 0.1), rng.standard_normal(200))


def test_particle_filter_raises_when_all_weights_vanish():
    with pytest.raises(ValueError):
        cs.sv_particle_filter([0.01, 0.02], mu=-1500.0)


def test_placebo_constant_signal_is_not_significant():
    ic, p = cot.placebo_ic(np.zeros(200), np.arange(200.0))
    assert np.isnan(ic) and p == 1.0


def test_dead_bars_are_dropped_before_spread():
    import pandas as pd
    import micro_spread_report as m

    d = pd.DataFrame({"high": [11.0, 10.0, 12.0], "low": [9.0, 10.0, 10.0],
                      "close": [10.0, 10.0, 11.0], "volume": [100, 0, 100]})
    x, share = m.drop_dead_bars(d)
    assert x.loc[1, ["high", "low", "close"]].isna().all() and x.loc[0, "close"] == 10.0
    assert share == pytest.approx(1 / 3) and d.loc[1, "close"] == 10.0
