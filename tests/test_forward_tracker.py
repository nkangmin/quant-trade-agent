"""forward_tracker: 합성 자료와 tmp_path 만 사용(네트워크 없음)."""
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import forward_tracker as ft  # noqa: E402
from safety import NY  # noqa: E402

DAYS = pd.bdate_range(end="2026-12-31", periods=420)


def loader(name, kind, upto="2026-12-31"):
    rng = np.random.default_rng(sum(map(ord, name)))
    base = 4.0 if name == "IRX" else 100.0
    px = base * np.cumprod(1 + rng.normal(0.0005, 0.001 if name == "IRX" else 0.008, len(DAYS)))
    df = pd.DataFrame({"close": px}, index=DAYS)
    return df[df.index <= upto], datetime(2027, 1, 1, tzinfo=NY)


def at(day):
    return datetime.fromisoformat(f"{day}T18:00").replace(tzinfo=NY)


def rec(path, day, **kw):
    return ft.record(path, at(day), kw.pop("loader", loader), v5=kw.pop("v5", path.parent / "no.json"))


def test_chain_idempotent_lag_and_no_backfill(tmp_path):
    p = tmp_path / "l.jsonl"
    for d in ("2026-12-21", "2026-12-22", "2026-12-23"):
        rec(p, d)
    assert "이미" in rec(p, "2026-12-23") and len(ft.verify(p)) == 3
    with pytest.raises(ft.Refused):
        rec(p, "2026-12-22")
    a, b, c = ft.verify(p)
    assert not any(a["h0014"]["held"]) and not any(b["h0014"]["held"])          # i+2 전에는 수익 없음
    assert c["h0014"]["held"] == a["h0014"]["target"] and c["h0014"]["fill"]["date"] == "2026-12-22"
    assert a["h0014"]["net"] == pytest.approx(a["tbill"])
    assert ft.scoreboard([a, b, c])["status"] == "표본부족"


def test_stale_and_prestart_refused(tmp_path):
    p = tmp_path / "l.jsonl"
    with pytest.raises(ft.Refused, match="지연"):
        rec(p, "2026-12-22", loader=lambda n, k: loader(n, k, "2026-12-21"))
    with pytest.raises(ft.Refused, match="지연"):                               # 마감 전에 받은 파일
        rec(p, "2026-12-22", loader=lambda n, k: (loader(n, k)[0], datetime(2026, 12, 22, 12, tzinfo=NY)))
    with pytest.raises(ft.Refused, match="시작일"):
        rec(p, "2026-12-18")
    assert not p.exists()


@pytest.mark.parametrize("damage", [
    lambda t: t.replace('"missed_days": 0', '"missed_days": 9', 1),
    lambda t: t[:-5],
    lambda t: t.splitlines(True)[0],          # 꼬리 잘림
    lambda t: t.splitlines(True)[1],          # 앞 줄 삭제
    lambda t: "",
])
def test_broken_chain_stops(tmp_path, damage):
    p = tmp_path / "l.jsonl"
    rec(p, "2026-12-21")
    rec(p, "2026-12-22")
    p.write_text(damage(p.read_text()))
    bad = p.read_text()
    with pytest.raises(ft.LedgerError):
        rec(p, "2026-12-23")
    assert p.read_text() == bad
    p.unlink()
    with pytest.raises(ft.LedgerError):        # 삭제해도 새 장부를 만들지 않는다
        rec(p, "2026-12-23")


def test_v5_weights_and_scoreboard_statuses(tmp_path):
    v5 = tmp_path / "v5.json"
    v5.write_text(json.dumps({"hypotheses": {"H0020": {"latest_weights": {"SPY": 0.1}}}}))
    p = tmp_path / "l.jsonl"
    rec(p, "2026-12-21", v5=v5)
    r = ft.verify(p)[0]
    assert r["v5"]["latest_weights"] == {"/hypotheses/H0020": {"SPY": 0.1}}
    row = lambda net: {"missed_days": 0, "tbill": 0.0001, "spy": 0, "qqq": 0, "proxy": {"net": 0},  # noqa: E731
                       "h0014": {"net": net, "loss_estimate": None, "margin_estimate": None},
                       "flags": {"daily_loss": False, "margin_60": False, "mdd_15": False}}
    good = [row(0.006 if i % 2 else -0.004) for i in range(60)]
    assert ft.scoreboard(good)["status"] == "통과 후보"
    assert ft.scoreboard(good[:30])["status"] == "계속 관찰"
    assert ft.scoreboard(good[:-1] + [row(-0.031)])["status"] == "실패"


