"""V5 보고·텔레메트리: 포드/모델 귀속, TCA, 미시구조, 감시 경보, 10번째 시트, 빈 값 표시."""
import io
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import common  # noqa: E402
import institutional_report as ir  # noqa: E402
import telemetry  # noqa: E402
import trade_journal  # noqa: E402

NAV = [{"date": f"2026-03-{i:02d}", "equity": 10000 + i} for i in range(1, 11)]
TRADES = [{"date": "2026-03-09", "ticker": "AAA", "pod": "micro", "model_family": "claude", "realized_pnl": 12.0, "fee": 1.0},
          {"date": "2026-03-09", "ticker": "BBB", "status": "VETO", "pod": "micro"},
          {"date": "2026-03-01", "ticker": "OLD", "pod": "macro", "realized_pnl": 99.0}]
STATE = {"positions": {"CCC": {"qty": 2, "avg_price": 10, "pod": "event"}}, "last_prices": {"CCC": 11}}
TCA = {"ts": "2026-03-09T15:00:00Z", "symbol": "AAA", "pod": "micro", "model_family": "claude", "delay_bps": 1, "total_tca_bps": 4}


def _write(d: Path):
    (d / "microstructure").mkdir(parents=True)
    (d / "microstructure" / "AAA.json").write_text(json.dumps({"spread_bps": 5.0, "liquidity_cliff": True}), encoding="utf-8")
    (d / "microstructure" / "BAD.json").write_text("{", encoding="utf-8")
    (d / "tca_log.jsonl").write_text(json.dumps(TCA) + "\nnot json\n", encoding="utf-8")
    (d / "watchdog_alerts.json").write_text(json.dumps({"alerts": [{"ts": "2026-03-09T16:00:00Z", "symbol": "AAA", "kind": "stale",
                                                                    "reason": "r", "action": "alert"}]}), encoding="utf-8")


def test_empty_inputs_are_empty_not_fabricated(tmp_path):
    x = telemetry.v5_inputs(tmp_path)
    assert x["tca_rows"] == [] and x["watchdog_alerts"] is None and x["microstructure_summary"]["n"] == 0
    s = telemetry.tca_summary([])
    assert s["n"] == 0 and set(s["avg"].values()) == {None}
    assert telemetry.attribution("pod") == {}
    d = ir.build_daily("2026-03-10", {}, [], None, None, extras=x)
    md = ir.render_markdown(d)
    assert "## 9. TCA·포드귀속" in md and ir.NO_HOLD in md and ir.NO_FILL in md and ir.NA_PREOP in md


def test_attribution_and_tca_values():
    a = telemetry.attribution("pod", TRADES[:2], STATE["positions"], STATE["last_prices"])
    assert a["micro"]["n_trades"] == 1 and a["micro"]["realized_pnl"] == 12.0
    assert a["event"]["unrealized_pnl"] == 2.0 and a["event"]["realized_pnl"] is None and a["event"]["fees"] is None
    s = telemetry.tca_summary([TCA, {"total_tca_bps": 2}])
    assert s["avg"]["total_tca_bps"] == 3.0 and s["avg"]["spread_bps"] is None
    assert s["by_pod"]["micro"]["n"] == 1 and s["by_pod"]["미귀속"]["total_tca_bps"] == 2.0


def test_daily_ten_sheets_and_spy_label(tmp_path):
    _write(tmp_path)
    d = ir.build_daily("2026-03-10", STATE, NAV, TRADES, {"QQQ": [0.0] * 9}, extras=telemetry.v5_inputs(tmp_path, "2026-03-10"))
    md = ir.render_markdown(d)
    assert ir.NA_SPY in md and "stale" in md and "micro" in md
    assert d["microstructure_summary"]["liquidity_cliff"] == ["AAA"] and d["tca_summary"]["n"] == 1
    files = ir.write_all(d, tmp_path / "out")
    z = zipfile.ZipFile(io.BytesIO(files["xlsx"].read_bytes()))
    assert len([n for n in z.namelist() if n.startswith("xl/worksheets/sheet")]) == 11
    assert "TCA·포드귀속" in z.read("xl/workbook.xml").decode()


def test_weekly_monthly_use_period_trades_only(tmp_path):
    _write(tmp_path)
    x = telemetry.v5_inputs(tmp_path, "2026-03-10")
    w = ir.build_weekly_memo("2026-03-10", NAV, trades=TRADES, extras=x)
    assert "macro" not in w["by_pod"] and w["by_pod"]["micro"]["realized_pnl"] == 12.0
    assert "TCA·포드귀속" in ir.render_period_markdown(w)
    m = ir.build_monthly_letter("2026-03-10", NAV, trades=TRADES, extras=x)
    assert m["tca_summary"]["n"] == 1 and "stale" in ir.render_period_html(m)


def test_telemetry_json_keys(tmp_path, monkeypatch):
    _write(tmp_path)
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(common, "state_file", lambda: tmp_path / "portfolio_state.json")
    monkeypatch.setenv("PAPER_TRADING", "True")
    (tmp_path / "portfolio_state.json").write_text(json.dumps(STATE), encoding="utf-8")
    trade_journal.log_path().write_text("".join(json.dumps(dict(r, book="모의")) + "\n" for r in TRADES), encoding="utf-8")
    out = tmp_path / "telemetry.json"
    telemetry.build(bus={"symbols": {}}, path=out, today="2026-03-10")
    j = json.loads(out.read_text(encoding="utf-8"))
    assert j["by_pod"]["micro"]["n_trades"] == 1 and j["by_model_family"]["claude"]["fees"] == 1.0
    assert j["tca_summary"]["n"] == 1 and j["microstructure_summary"]["n"] == 1
    assert isinstance(j["alpha_dsl_stats"], dict) and len(j["watchdog_alerts"]) == 1
