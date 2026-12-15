import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import common  # noqa: E402
import experiments  # noqa: E402
import integrity  # noqa: E402
import scheduler  # noqa: E402
import scorecard  # noqa: E402
import shadow  # noqa: E402
from safety import NY  # noqa: E402

NOW = datetime(2026, 11, 30, 11, 0, tzinfo=NY)


def state(cash, positions=None, prices=None):
    return {**common.default_state(cash), "cash_usd": cash, "positions": positions or {}, "last_prices": prices or {}}


def test_scorecard_compares_agents_rules_and_qqq_without_backfilling():
    scorecard.record("2026-11-30", 600, state(1000), state(1000))
    scorecard.record("2026-12-01", 606, state(1005), state(990))
    scorecard.record("2026-12-01", 606, state(1010), state(990))            # 같은 날은 덮어쓴다
    s = scorecard.summary()
    assert s["days"] == 1 and s["agents"]["total"] == 0.01 and s["qqq"]["total"] == 0.01 and s["rules"]["total"] == -0.01
    assert s["agents_vs_rules"] == 0.02 and "표본이 부족" in s["verdict"] and "표본 부족" in scorecard.line()
    assert len(scorecard.rows()) == 2


def test_record_skips_holidays_and_missing_close(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(scheduler, "_record_tried", 0.0)
    frame = pd.DataFrame({"close": [500.0]}, index=pd.to_datetime(["2026-11-30"]))
    assert scorecard.qqq_close("2026-11-30", lambda *a: {"QQQ": frame}) == 500.0
    assert scorecard.qqq_close("2026-12-01", lambda *a: {"QQQ": frame}) is None
    assert scorecard.record_today(datetime(2026, 11, 26, 17, 0, tzinfo=NY)) is None      # 추수감사절
    assert scheduler.daily_record(NOW.replace(hour=10)) is None
    ran = []
    assert scheduler.daily_record(NOW.replace(hour=17), run=lambda cmd, **k: ran.append(cmd[1])) == "성적표 기록" and len(ran) == 2
    assert scheduler.daily_record(NOW.replace(hour=17, minute=5), run=lambda *a, **k: ran.append(1)) is None and len(ran) == 2
    (tmp_path / "charts").mkdir()
    ts = int(datetime(2026, 12, 1, 17, 0, tzinfo=NY).timestamp())
    (tmp_path / "charts" / "QQQ.json").write_text(json.dumps({"daily": [[ts, 1, 2, 0.5, 650.99, 9]]}))
    assert scorecard.qqq_close("2026-12-01", lambda *a: {}) == 650.99


def test_rules_only_book_obeys_the_same_guards_and_costs(monkeypatch):
    monkeypatch.setattr(common, "load_state", lambda path=None: state(1000))
    market = {"regime": "BULL_TREND", "prices": {"COIN": 100.0, "HOOD": 50.0}, "earnings": {}}
    bought = shadow.enter("beast", market["prices"], NOW, candidates=["COIN", "NOPE"], market=market)
    book = shadow.load()
    assert bought == ["COIN"] and book["cash_usd"] < 1000 and book["positions"]["COIN"]["stop_loss"] < 100
    qty = book["positions"]["COIN"]["qty"]
    assert qty * (100 - book["positions"]["COIN"]["stop_loss"]) <= 5.1 and qty * 100 <= 125
    done = shadow.exits({"COIN": 80.0}, NOW, 200)
    assert done[0]["why"] == "손절" and done[0]["pnl"] < 0 and not shadow.load()["positions"]
    assert shadow.enter("beast", market["prices"], NOW, candidates=["COIN"], market=market) == []   # 손실로 판 날 재매수 금지


def test_integrity_reports_problems_without_changing_anything(tmp_path, monkeypatch):
    bad = state(-5, {"A": {"qty": 1, "avg_price": 10}})
    found = integrity.problems(bad, last_equity=100)
    assert any("음수" in x for x in found) and any("손절가가 없" in x for x in found) and any("달라졌" in x for x in found)
    assert integrity.problems(state(100), 100) == [] and bad["cash_usd"] == -5
    monkeypatch.setattr(common, "DATA", tmp_path)
    (tmp_path / "trade_log.jsonl").write_text("{}")
    folder = integrity.backup("2026-11-30", tmp_path / "backups")
    assert (folder / "trade_log.jsonl").exists()


def test_experiment_log_counts_luck():
    experiments.log("a", 20, ["x"])
    experiments.log("b", 40, [])
    s = experiments.summary()
    assert (s["runs"], s["tried"], s["passed"], s["expected_by_luck"]) == (2, 60, 1, 3.0)


def test_single_symbol_download_is_not_dropped(monkeypatch):
    import market_feed
    idx = pd.bdate_range("2026-11-02", periods=5)
    cols = pd.MultiIndex.from_product([["QQQ"], ["Open", "High", "Low", "Close", "Volume"]])
    raw = pd.DataFrame([[1.0, 2.0, 0.5, 1.5, 10.0]] * 5, index=idx, columns=cols)
    monkeypatch.setitem(sys.modules, "yfinance", type("Y", (), {"download": staticmethod(lambda *a, **k: raw)}))
    assert len(market_feed.download(["QQQ"], "1d", "5d")["QQQ"]) == 5


def test_spy_recorded_with_qqq_and_old_rows_stay_compatible(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    scorecard.record("2026-11-30", 600, state(1000), state(1000))                      # 구 행: spy 없음
    scorecard.record("2026-12-01", 606, state(1005), state(990), spy=500.123456)
    rows = scorecard.rows()
    assert "spy" not in rows[0] and rows[1]["spy"] == 500.1235
    s = scorecard.summary()
    assert "spy" not in s and s["days"] == 1                                            # 구 행이 섞이면 지어내지 않는다
    scorecard.record("2026-11-30", 600, state(1000), state(1000), spy=495)
    assert scorecard.summary()["spy"]["total"] == round(500.1235 / 495 - 1, 6)
    frame = pd.DataFrame({"close": [510.0]}, index=pd.to_datetime(["2026-11-30"]))
    asked = []
    assert scorecard.spy_close("2026-11-30", lambda syms, *a: asked.append(syms) or {"SPY": frame}) == 510.0 and asked == [["SPY"]]
    assert scorecard.spy_close("2026-12-01", lambda *a: {"SPY": frame}) is None


def test_record_today_keeps_qqq_row_when_spy_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(common, "is_paper", lambda: True)
    frame = pd.DataFrame({"close": [600.0]}, index=pd.to_datetime(["2026-11-30"]))

    def dl(syms, *a):
        if syms == ["SPY"]:
            raise RuntimeError("down")
        return {"QQQ": frame}
    row = scorecard.record_today(NOW, dl)
    assert row["qqq"] == 600.0 and "spy" not in row
