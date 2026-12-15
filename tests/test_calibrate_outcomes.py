import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import calibrate_outcomes as co  # noqa: E402
import common  # noqa: E402
import model_calibration  # noqa: E402
import telemetry  # noqa: E402
import usage_board as ub  # noqa: E402

D0 = 1_780_000_000 - 1_780_000_000 % 86400


def _setup(tmp_path, monkeypatch, closes, beliefs):
    monkeypatch.setattr(common, "DATA", tmp_path)
    (tmp_path / "charts").mkdir()
    (tmp_path / "charts" / "AAA.json").write_text(json.dumps(
        {"daily": [[D0 + i * 86400, c, c, c, c, 1] for i, c in enumerate(closes)]}))
    (tmp_path / "anip_bus").mkdir()
    rows = [{"ts": b["ts_utc"], "symbol": "AAA", "beliefs": [b]} for b in beliefs]
    (tmp_path / "anip_bus" / "history.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def _b(day, fam="claude", h=2, p=0.7, agent="a"):
    ts = datetime.fromtimestamp(D0 + day * 86400 + 3600 * 15, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"model_family": fam, "agent_id": agent, "ts_utc": ts, "horizon_bars": h, "p_up": p, "expected_return_bps": 50}


NOW = datetime.fromtimestamp(D0 + 100 * 86400, timezone.utc)


def test_y_definition_and_per_family(tmp_path, monkeypatch):
    # 믿음 day2 -> 시작=day1 종가 101, 끝=day3 종가
    _setup(tmp_path, monkeypatch, [100, 101, 102, 103, 100, 99],
           [_b(2, "claude", p=0.8), _b(2, "gemini", p=0.8, agent="g"), _b(1, "quant_core", p=0.2, agent="q")])
    r = co.run(now=NOW, data_dir=tmp_path)
    assert r["evaluated"] == 3
    assert r["families"]["claude"]["brier"] == round(0.04, 5)       # day1 101 -> day3 103 상승(y=1)
    assert r["families"]["quant_core"]["n"] == 1 and r["families"]["quant_core"]["brier"] == 0.64  # day0 100 -> day2 102 상승
    j = json.loads((tmp_path / "model_calibration.json").read_text())
    assert set(j) == {"claude", "gemini", "quant_core"} and j["claude"][0][1] == 1
    assert (tmp_path / "calibration_report.json").exists()


def test_down_gives_y0(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, [100, 101, 102, 100, 99], [_b(3, h=1, p=0.9)])
    r = co.run(now=NOW, data_dir=tmp_path)           # 시작=day2 102, 끝=day3 100? 믿음 day3 -> 시작=day2, 끝=day3
    assert r["families"]["claude"]["brier"] == 0.81


def test_unelapsed_and_missing_skipped_and_no_double_count(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, [100, 101, 102], [_b(2, h=5), _b(1, h=1)])
    r = co.run(now=NOW, data_dir=tmp_path)
    assert r["evaluated"] == 1 and r["skipped"] == 1               # h=5 는 끝 봉이 없다
    again = co.run(now=NOW, data_dir=tmp_path)
    assert again["evaluated"] == 0
    assert len(json.loads((tmp_path / "model_calibration.json").read_text())["claude"]) == 1


def test_future_belief_and_missing_chart_skipped(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, [100, 101, 102, 103], [_b(1, h=1)])
    early = datetime.fromtimestamp(D0, timezone.utc)
    assert co.run(now=early, data_dir=tmp_path)["evaluated"] == 0
    (tmp_path / "charts" / "AAA.json").unlink()
    (tmp_path / "calibration_state.json").unlink(missing_ok=True)
    assert co.run(now=NOW, data_dir=tmp_path)["evaluated"] == 0


def test_empty_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    assert co.run(now=NOW, data_dir=tmp_path)["evaluated"] == 0
    assert model_calibration.path().exists() is False


def test_telemetry_refresh_empty_and_one_line_per_day(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    d = telemetry.refresh(today="2026-12-01")
    for k in ("regime_posterior", "jsd_mean", "jsd_by_symbol", "rmt", "hypotheses", "model_scores", "llm_usage",
              "vetoes_today", "vix", "permutation_entropy", "transfer_entropy"):
        assert k in d
    telemetry.refresh(today="2026-12-01")
    telemetry.refresh(today="2026-12-02")
    lines = (tmp_path / "telemetry_history.jsonl").read_text().splitlines()
    assert [json.loads(x)["date"] for x in lines] == ["2026-12-01", "2026-12-02"]


def test_telemetry_with_charts_and_vix(tmp_path, monkeypatch):
    import random
    monkeypatch.setattr(common, "DATA", tmp_path)
    (tmp_path / "charts").mkdir()
    rnd = random.Random(1)
    for s in ("QQQ", "AAA", "BBB"):
        c, rows = 100.0, []
        for i in range(120):
            c *= 1 + rnd.gauss(0, 0.01)
            rows.append([D0 + i * 86400, c, c, c, c, 1])
        (tmp_path / "charts" / f"{s}.json").write_text(json.dumps({"daily": rows}))
    (tmp_path / "free_data.json").write_text(json.dumps({"vix": {"close": 20.5, "avg20": 19, "percentile_1y": 0.5}}))
    d = telemetry.refresh(today="2026-12-01")
    assert d["vix"]["close"] == 20.5 and d["permutation_entropy"] is not None
    assert d["rmt"]["effective_rank"] is not None
    assert abs(sum(d["regime_posterior"].values()) - 1) < 1e-3


def test_vetoes_merge_dedupe(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    import trade_journal
    t = datetime(2026, 12, 1, 15, tzinfo=timezone.utc)
    trade_journal.record({"symbol": "X", "side": "BUY", "status": "VETO", "reason": "손절 없음"}, now=t)
    trade_journal.record({"symbol": "Y", "side": "BUY", "status": "거부", "reason": "손절 없음"}, now=t)
    trade_journal.record({"symbol": "Z", "side": "BUY", "status": "체결"}, now=t)
    (tmp_path / "proposal.json").write_text(json.dumps({"date": "2026-12-01", "risk_result": {"verdict": "VETO", "violations": ["손절 없음", "R<1.7"]}}))
    assert telemetry._vetoes_today("2026-12-01") == ["손절 없음", "R<1.7"]


def test_usage_board_merges_llm_families(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(ub, "board", lambda: tmp_path / "usage_board.json")
    import usage
    monkeypatch.setattr(usage, "family_summary", lambda: {"claude": {"calls": 3}})
    r = ub.collect(tools=[], now=1.0, versions=lambda: {})
    assert r["llm_families"] == {"claude": {"calls": 3}} and "tools" in r and "ts" in r
    monkeypatch.setattr(usage, "family_summary", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert "llm_families" not in ub.collect(tools=[], now=2.0, versions=lambda: {})
