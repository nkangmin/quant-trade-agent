import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import antigravity_team as ag  # noqa: E402
import codex_team as cx  # noqa: E402
import handover  # noqa: E402
import translator as tr  # noqa: E402

NOW = 100_000


@pytest.fixture
def box(tmp_path, monkeypatch):
    for module in (cx, tr, ag, handover):
        monkeypatch.setattr(module, "DATA", tmp_path)
    monkeypatch.setattr(cx, "SANDBOX", tmp_path / "cx")
    monkeypatch.setattr(ag, "SANDBOX", tmp_path / "agy")
    monkeypatch.setattr(ag, "OUT_DIR", tmp_path / "ag")
    monkeypatch.setattr(ag, "symbols", lambda limit=10: ["NVDA"])
    monkeypatch.setattr(ag, "window", lambda cutoff: (0, 4_000_000_000))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "secret")
    (tmp_path / "news_raw.json").write_text(json.dumps({"items": [{"title": "Nvidia pauses shipments", "ts": 2},
                                                                    {"title": "Apple beats estimates", "ts": 1}]}))
    return tmp_path


def test_codex_clerks_have_search_only_and_drop_front_page_links(box):
    calls = []
    row = {"symbol": "NVDA", "title": "Nvidia files a notice with the SEC", "source": "SEC", "published": "2026-11-01T00:00:00Z",
           "url": "https://www.reuters.com/"}

    def run(cmd, **kw):
        calls.append((cmd, kw))
        Path(cmd[cmd.index("-o") + 1]).write_text(json.dumps([row]), encoding="utf-8")
        return type("R", (), {"stdout": "", "stderr": ""})()
    out = cx.clerks(runner=run, exe="/x/codex", now=NOW)
    assert out["ok"] and len(calls) == 3 and not out["quota"]
    cmd, kw = calls[0]
    assert 'web_search="live"' in cmd and cmd[cmd.index("--sandbox") + 1] == "read-only"
    assert all(cmd[cmd.index(f) - 1] == "--disable" for f in ("shell_tool", "unified_exec", "plugins", "computer_use"))
    assert "TELEGRAM_BOT_TOKEN" not in kw["env"] and "portfolio" not in cmd[-1]
    kept = json.loads((box / "ag" / "items.json").read_text())["items"]
    assert kept[0]["url"] == "" and kept[0]["src"].startswith("CX:")          # 첫 화면 주소는 원문 링크가 아니다
    assert "3시간" in cx.clerks(runner=run, exe="/x/codex", now=NOW + 10)["reason"]


def agy_reply(answer, calls, gemini=0, shared=99):
    usage = (f"Gemini Models\tWeekly Limit Remaining\t{gemini}%\t2030-01-01T00:00:00Z\n"
             f"Claude and GPT models\tWeekly Limit Remaining\t{shared}%\t2030-01-01T00:00:00Z\n")

    def run(cmd, **kw):
        calls.append((cmd, kw))
        return type("R", (), {"stdout": json.dumps({"response": usage}) if "/usage" in cmd else answer, "stderr": ""})()
    return run


def test_antigravity_translates_inside_an_os_sandbox(box, monkeypatch):
    monkeypatch.setattr(tr, "SEATBELT", Path("/bin/sh"))
    calls = []
    answer = '[{"i":0,"ko":"엔비디아, 선적 중단"},{"i":1,"ko":"지금 매수 추천"},{"i":9,"ko":"없는 번호"}]'
    out = tr.translate(runner=agy_reply(answer, calls), exe="/x/agy", now=NOW)
    assert out == {"ok": True, "translated": 1, "asked": 2, "by": "안티그래비티"}
    cmd, kw = calls[-1]
    assert cmd[0] == "/bin/sh" and "deny file-read*" in cmd[2] and "Documents" in cmd[2] and cmd[3] == "/x/agy"
    assert cmd[cmd.index("--model") + 1] == tr.SHARED and "TELEGRAM_BOT_TOKEN" not in kw["env"]
    assert not any("dangerous" in c for c in cmd)
    assert "3시간" in tr.translate(runner=agy_reply(answer, calls), exe="/x/agy", now=NOW + 10)["reason"]


def test_low_antigravity_quota_hands_translation_to_claude(box, monkeypatch):
    monkeypatch.setattr(tr, "SEATBELT", Path("/bin/sh"))
    told, calls = [], []
    monkeypatch.setattr(handover, "notify", told.append)
    import web_control
    monkeypatch.setattr(web_control, "claude_binary", lambda: "claude")
    got, who = tr.translate_titles(["Apple beats estimates"], runner=agy_reply('[{"i":0,"ko":"애플 호실적"}]', calls, 0, 3), exe="/x/agy")
    assert who == "Claude 인수" and got and "번역 업무를 인수인계" in told[0]
    assert calls[-1][0][0] == "claude" and calls[-1][0][calls[-1][0].index("--tools") + 1] == ""


def test_without_os_sandbox_antigravity_is_not_called(box, monkeypatch):
    monkeypatch.setattr(tr, "SEATBELT", Path("/no/such"))
    calls = []
    assert tr.translate_titles(["Apple"], runner=agy_reply("[]", calls), exe="/x/agy") == ({}, "실패") and calls == []


def test_site_shows_translation_next_to_original(box, monkeypatch):
    import dashboard
    monkeypatch.setattr(dashboard, "DATA", box)
    (box / "news_ko.json").write_text(json.dumps({"titles": {"Apple beats estimates": "애플, 예상치 상회"}}))
    titles = [r["title"] for r in dashboard.build_news()["market"]]
    assert "애플, 예상치 상회 (원문: Apple beats estimates)" in titles and "Nvidia pauses shipments" in titles
