import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import treasury_auction_lab as lab  # noqa: E402

D = pd.bdate_range("2020-01-01", periods=60)
NOFEE = {"commission_rate": 0.0, "sec_fee_rate": 0.0, "slippage_rate": 0.0}


def auc(*pairs):
    return pd.DataFrame([{"auction": D[a], "announce": D[n]} for a, n in pairs])


def row(**kw):
    return {"original_security_term": "10-Year", "security_type": "Note", "announcemt_date": "2020-01-02",
            "auction_date": "2020-01-08", "inflation_index_security": "No", "floating_rate": "No", **kw}


def test_clean_filters_tips_other_terms_and_bad_announce():
    rows = [row(), row(inflation_index_security="Yes"), row(original_security_term="7-Year"),
            row(announcemt_date="null"), row(announcemt_date="2020-01-09")]
    assert len(lab.clean(rows)) == 1


def test_signal_timing_one_cluster_per_month():
    ev = lab.events(D, auc((8, 2), (9, 2)))
    assert ev == [{"a": 8, "b": 9, "pre_start": 3}]
    close = pd.Series(np.linspace(100, 110, 60), index=D)
    sim = lab.simulate(close, pd.Series(0.0, index=D), ev, r=NOFEE)
    assert np.flatnonzero(sim["held"]).tolist() == [10, 11, 12, 13, 14]


def test_pre_window_never_starts_before_announcement():
    assert lab.events(D, auc((8, 6)))[0]["pre_start"] == 6
    assert lab.events(D, auc((8, 8))) == []


def test_future_prices_do_not_change_past_returns_and_costs_placed():
    close = pd.Series(np.linspace(100, 110, 60), index=D)
    rf = pd.Series(0.0, index=D)
    ev = lab.events(D, auc((8, 2)))
    base = lab.simulate(close, rf, ev, r={**NOFEE, "commission_rate": 0.001})["ret"]
    bumped = close.copy()
    bumped.iloc[12:] *= 1.5
    assert np.allclose(lab.simulate(bumped, rf, ev, r={**NOFEE, "commission_rate": 0.001})["ret"][:12], base[:12])
    assert base[8] == -0.001 and base[7] == 0
    assert np.isclose(base[13], close.iloc[13] / close.iloc[12] - 1 - 0.001)


def test_incomplete_or_offcalendar_events_dropped():
    assert lab.events(D, auc((57, 50))) == []
    off = pd.DataFrame([{"auction": pd.Timestamp("2020-01-11"), "announce": D[0]}])
    assert lab.events(D, off) == []


def test_fetch_uses_cache(tmp_path):
    calls = []
    p = tmp_path / "a.json"
    for _ in range(2):
        assert lab.fetch_auctions(p, lambda: calls.append(1) or [row()]) == [row()]
    assert calls == [1]
