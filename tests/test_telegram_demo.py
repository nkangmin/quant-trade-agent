import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import telegram_bot_listener as bot  # noqa: E402
import telegram_session as ts  # noqa: E402


def test_korean_commands_dispatch(monkeypatch):
    for name in ("start_site", "stop_site", "start_demo", "stop_demo"):
        monkeypatch.setattr(ts, name, lambda n=name: n)
    assert ts.handle("서버 켜") == "start_site"
    assert ts.handle("서버꺼") == "stop_site"
    assert ts.handle("시연 시작") == "start_demo"
    assert ts.handle("시연중지") == "stop_demo"
    assert ts.handle("시연 시작해도 돼?") is None


def test_demo_not_started_twice(monkeypatch):
    monkeypatch.setattr(ts, "demo_running", lambda: 1)
    assert "이미 진행" in ts.start_demo(spawn=lambda *a, **k: (_ for _ in ()).throw(AssertionError))


def test_old_demo_command_is_ignored():
    assert bot.stale_command({"text": "시연 시작", "date": time.time() - 3600})
    assert bot.stale_command({"text": "시연 시작", "date": time.time()}) is None


def test_last_session_is_latest_closed_weekday():
    assert ts.last_session(ts.datetime(2026, 12, 18, 19, 30)) == "2026-12-18"
    assert ts.last_session(ts.datetime(2026, 12, 18, 9, 0)) == "2026-12-17"
    assert ts.last_session(ts.datetime(2026, 12, 20, 12, 0)) == "2026-12-18"


def test_replies_build_without_error(monkeypatch, tmp_path):
    ok = type("R", (), {"returncode": 0})
    assert "껐습니다" in ts.stop_site(runner=lambda *a, **k: ok)
    monkeypatch.setattr(ts, "demo_running", lambda: None)
    assert "없습니다" in ts.stop_demo()
    monkeypatch.setattr(ts, "start_site", lambda: "접속\n주소")
    monkeypatch.setattr(ts, "DEMO_PID", tmp_path / "demo.pid")
    monkeypatch.setattr(ts, "DATA_DIR", tmp_path)
    calls = []
    proc = type("P", (), {"pid": 7})
    assert "시작했습니다" in ts.start_demo(spawn=lambda *a, **k: calls.append(a) or proc, day="2026-12-18")
    assert "demo_day.py" in calls[0][0][2]
    monkeypatch.setattr(ts, "demo_running", lambda: 7)
    monkeypatch.setattr(ts.os, "kill", lambda *a: None)
    assert "중지했습니다" in ts.stop_demo()
