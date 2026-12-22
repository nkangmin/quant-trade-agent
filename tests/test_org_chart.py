import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import dashboard  # noqa: E402
import org_chart  # noqa: E402
import usage_board  # noqa: E402


def members(chart, company):
    c = next(x for x in chart["companies"] if x["name"] == company)
    return [m for g in c["groups"] for m in g["members"]]


def test_everyone_appears_once_with_a_model(tmp_path):
    chart = org_chart.build(dashboard.AGENTS, tmp_path)
    claude = members(chart, "Claude Code")
    assert sorted(m["id"] for m in claude) == [f"{i:02d}" for i in range(26)]
    assert len(members(chart, "코덱스")) == 2 and len(members(chart, "Gemini")) == 2
    assert len(members(chart, "안티그래비티")) == 2
    assert all(m["model"] and m["name"] for c in chart["companies"] for g in c["groups"] for m in g["members"])
    assert "Fable" in claude[0]["model"] and "Opus" in claude[0]["model"]


def test_changing_a_model_shows_up_immediately(tmp_path):
    agents = tmp_path / "agents"
    agents.mkdir()
    f = agents / "05_bull.md"
    f.write_text("---\nname: x\nmodel: sonnet\n---\nbody\n", encoding="utf-8")
    assert org_chart.shown_model("05", agents, {"sonnet": "Sonnet 5.5"}) == "Sonnet 5.5"
    f.write_text("---\nname: x\nmodel: opus\n---\nbody\n", encoding="utf-8")
    assert org_chart.shown_model("05", agents, {"opus": "Opus 5.5"}) == "Opus 5.5"


def test_helper_models_follow_what_is_really_used(tmp_path, monkeypatch):
    (tmp_path / "usage_board.json").write_text(json.dumps({"codex_model": "gpt-x"}))
    monkeypatch.delenv("GEMINI_MODEL_PRO", raising=False)
    monkeypatch.setattr(org_chart.gemini_client, "available", lambda: True)
    assert org_chart.codex_model(tmp_path) == "gpt-x" and org_chart.gemini_model("pro") == org_chart.pretty(org_chart.gemini_client.DEFAULT_MODELS["pro"])
    monkeypatch.setattr(org_chart.gemini_client, "available", lambda: False)
    assert "키 없음" in org_chart.gemini_model("flash")
    assert usage_board.default_model({"data": [{"model": "a"}, {"model": "b", "isDefault": True}]}) == "b"


def test_versions_are_shown_and_follow_updates(tmp_path, monkeypatch):
    monkeypatch.setattr(org_chart.gemini_role, "enabled", lambda: True)
    assert org_chart.pretty("claude-sonnet-4-6") == "Claude Sonnet 4.6" and org_chart.pretty("gpt-6-luna") == "GPT 6 Luna"
    assert org_chart.pretty("gemini-3.8-flash-low") == "Gemini 3.8 Flash"
    (tmp_path / "usage_board.json").write_text(json.dumps({"claude_models": {"fable": "Fable 5.2", "opus": "Opus 5.5", "haiku": "Haiku 5.5"}}))
    chart = org_chart.build(dashboard.AGENTS, tmp_path)
    shown = {m["id"]: m["model"] for m in members(chart, "Claude Code")}
    assert shown["00"] == "Fable 5.2, 크레딧 없으면 Opus 5.5" and shown["01"] == f"{org_chart.pretty(org_chart.antigravity_team.TOP_MODEL)}, 실패하면 Haiku 5.5" and "확인 중" in shown["05"]
    reply = type("R", (), {"stdout": json.dumps({"result": "Current model: `Opus 6`\nUsage: ..."})})()
    import web_control
    assert usage_board.parse_model(reply.stdout) == "Opus 6" and usage_board.parse_model("x") is None


def test_versions_are_rechecked_only_every_ten_minutes(tmp_path, monkeypatch):
    monkeypatch.setattr(usage_board, "board", lambda: tmp_path / "usage_board.json")
    calls = []
    ask = lambda: calls.append(1) or {"opus": f"Opus {len(calls)}"}      # noqa: E731
    usage_board.collect((), now=1000, versions=ask)
    assert usage_board.collect((), now=1100, versions=ask)["claude_models"] == {"opus": "Opus 1"}
    assert usage_board.collect((), now=1000 + 700, versions=ask)["claude_models"] == {"opus": "Opus 2"}
