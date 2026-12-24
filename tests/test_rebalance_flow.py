import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import rebalance_flow_report as rf  # noqa: E402


def _px(end: str) -> pd.DataFrame:
    idx = pd.bdate_range("2020-01-01", end)
    rng = np.random.default_rng(1)
    return pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, 0.01, (len(idx), 2)), axis=0)),
                        index=idx, columns=["SPY", "TLT"])


def test_windows_causal_and_drop_unfinished_month():
    full = _px("2021-06-30")
    cut = full.loc[:"2021-03-15"]
    a, b = rf.windows(full, 0), rf.windows(cut, 0)
    pd.testing.assert_frame_equal(a.loc[b.index], b)
    assert b.index.max().month == 2


def test_signal_excludes_holding_window():
    px = _px("2020-06-30")
    base = rf.windows(px, 0)
    day = base.index[2]
    px2 = px.copy()
    px2.loc[day, "SPY"] *= 1.2
    moved = rf.windows(px2, 0)
    assert moved.loc[day, "d"] == base.loc[day, "d"]
    assert moved.loc[day, "y"] != base.loc[day, "y"]


def test_slope_sign_and_p():
    rng = np.random.default_rng(2)
    d = rng.normal(size=200)
    res = rf.slope(pd.DataFrame({"d": d, "y": -0.5 * d + rng.normal(size=200)}))
    assert res["slope"] < -0.3 and res["p_one_sided"] < 0.01


def test_net_effect_subtracts_round_trip_cost():
    df = pd.DataFrame({"d": [0.02, -0.01, 0.0], "y": [-0.01, 0.004, 0.5]})
    r = {"commission_rate": 0.001, "slippage_rate": 0.0005, "sec_fee_rate": 0.0}
    out = rf.net_effect(df, r)
    assert out["gross_bps"] == pytest.approx((50 + 20 + 0) / 3, abs=0.01)
    assert out["cost_bps"] == pytest.approx(20.0, abs=0.01)  # 30bps 두 달, 신호 없는 달 0
    assert out["net_bps"] == pytest.approx(out["gross_bps"] - out["cost_bps"], abs=0.01)
