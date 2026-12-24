"""V12 M3.5: 낙폭 쿠션(줄이기만)·진단 값·검토 경보 연결."""
import json

import numpy as np
import pytest

import falsification_watchdog as wd
import portfolio_constructor as pc
import trade_journal as tj
from test_portfolio_constructor_tca_v5 import NOW, stamp, total, world, write


@pytest.fixture(autouse=True)
def _tmp_journal(tmp_path, monkeypatch):
    monkeypatch.setattr(tj, "log_path", lambda: tmp_path / "trade_log.jsonl")


def set_peak(d, peak):
    path = d / "portfolio_state.json"
    state = json.loads(path.read_text())
    state["peak_equity"] = peak
    write(path, state)


def weights(out):
    return {r["symbol"]: r["target_weight"] for r in out["rows"]}


@pytest.mark.parametrize("equity,expected", [(100, 1), (90, 1), (85, 0), (50, 0)])
def test_cushion_boundaries(equity, expected):
    assert pc._drawdown_scale(100, equity)["multiplier"] == pytest.approx(expected, abs=1e-9)


def test_cushion_range_monotonic_and_bad_input():
    m = [pc._drawdown_scale(100, e)["multiplier"] for e in np.linspace(120, 1, 200)]
    assert all(0 <= x <= 1 for x in m) and m == sorted(m, reverse=True)
    assert 0 < pc._drawdown_scale(100, 87)["multiplier"] < 1
    for peak, eq in [(None, 100), (float("nan"), 100), (100, float("nan")), (float("inf"), 100), (0, 100)]:
        assert pc._drawdown_scale(peak, eq) == {"available": False, "multiplier": 1.0, "drawdown": None}


def test_build_only_shrinks(tmp_path, monkeypatch):
    world(tmp_path)
    set_peak(tmp_path, 100_000)
    flat = pc.build(tmp_path, NOW)
    with monkeypatch.context() as m:        # 낙폭 정보 없음
        m.setattr(pc, "_drawdown_scale", lambda p, e, f=pc._drawdown_scale: f(None, e))
        none = pc.build(tmp_path, NOW)
    assert none["diagnostics"]["drawdown_cushion"]["available"] is False
    assert (flat["rows"], flat["cash_weight"], flat["notes"]) == (none["rows"], none["cash_weight"], none["notes"])
    # MDD 차단·손실 예산과 분리해 쿠션만 본다
    monkeypatch.setattr(pc, "_drawdown_scale", lambda p, e: {"available": True, "multiplier": 0.01, "drawdown": 0.149})
    cut = weights(pc.build(tmp_path, NOW))
    assert all(cut.get(s, 0) <= w for s, w in weights(flat).items())
    assert sum(v for s, v in cut.items() if s != "GLD") <= 0.008 + 1e-9 < total(flat)


def test_build_at_floor_has_no_risk(tmp_path):
    world(tmp_path)
    set_peak(tmp_path, 100_000 / 0.85)
    out = pc.build(tmp_path, NOW)
    assert set(weights(out)) <= {"GLD"} and out["diagnostics"]["drawdown_cushion"]["multiplier"] == pytest.approx(0)


def test_diagnostics_values_and_missing(tmp_path):
    world(tmp_path)
    diag = pc.build(tmp_path, NOW)["diagnostics"]
    assert "errors" not in diag
    assert all(v is None for v in diag["jump_ratio"].values())          # m5 없음
    assert all(v > 0 for v in diag["conformal_width"].values())
    for row in diag["tail_dependence"].values():
        assert all(0 <= x["lambda_L"] <= 1 for x in row.values())

    bad = np.full(100, np.nan)
    assert pc._conformal_width(bad) is None and pc._conformal_width(np.ones(5)) is None
    assert pc._tail_dependence(np.column_stack([bad, bad]), ["A", "B"], [0, 1]) == {}


def test_jump_ratio(tmp_path):
    end = int(NOW.timestamp())

    def bars(px):
        write(tmp_path / "charts" / "X.json", {"m5": [[end - 300 * (len(px) - i), p, p, p, p, 1]
                                                      for i, p in enumerate(px)]})
        return pc._jump_ratio("X", tmp_path, NOW)

    px = 100 * np.cumprod(1 + np.random.default_rng(0).normal(0, 0.001, 60))
    px[30:] *= 1.05
    assert 0.5 < bars(px.tolist()) <= 1
    assert bars(px[:10].tolist()) is None
    assert bars([*px[:-1].tolist(), float("nan")]) is None


DIAG = {"tail_dependence": {"AAPL": {"clayton": {"lambda_L": 0.8, "with": "MSFT"}}},
        "jump_ratio": {"AAPL": 0.6}, "conformal_width": {"AAPL": float("nan")}}
STATE = {"positions": {s: {"qty": 1, "avg_price": 100, "falsification_rule": {"price_below": 50}}
                       for s in ("AAPL", "MSFT")}}


def test_watchdog_diagnostics_alert_only():
    prices = {"AAPL": 100, "MSFT": 100}
    base = wd.evaluate(STATE, prices, now=NOW)
    out = wd.evaluate(STATE, prices, now=NOW, diagnostics=DIAG)
    assert out["exits"] == base["exits"] == {} and base["alerts"] == []
    [a] = out["alerts"]
    assert (a["symbol"], a["kind"], a["action"]) == ("AAPL", "diagnostic", "alert_only")
    assert "MSFT" in a["reason"] and "점프" in a["reason"] and "컨포멀" not in a["reason"]
    assert wd.evaluate(STATE, prices, now=NOW, diagnostics={"jump_ratio": None, "tail_dependence": 3})["exits"] == {}


@pytest.mark.parametrize("age,count", [(0, 1), (2, 0)])
def test_watchdog_run_reads_fresh_only(tmp_path, monkeypatch, age, count):
    from datetime import timedelta

    import common
    monkeypatch.setattr(common, "DATA", tmp_path)
    write(tmp_path / "portfolio_opt.json", {"ts": stamp(NOW - timedelta(days=age)), "diagnostics": DIAG})
    seen = []
    monkeypatch.setattr(wd, "record", seen.extend)
    assert wd.run(STATE, {"AAPL": 100, "MSFT": 100}, NOW) == {}
    assert len([a for a in seen if a["kind"] == "diagnostic"]) == count
