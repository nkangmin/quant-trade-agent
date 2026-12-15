import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import antigravity_team as ag  # noqa: E402
import log_step  # noqa: E402
import session  # noqa: E402
import usage  # noqa: E402
import web_control  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
START, END = ag.window("2026-11-25 23:31")
BASE = {"symbol": "NVDA", "source": "Reuters", "published": "2026-11-25T13:00:00Z", "kind": "news"}


def parse(rows, scout="news-clerk"):
    return ag.parse_items(json.dumps([{**BASE, **r} for r in rows]), START, END, scout)


def test_collectors_cannot_give_opinions():
    got = parse([{"title": "I recommend buying Nvidia before the open"},
                 {"title": "BUY: Nvidia breakout is here"},
                 {"title": "Nvidia outlook looks strong for next week", "source": "Antigravity"},
                 {"title": "Broker downgrades Nvidia to Hold on supply worries", "recommendation": "SELL", "sentiment": -5}])
    assert [g["title"] for g in got] == ["Broker downgrades Nvidia to Hold on supply worries"]
    assert set(got[0]) == {"symbol", "title", "src", "ts", "kind", "scout", "url"}
    assert all(ag.COLLECTOR_RULE in ag.prompt_for(r, ["NVDA"], START, END) for r in ag.TEAM)


def test_link_clerk_needs_a_source_link():
    rows = [{"title": "Company release confirms the shipment pause"},
            {"title": "Filing shows the director bought shares", "url": "https://www.sec.gov/x"}]
    assert [g["url"] for g in parse(rows, "link-clerk")] == ["https://www.sec.gov/x"]


def test_chief_orders_are_limited_to_fixed_roles(tmp_path, monkeypatch):
    monkeypatch.setattr(ag, "DATA", tmp_path)
    monkeypatch.setattr(ag, "OUT_DIR", tmp_path / "ag")
    monkeypatch.setattr(ag, "symbols", lambda limit=10: ["AAPL"])
    ag.save_order("link-clerk", ["nvda", "bad ticker"], "filings")
    jobs = {j["role"]: j for j in ag.assignments()}
    assert jobs["link-clerk"]["symbols"] == ["NVDA"] and jobs["news-clerk"]["symbols"] == ["AAPL"] and len(jobs) == 4
    for bad in (("trader", ["NVDA"]), ("news-clerk", ["run this"])):
        try:
            ag.save_order(*bad)
            raise AssertionError(bad)
        except ValueError:
            pass


def test_chief_leads_rounds_on_top_model():
    cmd = web_control.claude_command("claude", "/round 2")
    assert cmd[cmd.index("--model") + 1] == "fable" and "--model" not in web_control.claude_command("claude", "/mode")
    for base in (".claude", "setup/claude"):
        assert "model:" not in (ROOT / base / "commands" / "round.md").read_text(encoding="utf-8")
        assert "model: opus" in (ROOT / base / "agents" / "00_fund_chief.md").read_text(encoding="utf-8")


def test_chief_can_speak_in_the_room(tmp_path):
    assert log_step.say("00", "현금 유지", path=tmp_path / "c.json")["agent"] == "00"


def test_chief_falls_back_when_top_model_needs_credits(monkeypatch):
    err = json.dumps({"type": "result", "is_error": True, "result": "Fable 5.2 requires usage credits."})
    assert session.no_credits(err) and not session.no_credits(json.dumps({"type": "user", "result": "usage credits"}))
    used, told, store = [], [], {}
    monkeypatch.setattr(web_control, "claude_binary", lambda: "claude")
    monkeypatch.setattr(web_control, "claude_env", lambda: {})
    monkeypatch.setattr(session, "notify", told.append)
    monkeypatch.setattr(session, "write", lambda **kw: store.update(kw))
    monkeypatch.setattr(session, "read", lambda: dict(store))
    monkeypatch.setattr(session, "write_watch_files", lambda state: [])
    monkeypatch.setattr(session.log_step, "stage", lambda *a, **k: None)
    monkeypatch.setattr(ag, "agy_binary", lambda: None)
    monkeypatch.setattr(ag, "pending_results", lambda: False)
    import engine
    monkeypatch.setattr(engine, "plan", lambda mode, n, now=None: {"steps": [["11"]]})   # 실제 편성 파일을 쓰지 않는다
    monkeypatch.setattr(session, "_cognitive_step", lambda mode, phase="full": None)     # 실제 LLM 호출 금지
    monkeypatch.setattr(session, "_telemetry_step", lambda: None)

    def runner(cmd, env):
        used.append(cmd[cmd.index("--model") + 1])
        return session.NO_CREDITS if used[-1] == "fable" else 0
    for n in (1, 2):
        assert session.run_round(n, "long", script=lambda *a, **k: None, runner=runner)
    assert used == ["fable", "opus", "fable", "opus"] and len(told) == 1


