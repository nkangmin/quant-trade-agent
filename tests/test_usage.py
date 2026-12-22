import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import common  # noqa: E402
import execute_order  # noqa: E402
import session  # noqa: E402
import usage  # noqa: E402
from safety import NY  # noqa: E402

NOW = 1_795_680_000.0
END = datetime.fromtimestamp(NOW + 5 * 3600, NY)


def event(used, wait, status="allowed", week=0.3):
    return json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": status, "unifiedWindows": {
        "five_hour": {"utilization": used, "resetsAt": NOW + wait, "status": status},
        "seven_day": {"utilization": week, "resetsAt": NOW + 500_000, "status": "allowed"}}}})


def test_pause_rule():
    low = usage.parse_line(event(0.975, 2 * 3600))
    assert usage.blocked(low, NOW)["window"] == "five_hour"                             # 남은 3% 미만
    assert usage.blocked(usage.parse_line(event(0.96, 2 * 3600)), NOW) is None          # 4% 남으면 계속
    assert usage.blocked(usage.parse_line(event(0.5, 3 * 3600)), NOW) is None
    assert usage.blocked(usage.parse_line(event(1.0, 10 * 60, "rejected")), NOW)      # 완전히 소진되면 부를 수 없다
    assert usage.blocked(usage.parse_line(event(0.1, 3600, week=0.97)), NOW)["window"] == "seven_day"
    assert usage.parse_line("not json") is None and usage.remaining_text(2 * 3600 + 5 * 60) == "2시간 5분"


def test_winddown_only_applies_stops(tmp_path, monkeypatch):
    import contextlib
    import winddown
    state = {"cash_usd": 0, "last_prices": {}, "positions": {
        "WIN": {"mode": "beast", "qty": 1, "avg_price": 100, "stop_loss": 95, "target": 120},
        "LOSE": {"mode": "beast", "qty": 1, "avg_price": 100, "stop_loss": 95},
        "SWING": {"mode": "scalp", "qty": 1, "avg_price": 100, "stop_loss": 90, "target": 105},
        "LONG": {"mode": "long", "qty": 1, "avg_price": 100, "stop_loss": 90}}}
    monkeypatch.setenv("PAPER_TRADING", "True")
    monkeypatch.setattr(common, "ledger_lock", lambda: contextlib.nullcontext())
    monkeypatch.setattr(common, "load_state", lambda path=None: state)
    monkeypatch.setattr(common, "save_state", lambda s, path=None: None)
    monkeypatch.setattr(session, "fetch_prices", lambda syms, client: {"WIN": 102, "LOSE": 98, "SWING": 130, "LONG": 95})
    monkeypatch.setattr(execute_order, "record_trade", lambda *a, **k: None)
    sent, ran = [], []
    monkeypatch.setattr(session, "notify", sent.append)
    monkeypatch.setattr(session.log_step, "stage", lambda *a, **k: None)
    monkeypatch.setattr(session.log_step, "say", lambda *a, **k: None)
    session.write(active=True, start_equity=0)
    hit = {"window": "five_hour", "utilization": 0.98, "resetsAt": NOW + 3600, "wait": 3600}
    assert session.wind_down(hit, NOW, script=lambda *a, **k: ran.append(a), client=object()) is False
    assert set(state["positions"]) == {"WIN", "LOSE", "SWING", "LONG"}           # 손절 외에는 팔지 않는다
    assert ran == []
    assert "3% 미만" in sent[0] and "분석만" in sent[0] and "추가 결제는 하지 않았습니다" in sent[0]
    buy = {"ticker": "X", "side": "BUY", "limit_price": 1, "conviction": 10}
    assert "토큰" in session.guard([buy], state)[0]
    assert winddown.reason(state["positions"]["LOSE"], 94) == "손절"             # 보호 장치는 유지


def test_paused_exits_only_protective():
    pos = {"mode": "beast", "avg_price": 100, "stop_loss": 95, "target": 110}
    state = {"cash_usd": 0, "positions": {"A": dict(pos)}, "last_prices": {}}
    import contextlib
    saved = []
    with pytest.MonkeyPatch.context() as m:
        m.setenv("PAPER_TRADING", "True")
        m.setattr(common, "ledger_lock", lambda: contextlib.nullcontext())
        m.setattr(common, "load_state", lambda path=None: state)
        m.setattr(common, "save_state", lambda s, path=None: saved.append(s))
        now = datetime(2026, 11, 25, 11, 0, tzinfo=NY)
        assert session.run_exits({"A": 111}, {}, now, protect_only=True) == [] and "A" in state["positions"]


