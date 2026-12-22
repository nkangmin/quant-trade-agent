import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import dashboard  # noqa: E402
import usage_board as ub  # noqa: E402

NOW = datetime(2026, 11, 28, 9, 0, tzinfo=ub.KST).timestamp()
CLAUDE = json.dumps({"result": "You are using your subscription\n\nCurrent session: 61% used · resets Nov 28 at 11:30am (Asia/Seoul)\n"
                               "Current week (all models): 60% used · resets Dec 2 at 5am (Asia/Seoul)\n"})


def test_each_tool_is_parsed_into_used_and_left():
    a, b = ub.parse_claude(CLAUDE, NOW)
    assert (a["label"], a["used"], a["left"]) == ("5시간 창", 61, 39) and a["resets"] - NOW == 2.5 * 3600
    assert b["left"] == 40 and datetime.fromtimestamp(b["resets"], ub.KST).strftime("%m-%d %H:%M") == "12-02 05:00"
    g = ub.parse_antigravity(json.dumps({"response": "Gemini Models\tWeekly Limit Remaining\t0%\t2026-12-04T06:43:31Z\n"
                                                     "Claude and GPT models\tFive Hour Limit Remaining\t99%\t2026-11-27T12:21:39Z\n"}))
    assert [(w["label"], w["left"]) for w in g] == [("Gemini · 주간", 0), ("Claude·GPT · 5시간", 99)]
    c = ub.parse_codex({"rateLimits": {"planType": "free", "primary": {"usedPercent": 3, "windowDurationMins": 43200, "resetsAt": 1}}})
    assert c[0]["left"] == 97 and c[0]["label"] == "30일 창 (free)"
    assert ub.parse_claude("x", NOW) == [] and ub.parse_antigravity("x") == [] and ub.parse_codex(None) == []


def test_board_keeps_last_value_and_never_stores_account_ids(tmp_path, monkeypatch):
    monkeypatch.setattr(ub, "board", lambda: tmp_path / "usage_board.json")
    monkeypatch.setattr(dashboard, "DATA", tmp_path)
    good = (("claude", "Claude Code", "같은 한도", lambda: [ub.window("5시간 창", 10, None)]),)
    ub.collect(good, now=100, versions=dict)
    ub.collect((("claude", "Claude Code", "같은 한도", lambda: []),), now=200, versions=dict)
    shown = dashboard.read_usage()["tools"][0]
    assert not shown["ok"] and shown["windows"][0]["left"] == 90 and shown["ts"] == 100
    assert "accountId" not in (tmp_path / "usage_board.json").read_text()


def test_refresh_runs_only_when_stale(tmp_path, monkeypatch):
    monkeypatch.setattr(ub, "board", lambda: tmp_path / "b.json")
    ran = []
    monkeypatch.setattr(ub, "collect", lambda: ran.append(1))
    assert ub.refresh_if_stale(now=10_000, start=lambda f: f()) and ran == [1]
    (tmp_path / "b.json").write_text(json.dumps({"ts": 10_000}))
    assert not ub.refresh_if_stale(now=10_030, start=lambda f: f())


def test_gemini_window_counts_calls_against_daily_limit(monkeypatch, tmp_path):
    import usage
    import usage_board
    monkeypatch.setattr(usage, "DATA", tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setenv("GEMINI_DAILY_CALL_LIMIT", "10")
    for _ in range(4):
        usage.note_gemini_call(1_800_000_000)
    w = usage_board.ask_gemini(now=1_800_000_000)
    assert len(w) == 1 and w[0]["used"] == 40 and w[0]["left"] == 60 and w[0]["resets"] > 1_800_000_000


def test_gemini_window_empty_without_key(monkeypatch):
    import gemini_client
    import usage_board
    monkeypatch.setattr(gemini_client, "api_key", lambda: None)
    assert usage_board.ask_gemini() == []