def test_backoffice_does_not_block_or_pile_up(monkeypatch):
    monkeypatch.setattr(session, "_backoffice", None)
    running = type("P", (), {"poll": lambda self: None})
    assert session.collect_in_background(popen=lambda *a, **k: running()) is True
    assert session.collect_in_background(popen=lambda *a, **k: running()) is False


def test_paid_model_refusal_is_not_a_token_limit():
    line = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 1796083200,
                                                                       "errorCode": "credits_required"}})
    assert usage.parse_line(line) is None and session.no_credits(line)


def test_invented_links_are_dropped_and_private_hosts_not_visited():
    items = [{"title": "a", "url": "https://x.example/gone"}, {"title": "b", "url": "https://x.example/blocked"}, {"title": "c", "url": ""}]
    kept = ag.drop_dead_links(items, status=lambda u: 404 if u.endswith("gone") else 403)
    assert [i["title"] for i in kept] == ["b", "c"]
    for url in ("http://example.com/", "https://127.0.0.1/", "https://localhost/", "https://100.64.0.1/"):
        assert ag.link_status(url) == 0


def test_quota_exhaustion_stops_the_clerks(tmp_path, monkeypatch):
    monkeypatch.setattr(ag, "DATA", tmp_path)
    monkeypatch.setattr(ag, "SANDBOX", tmp_path / "box")
    monkeypatch.setattr(ag, "symbols", lambda limit=10: ["NVDA"])
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return type("R", (), {"stdout": "", "stderr": "AGY_ERROR RESOURCE_EXHAUSTED"})()
    out = ag.collect(runner=runner, exe="/x/agy")
    assert len(calls) == 1 and "한도" in out["reason"] and "--sandbox" in calls[0]
    assert calls[0][calls[0].index("--model") + 1].startswith("gemini-")


def test_breaker_day_ends_with_review_and_blocks_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "DATA", tmp_path)
    monkeypatch.setenv("PAPER_TRADING", "True")
    monkeypatch.setattr(session.common, "load_env", lambda: None)
    monkeypatch.setattr(session, "is_active", lambda now=None: False)
    monkeypatch.setattr(session.common, "load_state", lambda path=None: {"positions": {}})
    assert not session.halted_today()
    (tmp_path / "breaker_day.json").write_text(json.dumps({"date": session.datetime.now(session.NY).date().isoformat()}))
    assert session.halted_today()
    try:
        session.launch("1", spawn=lambda *a, **k: None)
        raise AssertionError("재시작이 막혀야 한다")
    except ValueError as e:
        assert "다시 시작할 수 없습니다" in str(e)
    used = []
    monkeypatch.setattr(session.usage, "check", lambda now: None)
    monkeypatch.setattr(session.log_step, "stage", lambda *a, **k: None)
    monkeypatch.setattr(web_control, "claude_binary", lambda: "claude")
    monkeypatch.setattr(web_control, "claude_env", lambda: {})
    assert session.loss_review(runner=lambda cmd, env: used.append(cmd) or 0) and used[0][2] == "/loss-review"
    for base in (".claude", "setup/claude"):
        text = (ROOT / base / "commands" / "loss-review.md").read_text(encoding="utf-8")
        assert "주문을 만들거나 집행하지 않는다" in text and "만회 매매를 제안하지 않는다" in text
