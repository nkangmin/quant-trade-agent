import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import insights  # noqa: E402
import intraday  # noqa: E402
import loss_guard  # noqa: E402
import session  # noqa: E402
from safety import NY  # noqa: E402

NOW = datetime(2026, 11, 30, 10, 30, tzinfo=NY)


def day(rows, date="2026-11-30"):
    idx = pd.date_range(f"{date} 09:30", periods=len(rows), freq="5min", tz="America/New_York")
    return pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"], index=idx)


def test_opening_range_breakout_and_conservative_outcome():
    g = day([[100, 101, 99.5, 100.8, 900], [100.8, 100.9, 100.2, 100.5, 100], [100.5, 101.8, 100.4, 101.6, 300],
             [101.6, 103, 98, 102, 200]])
    i, stop, target = intraday.signal("ORB5", g, {"atr": 4.0, "rvol": 3, "gap": 0})
    assert i == 2 and stop < 101.6 and target is None
    assert intraday.outcome(g, i, stop, 102.5, 0.003) < 0                   # 같은 봉에 손절·목표가 닿으면 손절
    red = day([[101, 101.2, 99, 99.5, 900]] + [[99.5, 105, 99, 104, 100]] * 4)
    assert intraday.signal("ORB5", red, {"atr": 4.0}) is None                # 첫 봉이 음봉이면 사지 않는다


def snap(**over):
    base = {"ts": NOW.timestamp() - 60, "index_up": True, "symbols": {"AAA": {"date": "2026-11-30", "in_play": True, "above_vwap": True}}}
    return {**base, **over}


def buy(t="AAA", qty=1, px=100.0, stop=99.0):
    return [{"ticker": t, "side": "BUY", "qty": qty, "limit_price": px, "stop_loss": stop}]


STATE = {"cash_usd": 1000, "positions": {}, "last_prices": {}}


def check(orders=None, s=None, rows=(), now=NOW):
    return loss_guard.day_trade_violations(orders or buy(), STATE, snap() if s is None else s, list(rows), now)


def test_day_trade_gate_allows_only_when_everything_lines_up(monkeypatch):
    monkeypatch.setenv("PAPER_TRADING", "True")
    assert check() == []
    assert any("거래가 몰린" in v for v in check(buy("ZZZ")))
    assert any("VWAP" in v for v in check(s=snap(index_up=False)))
    assert any("09:35" in v for v in check(now=NOW.replace(hour=15, minute=30)))
    assert any("분봉 자료" in v for v in check(s={})) and any("20분" in v for v in check(s=snap(ts=NOW.timestamp() - 3600)))
    assert any("0.5%" in v for v in check(buy(qty=10, px=100, stop=99)))     # $10 위험 > $5
    bought = [{"ticker": "X", "side": "BUY", "status": "체결", "book": "모의"}] * 5
    assert any("5번 한도" in v for v in check(rows=bought))
    assert check([{"ticker": "AAA", "side": "SELL"}], s={}) == []            # 파는 것은 언제나 가능


def test_snapshot_marks_only_busy_symbols():
    def hist(first_volume_today):
        frames = [day([[10, 10.2, 9.9, 10.1, 100]] * 4, f"2026-11-{d:02d}") for d in range(18, 26)]
        frames.append(day([[10, 10.3, 10, 10.2, first_volume_today]] + [[10.2, 10.6, 10.1, 10.5, 100]] * 3))
        return pd.concat(frames)
    s = intraday.snapshot({"HOT": hist(500), "COLD": hist(100), "QQQ": hist(100)}, now=1.0)
    assert s["symbols"]["HOT"]["in_play"] and not s["symbols"]["COLD"]["in_play"] and s["index_up"] is True


def test_scan_runs_in_background_once(monkeypatch):
    monkeypatch.setattr(session, "_scan", None)
    running = type("P", (), {"poll": lambda self: None})
    assert session.scan_in_background(popen=lambda *a, **k: running())
    assert not session.scan_in_background(popen=lambda *a, **k: running())


def test_site_shows_costs_before_and_after(tmp_path):
    (tmp_path / "intraday_report.md").write_text("지수: NQ=F\n")
    (tmp_path / "backtest_intraday.json").write_text(json.dumps({"days": 60, "passed": [], "stats": {
        "ORB5|전체|비용전|앞": {"n": 5, "avg_pct": 0.08}, "ORB5|전체|순|앞": {"n": 5, "avg_pct": -0.2}}}))
    d = insights.intraday_summary(tmp_path)
    assert d["report"] == ["지수: NQ=F"] and d["rows"][0]["gross"][0] == 0.08 and d["rows"][0]["net"][0] == -0.2