def test_gap_days_match_continuous(tmp_path):
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    for d in ("2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-28"):
        rec(a, d)
    for d in ("2026-12-21", "2026-12-22", "2026-12-28"):
        rec(b, d)
    x, y = ft.verify(a), ft.verify(b)
    for book in ("h0014", "proxy"):
        cont = np.prod([1 + r[book]["net"] for r in x]) - 1
        assert np.prod([1 + r[book]["net"] for r in y]) - 1 == pytest.approx(cont, abs=1e-12)
        assert y[-1][book]["held_after"] == pytest.approx(x[-1][book]["held_after"])
    assert y[-1]["missed_days"] >= 2 and len(y[-1]["h0014"]["daily"]) == y[-1]["missed_days"] + 1
    h = x[-1]["h0014"]                                                          # 비중 drift 는 순수익 기준
    k = DAYS.get_loc(pd.Timestamp("2026-12-28"))
    R = np.array([loader(n, "")[0]["close"].iloc[k] / loader(n, "")[0]["close"].iloc[k - 1] - 1 for n in ft.FUT])
    assert h["held_after"] == pytest.approx(np.array(h["held"]) * (1 + R) / (1 + h["daily"][-1]))


@pytest.mark.parametrize("gone", [(".head",), (".jsonl", ".head")])
def test_deleted_files_detected(tmp_path, gone):
    p = tmp_path / "l.jsonl"
    rec(p, "2026-12-21")
    for s in gone:
        p.with_suffix(s).unlink()
    with pytest.raises(ft.LedgerError):
        rec(p, "2026-12-22")


def test_tracker_change_gzip_error_and_shared_lock(tmp_path, monkeypatch):
    p = tmp_path / "l.jsonl"

    def broken(n, k):
        raise EOFError

    with pytest.raises(ft.Refused, match="EOFError"):
        rec(p, "2026-12-21", loader=broken)
    rec(p, "2026-12-21")
    modes, real = [], ft.fcntl.flock
    monkeypatch.setattr(ft.fcntl, "flock", lambda f, m: (modes.append(m), real(f, m)))
    ft.verify(p)
    assert modes == [ft.fcntl.LOCK_SH]
    other = tmp_path / "tracker.py"
    other.write_text("changed")
    monkeypatch.setattr(ft, "__file__", str(other))
    with pytest.raises(ft.LedgerError, match="바뀜"):
        rec(p, "2026-12-22")


def test_scheduler_fetches_before_record_and_retries_next_morning(tmp_path, monkeypatch):
    import scheduler
    order = []
    monkeypatch.setattr(ft, "record", lambda path, now: order.append("record") or "ok")

    def run(cmd, **kw):
        order.append(cmd[-2:])
        assert kw["timeout"] and kw["check"]
        raise OSError("offline")                                                # 실패해도 기록은 시도

    for when, n in (("2026-12-22T12:00", 0), ("2026-12-23T08:00", 2), ("2026-12-25T12:00", 2)):
        order.clear()
        monkeypatch.setattr(scheduler, "_forward_tried", 0.0)
        scheduler._forward(datetime.fromisoformat(when).replace(tzinfo=NY), run=run, ledger=tmp_path / "l.jsonl")
        assert len(order) == n
    assert order == [["fetch", "--refresh"], "record"]


def test_doctor_reports_lag(tmp_path):
    import doctor_v3
    p = tmp_path / "l.jsonl"
    rec(p, "2026-12-21")
    assert doctor_v3.check_forward_chain(p, at("2026-12-21"))[0] == doctor_v3.PASS
    assert doctor_v3.check_forward_chain(p, at("2026-12-22"))[0] == doctor_v3.WARN
    assert doctor_v3.check_forward_chain(p, at("2026-12-29"))[0] == doctor_v3.ACTION


def test_first_record_crash_before_head_recovers(tmp_path):
    p = tmp_path / "l.jsonl"
    rec(p, "2026-12-21")
    p.with_suffix(".head").unlink()
    p.with_suffix(".started").unlink()
    rec(p, "2026-12-22")
    assert len(ft.verify(p)) == 2 and p.with_suffix(".head").exists()


def test_changed_tracker_and_missing_pending_date_refused(tmp_path):
    p = tmp_path / "l.jsonl"
    rec(p, "2026-12-21")
    row = json.loads(p.read_text())
    day = row["h0014"]["pending"][0]["date"] if row["h0014"]["pending"] else None
    if day:
        def gone(n, k):
            df, got = loader(n, k)
            return df[df.index != day], got
        with pytest.raises((ft.Refused, ft.LedgerError)):
            rec(p, "2026-12-24", loader=gone)
    row["tracker_sha256"] = "x"
    row["hash"] = ft._hash(row)
    p.write_text(json.dumps(row) + "\n")
    p.with_suffix(".head").write_text(f"1 {row['hash']}")
    with pytest.raises(ft.LedgerError, match="바뀜"):
        rec(p, "2026-12-22")


def test_gaps_reports_missing_trading_day_only():
    import pandas as pd
    import forward_tracker as ft
    cal = pd.to_datetime(["2026-12-18", "2026-12-21", "2026-12-23"])  # 19·20 주말, 22 결측
    assert ft._gaps(cal) == ["2026-12-22"]
