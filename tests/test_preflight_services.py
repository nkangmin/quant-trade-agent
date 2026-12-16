import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import market_feed as mf  # noqa: E402
import preflight  # noqa: E402
import services  # noqa: E402


def test_merge_prices(tmp_path):
    cd = tmp_path / "c"
    cd.mkdir()
    (cd / "AAA.json").write_text(json.dumps({"daily": [[1, 1, 1, 1, 10.5, 5]]}))
    meta = tmp_path / "m.json"
    meta.write_text(json.dumps({"regime": "X", "prices": {"BBB": 2}}))
    assert mf.merge_prices(cd, meta) == 1
    assert json.loads(meta.read_text())["prices"] == {"BBB": 2, "AAA": 10.5}
    assert mf.merge_prices(cd, tmp_path / "none.json") == 0


def test_preflight_reports_failures_and_blocks_on_halt(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(preflight.log_step, "CHAT", tmp_path / "chat.json")
    monkeypatch.setattr(preflight.log_step, "STAGE", tmp_path / "stage.json")
    monkeypatch.setattr(preflight.modes, "MODE_FILE", tmp_path / "mode.json")
    monkeypatch.setattr(preflight.modes, "BRIEF_FILE", tmp_path / "brief.md")
    monkeypatch.setenv("PAPER_TRADING", "True")
    monkeypatch.setattr(preflight, "load_env", lambda: None)
    monkeypatch.setattr(preflight, "load_state", lambda: {"emergency_halt": True})
    calls = []

    def runner(name, args):
        calls.append(args[0])
        return (name != "뉴스·커뮤니티"), "boom"
    rc = preflight.main(["--mode", "beast"], runner=runner)
    out = capsys.readouterr().out
    assert rc == 3 and "야수" in out and "✗ 뉴스·커뮤니티 실패" in out and "긴급정지" in out
    assert "screener.py" in calls and "TOSS" not in out
    rc = preflight.main(["--mode", "nonsense"], runner=runner)
    assert rc == 2


def test_services_status_when_no_pid(tmp_path, monkeypatch):
    monkeypatch.setattr(services, "PIDS", tmp_path)
    assert services.status("dashboard") is None
    (tmp_path / "dashboard.pid").write_text("99999999")
    assert services.status("dashboard") is None
    assert services.stop("dashboard") == "꺼져 있음"


def test_start_and_stop_send_one_honest_notice(monkeypatch):
    alive, sent = {}, []
    monkeypatch.setattr(services, "status", lambda n: 1 if alive.get(n) else None)
    monkeypatch.setattr(services, "start", lambda n: "이미 실행 중" if alive.get(n) else (alive.update({n: n != "news_feed"}) or "시작함 (pid 1)"))
    monkeypatch.setattr(services, "stop", lambda n: "껐음" if alive.pop(n, False) else "꺼져 있음")
    monkeypatch.setattr(services, "context_lines", lambda: ["보유 종목: 없음"])
    monkeypatch.setattr(services, "site_remote", lambda: "https://quant-trade-agent.tail1.ts.net")
    monkeypatch.setattr(services.time, "sleep", lambda s: None)
    import common
    import safety
    monkeypatch.setattr(common, "load_env", lambda *a: None)
    monkeypatch.setattr(safety, "notify", sent.append)
    services.main(["start"])
    assert len(sent) == 2 and "명령어 모음입니다" in sent[1] and "일부가 실행되지 않았습니다: 뉴스 수집기" in sent[0] and "✅ 켜짐  텔레그램 리스너" in sent[0] and "손절 감시: 60초" in sent[0]
    assert "맥북: http" in sent[0] and "다른 기기: https" in sent[0] and "이 맥" not in sent[0] and "밖에서" not in sent[0]
    alive["news_feed"] = True
    services.main(["stop"])
    assert "계속 켜 둔 것: 텔레그램 리스너" in sent[2] and "손절 감시는 계속" in sent[2]
    services.main(["stop", "--all"])
    assert "모두 껐습니다" in sent[3] and "응답하지 않고" in sent[3] and "손절 감시도 멈춥니다" in sent[3]
    services.main(["stop", "--all"])
    services.main(["status"])
    assert len(sent) == 4                                   # 바뀐 것이 없으면 다시 보내지 않는다


def test_help_lists_every_telegram_command():
    import telegram_session
    for cmd in ("/start", "/1", "/2", "/3", "/stop", "/now", "/status", "/site", "/help", "/pause", "/resume", "/panic_sell"):
        assert cmd in telegram_session.HELP