def test_round_stops_when_stream_reports_limit(monkeypatch):
    monkeypatch.setattr(usage, "blocked", lambda w, now=None: {"window": "five_hour"})
    code = session.stream_claude([sys.executable, "-c", f"print({event(0.99, 3600)!r}, flush=True); import time; time.sleep(30)"], {}, timeout=20)
    assert code == -9


def test_probe_reads_limits_without_spending_tokens(monkeypatch):
    import json
    import web_control
    monkeypatch.setattr(web_control, "claude_binary", lambda: "claude")
    monkeypatch.setattr(web_control, "claude_env", lambda: {})
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        text = ("Current session: 98% used · resets Dec 1 at 3pm (Asia/Seoul)\n"
                "Current week (all models): 40% used · resets Dec 2 at 5am (Asia/Seoul)\n")
        return type("R", (), {"stdout": json.dumps({"result": text})})()
    found = usage.probe(runner)
    assert calls[0][1:3] == ["-p", "/usage"] and "--model" not in calls[0]
    assert found["five_hour"]["utilization"] == 0.98 and found["seven_day"]["utilization"] == 0.4


def test_rounds_load_only_needed_tools():
    import web_control
    cmd = web_control.claude_command("claude", "/round 1")
    assert cmd[cmd.index("--tools") + 1] == "Read,Write,Bash,Agent" and "--strict-mcp-config" in cmd
    assert "--tools" not in web_control.claude_command("claude", "/mode")


def _snap_env(tmp_path, monkeypatch, five=0.0, week=0.0, status="allowed"):
    monkeypatch.setattr(usage, "DATA", tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    import gemini_client
    monkeypatch.setattr(gemini_client.common, "load_env", lambda *a, **k: None)
    usage.save_json(usage.cache(), {"ts": NOW, "windows": {
        "five_hour": {"utilization": five, "resetsAt": NOW + 100, "status": status},
        "seven_day": {"utilization": week, "resetsAt": NOW + 500, "status": "allowed"}}})


def test_quota_snapshot_claude_boundaries(tmp_path, monkeypatch):
    _snap_env(tmp_path, monkeypatch, five=0.84)
    assert usage.quota_snapshot(NOW)["ok"] is True
    _snap_env(tmp_path, monkeypatch, five=0.85)
    s = usage.quota_snapshot(NOW)
    assert s["claude"]["status"] == "low" and s["claude"]["reset_at"] == NOW + 100 and not s["ok"]
    _snap_env(tmp_path, monkeypatch, week=0.97)
    s = usage.quota_snapshot(NOW)
    assert s["claude"]["status"] == "exhausted" and s["claude"]["reset_at"] == NOW + 500
    _snap_env(tmp_path, monkeypatch, five=0.1, status="rejected")
    assert usage.quota_snapshot(NOW)["claude"]["status"] == "exhausted"


def test_quota_snapshot_gemini(tmp_path, monkeypatch):
    _snap_env(tmp_path, monkeypatch)
    monkeypatch.setenv("GEMINI_DAILY_CALL_LIMIT", "10")
    for _ in range(8):
        usage.note_gemini_call(NOW)
    assert usage.quota_snapshot(NOW)["gemini"]["status"] == "ok"
    usage.note_gemini_call(NOW)
    g = usage.quota_snapshot(NOW)["gemini"]
    assert g["status"] == "low" and g["reset_kst"].endswith("00:00")
    usage.record_call("gemini", "m", False, "quota", now=NOW)
    g = usage.quota_snapshot(NOW)["gemini"]
    assert g["status"] == "exhausted" and g["cooldown_until"] == NOW + 3600
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.setattr("gemini_client.api_key", lambda: None)
    g = usage.quota_snapshot(NOW)["gemini"]
    assert g["status"] == "exhausted" and g["reset_at"] is None
