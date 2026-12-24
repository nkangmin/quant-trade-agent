"""4차 묶음 검토에서 나온 결함의 회귀 테스트."""
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import data_lake  # noqa: E402
import data_quality  # noqa: E402
import event_backtester  # noqa: E402
import order_fsm  # noqa: E402
import reconcile  # noqa: E402


def test_shutdown_backlog_not_leaked():
    assert data_lake.fred_available_at("GDPC1", "2013-07-01") >= date(2013, 11, 7)
    assert data_lake.fred_available_at("GDPC1", "2025-10-01") >= date(2026, 2, 20)


def test_unknown_blocks_lowercase_resend(tmp_path):
    with order_fsm.OrderJournal(tmp_path / "j") as j:
        j.create("a", "AAPL", "BUY", 1, 10)
        j.submit("a")
        j.mark_unknown("a")
        j.create("b", " aapl", "BUY", 1, 10)
        with pytest.raises(order_fsm.IllegalTransition):
            j.submit("b")


def test_reconcile_ignore_is_explicit():
    ledger = {"cash_usd": 1, "positions": {}}
    broker = {"cash_usd": 1, "positions": {"XYZ": {"qty": 2}}}
    assert not reconcile.reconcile(ledger, broker)["ok"]
    assert reconcile.reconcile(ledger, broker, ignore_symbols=("xyz",))["ok"]


def test_full_weight_no_negative_cash_no_churn():
    bars = pd.DataFrame(100.0, index=pd.date_range("2024-01-01", periods=5),
                        columns=["open", "high", "low", "close"])
    out = event_backtester.run(bars, pd.Series(1.0, index=bars.index))
    assert len(out["trades"]) == 1 and out["weights"].max() <= 1 + 1e-12


def test_outlier_does_not_reset_stale():
    df = pd.DataFrame({"date": pd.date_range("2024-01-01", periods=6),
                       "close": [100, 100, 100, 100, 500, 100]})
    good, bad = data_quality.quarantine(df, stale_run=4)
    assert list(bad["reason"]) == ["stale", "extreme_jump", "stale"]


def test_shutdown_release_order_is_monotonic():
    days = pd.date_range("2025-09-01", "2026-06-30", freq="7D")
    out = [data_lake.fred_available_at("ICSA", d.date().isoformat()) for d in days]
    assert out == sorted(out)


def test_non_str_ticker_and_disk_error_and_str_ignore(tmp_path, monkeypatch):
    import errno
    with order_fsm.OrderJournal(tmp_path / "j") as j:
        with pytest.raises(ValueError):
            j.create("a", None, "BUY", 1, 10)
        if hasattr(order_fsm.fcntl, "F_FULLFSYNC"):
            def eio(*_):
                raise OSError(errno.EIO, "disk")
            monkeypatch.setattr(order_fsm.fcntl, "fcntl", eio)
            with pytest.raises(OSError):
                j.create("b", "AAPL", "BUY", 1, 10)
    empty = {"cash_usd": 1, "positions": {}}
    with pytest.raises(TypeError):
        reconcile.reconcile(empty, empty, ignore_symbols="XYZ")


def test_stale_counts_pending_rows_after_jump():
    df = pd.DataFrame({"date": pd.date_range("2024-01-01", periods=7),
                       "close": [100, 200, 200, 200, 200, 200, 200]})
    _, bad = data_quality.quarantine(df, stale_run=4)
    assert list(bad["reason"])[-3:] == ["stale"] * 3
