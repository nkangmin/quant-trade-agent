import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import event_backtester as eb  # noqa: E402
import order_fsm as f  # noqa: E402


def bars(opens):
    return pd.DataFrame({k: opens for k in ("open", "high", "low", "close")},
                        index=pd.bdate_range("2024-01-01", periods=len(opens)), dtype=float)


def test_series_target_index_mismatch_rejected():
    b = bars([100.0, 101, 102])
    t = pd.Series([1.0, 0, 1], index=b.index)
    eb.run(b, t)
    for bad in (t.shift(1, freq="B"), t.iloc[::-1]):
        with pytest.raises(ValueError):
            eb.run(b, bad)


def test_gap_stop_on_exit_bar_does_not_lock():
    r = eb.run(bars([100.0, 100, 90, 100, 100]), [1, 0, 1, 1, 1], stop_pct=0.05)
    assert [t["reason"] for t in r["trades"]][:3] == ["target", "stop_gap", "target"]
    assert r["weights"].iloc[3] > 0.9


def sent(j):
    j.create("a", "AAA", "BUY", 10, "100")
    j.submit("a")


def test_late_fill_after_reject_is_recorded(tmp_path):
    with f.OrderJournal(tmp_path / "j") as j:
        sent(j)
        j.mark_unknown("a")
        j.reject("a", evidence="브로커 조회: 접수 없음")
        o = j.apply_fill("a", "x", 4, "100")
        assert (o.state, o.filled_qty) == (f.UNKNOWN, 4)  # 거부로 알았어도 살아 있을 수 있다
    with f.OrderJournal(tmp_path / "j") as j:
        assert j.get("a").filled_qty == 4


def test_ack_after_unknown_keeps_partial(tmp_path):
    with f.OrderJournal(tmp_path / "j") as j:
        sent(j)
        j.apply_fill("a", "x", 4, "100")
        j.mark_unknown("a")
        assert j.ack("a", "B1").state == f.PARTIAL


def test_late_ack_after_reject_records_id(tmp_path):
    with f.OrderJournal(tmp_path / "j") as j:
        sent(j)
        j.mark_unknown("a")
        j.reject("a", evidence="브로커 조회: 접수 없음")
        j.apply_fill("a", "x", 4, "100")
        o = j.ack("a", "B1")
        assert (o.state, o.broker_order_id) == (f.PARTIAL, "B1")
