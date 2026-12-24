"""doctor_v3: tmp_path·mock 만 사용(네트워크·LLM 없음)."""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import common  # noqa: E402
import doctor_v3 as dv  # noqa: E402


def _w(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj), encoding="utf-8")


def test_venv(tmp_path):
    assert dv.check_venv(tmp_path)[0] == dv.ACTION
    (tmp_path / ".venv/bin").mkdir(parents=True)
    (tmp_path / ".venv/bin/python").write_text("")
    assert dv.check_venv(tmp_path)[0] == dv.PASS


def test_scipy():
    assert dv.check_scipy(lambda n: None)[0] == dv.PASS
    def boom(n): raise ImportError
    assert dv.check_scipy(boom)[0] == dv.ACTION


def test_settings_sync(tmp_path):
    assert dv.check_settings_sync(tmp_path)[0] == dv.WARN
    _w(tmp_path / "setup/claude/settings.json", {"permissions": {"allow": ["A", "B"]}})
    assert dv.check_settings_sync(tmp_path)[0] == dv.ACTION
    _w(tmp_path / ".claude/settings.json", {"permissions": {"allow": ["A"]}})
    r = dv.check_settings_sync(tmp_path)
    assert r[0] == dv.ACTION and "B" in r[2]
    _w(tmp_path / ".claude/settings.json", {"permissions": {"allow": ["A", "B", "C"]}})
    assert dv.check_settings_sync(tmp_path)[0] == dv.PASS


def test_env_keys_never_leak_values():
    secret = "SUPERSECRETVALUE123"
    env = {"GEMINI_API_KEY": secret, "GEMINI_MODEL_PRO": "m-pro", "TOSS_APP_KEY": secret, "TELEGRAM_BOT_TOKEN": secret}
    rows = dv.check_env_keys(env)
    out = dv.format_rows(rows)
    assert secret not in out
    assert all(r[0] == dv.PASS for r in rows)
    rows = dv.check_env_keys({})
    assert rows[0][0] == dv.WARN and rows[1][0] == dv.WARN and secret not in dv.format_rows(rows)


def test_services():
    rows = dv.check_services(lambda n: 123 if n == "a" else None, ["a", "b"])
    assert [r[0] for r in rows] == [dv.PASS, dv.WARN]


def test_integrity_and_telemetry(tmp_path):
    assert dv.check_integrity(tmp_path / "x.json")[0] == dv.WARN
    _w(tmp_path / "i.json", {"ok": True})
    assert dv.check_integrity(tmp_path / "i.json")[0] == dv.PASS
    _w(tmp_path / "i2.json", {"ok": False})
    assert dv.check_integrity(tmp_path / "i2.json")[0] == dv.ACTION
    assert dv.check_telemetry(tmp_path / "none.json")[0] == dv.ACTION
    t = tmp_path / "t.json"
    _w(t, {})
    assert dv.check_telemetry(t)[0] == dv.PASS
    assert dv.check_telemetry(t, now=time.time() + 100 * 3600)[0] == dv.WARN


def test_js(tmp_path):
    assert dv.check_js(tmp_path)[0] == dv.WARN
    (tmp_path / "dashboard").mkdir()
    (tmp_path / "dashboard/a.js").write_text("var a=1;")
    assert dv.check_js(tmp_path, runner=lambda f: [f"{f[0]}: OK"])[0] == dv.PASS
    assert dv.check_js(tmp_path, runner=lambda f: [f"{f[0]}: SyntaxError"])[0] == dv.ACTION
    assert dv.check_js(tmp_path, runner=lambda f: None)[0] == dv.WARN


def test_missing_items():
    md = "\n".join(["| 항목 | 값 |", "|---|---|",
                    "| HMM 국면 확률 | BULL 70% |", "| VIX | 자료 없음 |", "| 흡수비(absorption ratio) | 0.5 |",
                    "| 유효 순위(effective rank) | 3 |", "| 순열 엔트로피 | 자료 없음 |"])
    got = dict(dv.missing_items(md))
    assert got == {"VIX": "자료 없음", "순열 엔트로피": "자료 없음", "전달 엔트로피": "항목 없음"}


