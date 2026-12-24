import numpy as np
import pandas as pd
import pytest

import fetch_market_data
from lob_real_eval import bin_book, evaluate


def _events(n=2000, seed=0):
    rng = np.random.default_rng(seed)
    mid = 100 + np.cumsum(rng.choice([-0.1, 0, 0.1], n))
    d = {"local_timestamp": np.cumsum(rng.integers(1, 700_000, n))}
    for i in range(5):
        d[f"bids[{i}].price"], d[f"asks[{i}].price"] = mid - 0.1 * (i + 1), mid + 0.1 * (i + 1)
        d[f"bids[{i}].amount"], d[f"asks[{i}].amount"] = rng.uniform(1, 9, n), rng.uniform(1, 9, n)
    return pd.DataFrame(d)


def test_bins_are_causal():
    df = _events()
    X, mid = bin_book(df)
    sec = df["local_timestamp"] // 1_000_000
    Xc, midc = bin_book(df[sec <= sec.iloc[1200]])
    np.testing.assert_allclose(Xc, X[:len(Xc)])
    np.testing.assert_allclose(midc, mid[:len(midc)])


@pytest.mark.parametrize("day,symbol", [("2026-09-02", "BTCUSDT"), ("2026-09-01", "../x")])
def test_sample_rejects_bad_input(day, symbol):
    with pytest.raises(ValueError):
        fetch_market_data.fetch_lob_sample(day, symbol)


def test_latency_removes_one_step_leak():
    """다음 1초만 미리 아는 특징은 1초 지연 체결에서 우위가 사라져야 한다."""
    step = np.random.default_rng(1).normal(0, 0.01, 4000)
    mid = 100 + np.cumsum(step)
    X = np.append(np.diff(mid), 0.0)[:, None]
    assert evaluate(X, mid, 1, 0)["r2_oos"] > 0.9
    assert abs(evaluate(X, mid, 1, 1)["gross_bps_all"]) < 0.1
