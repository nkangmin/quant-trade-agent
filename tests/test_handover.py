import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import antigravity_team as ag  # noqa: E402
import handover  # noqa: E402

REPLY = json.dumps({"response": "Gemini Models\tWeekly Limit Remaining\t4%\t2026-12-04T06:43:31Z\n"
                                "Claude and GPT models\tWeekly Limit Remaining\t99%\t2026-12-04T07:21:39Z\n"})


@pytest.fixture
def box(tmp_path, monkeypatch):
    monkeypatch.setattr(handover, "DATA", tmp_path)
    monkeypatch.setattr(ag, "DATA", tmp_path)
    monkeypatch.setattr(ag, "OUT_DIR", tmp_path / "ag")
    monkeypatch.setattr(ag, "SANDBOX", tmp_path / "box")
    monkeypatch.setattr(ag, "symbols", lambda limit=10: ["NVDA"])
    monkeypatch.setattr(ag, "agy_binary", lambda: "/x/agy")
    monkeypatch.setattr(handover.usage, "cache", lambda: tmp_path / "usage.json")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "secret")
    told = []
    monkeypatch.setattr(handover, "notify", told.append)
    import web_control
    monkeypatch.setattr(web_control, "claude_binary", lambda: "claude")
    return told


def test_backoffice_is_codex_and_falls_back_to_restricted_claude_clerks(box, monkeypatch, tmp_path):
    import codex_team
    monkeypatch.setattr(codex_team, "DATA", tmp_path)
    monkeypatch.setattr(codex_team, "SANDBOX", tmp_path / "cx")
    monkeypatch.setattr(codex_team, "binary", lambda: "/x/codex")
    calls = []

    def runner(cmd, **kw):
        calls.append((cmd, kw))
        return type("R", (), {"stdout": "[]", "stderr": "You've hit your usage limit" if cmd[0] == "/x/codex" else ""})()
    handover.backoffice(runner=runner)
    assert [c[0] for c, _ in calls].count("/x/codex") == 1                 # 한도 오류면 더 부르지 않는다
    clerks = [(c, k) for c, k in calls if c[0] == "claude"]
    assert len(clerks) == 3
    for cmd, kw in clerks:
        assert cmd[cmd.index("--tools") + 1] == "WebSearch,WebFetch" and kw["cwd"] == str(ag.SANDBOX)
        assert "TELEGRAM_BOT_TOKEN" not in kw["env"] and not any(c.startswith("--") and ("dangerous" in c or "skip-perm" in c) for c in cmd)
    n = len(calls)
    handover.backoffice(runner=runner)
    assert len(calls) == n                                                 # 코덱스는 오늘 휴무, Claude 는 3시간 간격


def test_translation_handover_message_and_return(box):
    handover.hand_over(2, 2_000_000_000)
    assert handover.read()["active"] and "번역 업무를 인수인계" in box[0]
    assert not handover.active(now=handover.read()["until"] + 1) and "돌려보냈습니다" in box[-1]


def test_quota_is_read_per_model_group():
    assert handover.parse_quota(REPLY)[0] == 4 and handover.parse_quota(REPLY, "Claude and GPT")[0] == 99
    assert handover.parse_quota("nonsense") is None


def test_clerks_wait_when_claude_budget_is_tight(box, tmp_path):
    (tmp_path / "usage.json").write_text(json.dumps({"windows": {"five_hour": {"utilization": 0.9, "resetsAt": 9e9}}}))
    assert "매매에 남겨" in handover.claude_clerks(runner=lambda *a, **k: pytest.fail("호출 금지"))["reason"]