def test_snapshot_diff(tmp_path):
    (tmp_path / "scorecard.json").write_text("1")
    b = dv.snapshot(tmp_path)
    assert dv.diff_snapshots(b, dv.snapshot(tmp_path)) == []
    (tmp_path / "scorecard.json").write_text("2")
    assert dv.diff_snapshots(b, dv.snapshot(tmp_path)) == ["scorecard.json"]


def test_sandbox_and_redirect(tmp_path):
    real = tmp_path / "data"
    _w(real / "portfolio_state.json", {"cash": 1})
    _w(real / "anip_bus/latest.json", {"a": 1})
    _w(real / "charts/QQQ.json", {"c": 1})
    sb = dv.make_sandbox(real, tmp_path / "t")
    assert (sb / "portfolio_state.json").exists() and (sb / "anip_bus/latest.json").exists() and (sb / "charts/QQQ.json").exists()
    orig = common.DATA
    with dv.redirect_data(sb):
        assert common.DATA == sb
        common.save_json(common.DATA / "portfolio_state.json", {"cash": 999})
    assert common.DATA == orig
    assert json.loads((real / "portfolio_state.json").read_text()) == {"cash": 1}


def test_api_check():
    ok = dv.api_check(fetch=lambda u: "{}")
    assert all(r[0] == dv.PASS for r in ok)
    bad = dv.api_check(fetch=lambda u: "<html>")
    assert all(r[0] == dv.ACTION for r in bad)
    def down(u): raise OSError("x")
    assert all(r[0] == dv.WARN for r in dv.api_check(fetch=down))


def test_rehearsal_isolated_and_hash_stable(tmp_path, monkeypatch):
    real = tmp_path / "data"
    _w(real / "portfolio_state.json", {"cash": 10000.0, "positions": {}})
    _w(real / "scorecard.json", {"x": 1})
    _w(real / "telemetry.json", {"old": True})
    _w(real / "anip_bus/latest.json", {"old": True})
    import cognitive_round, calibrate_outcomes, telemetry, institutional_report as ir

    def fake_round(syms, use_llm=True, **k):
        assert use_llm is False
        common.save_json(common.DATA / "anip_bus/latest.json", {"new": True})
        return {}

    def fake_tel(*a, **k):
        common.save_json(common.DATA / "telemetry.json", {"new": True})
        return {}

    def fake_rep(date, mode, narrative, router, outdir):
        outdir.mkdir(parents=True, exist_ok=True)
        for ext in ("md", "html", "xlsx"):
            (outdir / f"{date}_daily.{ext}").write_text(
                "| 항목 | 값 |\n|---|---|\n| VIX | 자료 없음 |\n| 순열 엔트로피 | 0.9 |" if ext == "md" else "x")
        return {}, []

    monkeypatch.setattr(cognitive_round, "run_round_symbols", fake_round)
    monkeypatch.setattr(telemetry, "refresh", fake_tel)
    monkeypatch.setattr(calibrate_outcomes, "run", lambda *a, **k: common.save_json(common.DATA / "calibration_report.json", {}))
    monkeypatch.setattr(ir, "_build_daily_report", fake_rep)
    res = dv.run_rehearsal(real_data=real, out_dir=real / "reports", symbols=["QQQ"], fetch=lambda u: "{}", today="2026-01-02")
    assert res["changed"] == []
    assert json.loads((real / "telemetry.json").read_text()) == {"old": True}
    assert json.loads((real / "anip_bus/latest.json").read_text()) == {"old": True}
    assert not (real / "calibration_report.json").exists()
    for ext in ("md", "html", "xlsx"):
        assert (real / f"reports/rehearsal_daily.{ext}").exists()
    names = dict(res["missing"])
    assert names["VIX"] == "자료 없음" and "순열 엔트로피" not in names
    assert any(r[1] == "보호 파일 해시 불변" and r[0] == dv.PASS for r in res["rows"])


def test_setup_help_has_commands_and_no_secret():
    assert "python setup/apply_claude_config.py" in dv.SETUP_HELP
    assert "python scripts/gemini_client.py --smoke" in dv.SETUP_HELP
    assert "python scripts/services.py start" in dv.SETUP_HELP


def test_check_calendar():
    assert dv.check_calendar(lambda: [])[0] == dv.PASS
    assert dv.check_calendar(lambda: ["2027 휴장: 누락"])[0] == dv.ACTION

    def boom():
        raise RuntimeError("x")
    assert dv.check_calendar(boom)[0] == dv.ACTION
