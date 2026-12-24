"""V12 읽기 전용 패널 API: 인증·통과/기각 그대로·자료 없음·장부 오류."""
import json

from test_web_api_v6 import call, data_dir, isolate, login, srv  # noqa: F401
from web_api import v12


def test_requires_login_and_reports_missing_data(srv):
    assert call(srv.port, "GET", "/api/v12")[0] == 401
    _, ck, _ = login(srv.port)
    status, _, body = call(srv.port, "GET", "/api/v12", cookie=ck)
    assert status == 200 and body["alpha"] is None
    assert body["forward"] == {"day": 0, "of": 60, "status": None, "last_date": None, "error": None, "e_value": None, "e_max": None, "e_threshold": None}
    assert all(body["risk"][k] is None for k in ("lambda_l", "jump", "conformal", "cushion"))


def test_verdicts_and_diagnostics_are_passed_through(tmp_path):
    perf = {"cagr": 0.05, "sharpe": 0.5, "mdd": -0.1}
    hyp = lambda passed: {"hid": "H", "name": "n", "gauntlet": {"passed": passed, "reasons": [] if passed else ["DSR 미달"]},  # noqa: E731
                          "cost_tables": {"tiered": {"1": perf}, "harsh": {"1": {**perf, "cagr": -0.01}}}}
    (tmp_path / "research").mkdir()
    (tmp_path / "research" / "alpha_lab_v5_result.json").write_text(json.dumps(
        {"hypotheses": {"S1": hyp(True), "S2": hyp(False), "S3": {"skipped": True, "reason": "자료 부족"}}}))
    (tmp_path / "portfolio_opt.json").write_text(json.dumps({"diagnostics": {
        "tail_dependence": {"AAPL": {"clayton": {"lambda_L": 0.4, "with": "MSFT"}}}, "jump_ratio": {"AAPL": 0.1, "MSFT": None},
        "conformal_width": None, "drawdown_cushion": {"available": False}}}))
    out = v12.build(tmp_path, lambda p: json.loads(p.read_text()) if p.exists() else None)
    rows = out["alpha"]["rows"]
    assert [r["verdict"] for r in rows] == ["pass", "rejected", "skipped"]
    assert rows[1]["real"]["cagr"] == 0.05 and rows[1]["harsh"]["cagr"] == -0.01 and rows[1]["reasons"] == "DSR 미달"
    assert out["risk"]["lambda_l"] == {"value": 0.4, "symbol": "AAPL·MSFT"}
    assert out["risk"]["jump"] == {"value": 0.1, "symbol": "AAPL"}
    assert out["risk"]["conformal"] is None and out["risk"]["cushion"] is None


def test_broken_ledger_is_an_error_not_empty(tmp_path):
    path = tmp_path / "forward_ledger.jsonl"
    path.write_text('{"date": "2026-12-21"}\n')
    out = v12.forward(path)
    assert out["status"] == "장부 오류" and out["day"] is None


def test_evalue_failure_is_not_a_ledger_error(tmp_path, monkeypatch):
    import evalue_report
    import forward_tracker as ft
    monkeypatch.setattr(ft, "verify", lambda p: [{"date": "2026-12-21"}])
    monkeypatch.setattr(ft, "scoreboard", lambda r: {"window": 1, "status": "진행"})
    monkeypatch.setattr(evalue_report, "report", lambda r: (_ for _ in ()).throw(ValueError("x")))
    out = v12.forward(tmp_path / "l.jsonl")
    assert out["status"] == "진행" and out["e_value"] is None and out["error"] is None
