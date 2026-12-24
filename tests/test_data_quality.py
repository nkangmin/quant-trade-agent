import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import data_quality as dq  # noqa: E402


def frame(closes, dates=None):
    return pd.DataFrame({"date": dates or pd.bdate_range("2024-01-01", periods=len(closes)), "close": closes})


def test_quarantine_reasons_and_original_untouched():
    df = frame([10, -1, 0, 11, 11, 10.5, 100, 11],
               ["2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04", "2024-01-04",
                "2024-01-02", "2024-01-05", "2024-01-08"])
    before = df.copy()
    good, bad = dq.quarantine(df)
    pd.testing.assert_frame_equal(df, before)
    assert list(good.close) == [10, 11, 11]
    assert list(bad.reason) == ["non_positive", "non_positive", "duplicate_date", "non_monotonic", "extreme_jump"]


def test_stale_level_shift_and_causality():
    df = frame([10, 10, 10, 10, 40, 41, 42, 43])
    good, bad = dq.quarantine(df, stale_run=3)
    assert list(bad.reason) == ["stale", "stale", "extreme_jump", "extreme_jump"]
    assert list(good.close) == [10, 10, 42, 43]
    for n in range(1, len(df) + 1):  # 뒤를 잘라도 앞 판정은 같다
        g, _ = dq.quarantine(df.iloc[:n], stale_run=3)
        assert list(g.index) == [i for i in good.index if i < n]


def test_delisting_stress():
    s = pd.Series([10.0, 20.0, 30.0], index=pd.bdate_range("2024-01-01", periods=3))
    out = dq.delisting_stress(s, delisted_on="2024-01-02")
    assert list(out) == [10.0, 20.0, 14.0] and len(s) == 3
    assert dq.delisting_stress(s, shock=-0.55).iloc[-1] == pytest.approx(13.5)
    with pytest.raises(ValueError):
        dq.delisting_stress(s, shock=0.3)


def test_lake_report_flags_bad_series(tmp_path):
    from datetime import date, timedelta

    from scripts import data_lake, data_quality

    lag = lambda d: date.fromisoformat(d) + timedelta(days=1)
    data_lake.save_series("ok", [("2020-01-01", 1.0), ("2020-01-02", -2.0)], lag, source="t",
                          revision_bias=False, root=tmp_path)
    leak = lambda d: date.fromisoformat(d) - timedelta(days=1)
    data_lake.save_series("leak", [("2020-01-01", 1.0), ("2020-01-01", 2.0)], leak, source="t",
                          revision_bias=False, root=tmp_path)
    r = data_quality.lake_report(tmp_path)
    assert r["ok"]["errors"] == []
    assert {"duplicate_date=1", "available_before_date=2"} <= set(r["leak"]["errors"])
    data_lake.save_series("same", [("2020-01-02", 1.0)], date.fromisoformat, source="t",
                          revision_bias=False, root=tmp_path)
    assert data_quality.lake_report(tmp_path)["same"]["errors"] == ["available_before_date=1"]
    (tmp_path / data_lake.manifest(tmp_path)["ok"]["file"]).write_text("x")
    assert data_quality.lake_report(tmp_path)["ok"]["errors"] == ["load: ValueError"]
