import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import research_month_end_extension as m  # noqa: E402

RATES = {"commission_rate": 0.001, "sec_fee_rate": 0.0, "taf_per_share": 0.0, "slippage_rate": 0.0005}


def _series(n=70, seed=0):
    idx = pd.bdate_range("2021-01-04", periods=n)
    px = 100 * np.cumprod(1 + np.random.default_rng(seed).normal(0, 0.01, n))
    return pd.Series(px, index=idx), pd.Series(0.0001, index=idx)


def test_window_marks_last_k_sessions_of_complete_months_only():
    close, _ = _series()
    held = m.window_mask(close.index, 3)
    month = close.index.to_period("M")
    last_full = [i for i in range(len(close) - 1) if month[i + 1] != month[i]]
    assert held.sum() == 3 * len(last_full)
    for i in last_full:
        assert held[i - 2:i + 1].all() and not held[i - 3]
    assert not held[-1]  # 표본 끝 달(진짜 월말 모름)은 거래 안 함


def test_causal_future_prices_do_not_change_past_returns():
    close, rf = _series()
    a = m.simulate(close, rf, 3, r=RATES)["ret"]
    c2 = close.copy()
    c2.iloc[40:] *= 1.5
    b = m.simulate(c2, rf, 3, r=RATES)["ret"]
    assert np.allclose(a[:40], b[:40])


def test_costs_charged_once_per_round_trip():
    close, rf = _series()
    g = m.simulate(close, rf, 3, cost_mult=0.0, r=RATES)
    n = m.simulate(close, rf, 3, cost_mult=1.0, r=RATES)
    assert g["n_events"] == 3
    assert np.isclose((g["ret"] - n["ret"]).sum(), 3 * 2 * 0.0015)
