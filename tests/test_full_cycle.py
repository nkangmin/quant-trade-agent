import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import full_cycle as fc  # noqa: E402
from test_blind_replay import DAY, build  # noqa: E402


def test_every_investment_and_dev_agent_speaks_without_seeing_the_future():
    day = DAY.replace("27", "20")
    seen = []

    def ask(agent_id, task, payload):
        seen.append((agent_id, json.dumps(payload, ensure_ascii=False)))
        return "BBB 를 고른다" if agent_id == "11" else f"{agent_id} 의견"
    room = fc.Room(post=False)
    entry = lambda role, task, payload: {"action": "WAIT"}      # noqa: E731
    out = fc.run(day, *build(), room, ask=ask, entry_ask=entry, news_fetch=lambda q, d: [], translate=lambda titles: {})
    spoke = {a for a, _ in seen}
    assert spoke >= {f"{i:02d}" for i in range(0, 19)} - {"19"} | {"20"}
    assert out["symbol"] == "BBB" and out["traded"] and out["forced"]
    morning = [p for a, p in seen if a in ("01", "05", "11", "18")]
    assert all(day not in p and "10:" not in p and "11:" not in p for p in morning)      # 회의는 09:45 까지만 본다
    assert any("[19 집행] 매도" in x for x in out["log"])
    last = [x for x in out["log"] if "[20 보고]" in x][-1]
    assert "실거래 아님" in last and "강제 매수" in last                     # 보고 첫머리는 코드가 보장한다


def test_agent_rules_come_from_real_agent_files_and_have_no_tools():
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return type("R", (), {"stdout": '{"say": "확인"}'})()
    assert fc.call("07", "말하라", {"a": 1}, runner=runner) == "확인"
    cmd = calls[0]
    assert cmd[cmd.index("--tools") + 1] == "" and "07" in cmd[cmd.index("--append-system-prompt") + 1]
    assert fc.agent_file("00")[0] == "opus" and fc.agent_file("01")[0] == "haiku"


def test_cycle_translation_goes_to_the_translator(monkeypatch):
    monkeypatch.setattr(fc.translator, "translate_titles", lambda titles, runner, exe: ({titles[0]: "한글"}, "안티그래비티"))
    assert fc.translate_news(["Title one"]) == {"Title one": "한글"}
