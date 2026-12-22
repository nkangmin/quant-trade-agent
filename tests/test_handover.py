import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import antigravity_team as ag  # noqa: E402
import handover  # noqa: E402

@pytest.fixture
def box(tmp_path, monkeypatch):
    monkeypatch.setattr(handover, "DATA", tmp_path)
    monkeypatch.setattr(ag, "DATA", tmp_path)
    monkeypatch.setattr(ag, "OUT_DIR", tmp_path / "ag")
    monkeypatch.setattr(ag, "SANDBOX", tmp_path / "box")
    monkeypatch.setattr(ag, "symbols", lambda limit=10: ["NVDA"])
    monkeypatch.setattr(handover.usage, "cache", lambda: tmp_path / "usage.json")
    monkeypatch.setattr(handover.usage, "DATA", tmp_path)             # 호출 기록도 실제 data/ 에 남기지 않는다
    import codex_team
    monkeypatch.setattr(codex_team, "DATA", tmp_path)
    monkeypatch.setattr(handover, "notify", lambda *a, **k: None)     # 진짜 텔레그램은 보내지 않는다
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "secret")
    import web_control
    monkeypatch.setattr(web_control, "claude_binary", lambda: "claude")
    monkeypatch.setattr(ag, "agy_binary", lambda: None)               # 진짜 agy 는 부르지 않는다
    return tmp_path


def test_backoffice_falls_back_to_restricted_claude_clerks(box, monkeypatch, tmp_path):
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
    assert len(clerks) == 3                                                # 코덱스 몫(일정)까지 Claude 가 맡는다
    for cmd, kw in clerks:
        assert cmd[cmd.index("--tools") + 1] == "WebSearch,WebFetch" and kw["cwd"] == str(ag.SANDBOX)
        assert "TELEGRAM_BOT_TOKEN" not in kw["env"] and not any(c.startswith("--") and ("dangerous" in c or "skip-perm" in c) for c in cmd)
    n = len(calls)
    handover.backoffice(runner=runner)
    assert len(calls) == n                                                 # 코덱스는 오늘 휴무, Claude 는 3시간 간격


def test_codex_gets_only_the_calendar_and_claude_the_rest(box, monkeypatch, tmp_path):
    import codex_team
    monkeypatch.setattr(codex_team, "DATA", tmp_path)
    monkeypatch.setattr(codex_team, "SANDBOX", tmp_path / "cx")
    monkeypatch.setattr(codex_team, "binary", lambda: "/x/codex")
    monkeypatch.setattr(ag, "window", lambda cutoff: (0, 4_000_000_000))
    row = {"symbol": "NVDA", "source": "SEC", "published": "2026-11-01T00:00:00Z"}
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        title = f"Nvidia schedule notice number {len(calls)}"
        if cmd[0] == "/x/codex":
            Path(cmd[cmd.index("-o") + 1]).write_text(json.dumps([{**row, "title": title}]), encoding="utf-8")
            return type("R", (), {"stdout": "", "stderr": ""})()
        return type("R", (), {"stdout": json.dumps([{**row, "title": title}]), "stderr": ""})()
    out = handover.backoffice(runner=runner)
    assert [c[0] for c in calls] == ["/x/codex", "claude", "claude"] and "calendar-clerk" in calls[0][-1]
    assert "news-clerk" in calls[1][2] and "community-clerk" in calls[2][2]
    assert out == {"ok": True, "items": 3, "by": "codex+claude"}           # 두 쪽 결과가 서로 덮어쓰지 않는다


@pytest.mark.parametrize("key,reply,who", [(True, "ok", "Gemini"), (False, "ok", "Claude"), (True, "fail", "Claude")])
def test_translation_uses_gemini_and_falls_back_to_claude(box, monkeypatch, key, reply, who):
    answer = '[{"i":0,"ko":"애플 호실적"}]'

    def generate(prompt, **kw):
        assert key
        if reply == "fail":
            raise handover.gemini_client.GeminiError("x", "quota")
        return answer
    monkeypatch.setattr(handover.gemini_client, "available", lambda: key)
    monkeypatch.setattr(handover.gemini_client, "generate", generate)
    calls = []
    runner = lambda cmd, **kw: calls.append((cmd, kw)) or type("R", (), {"stdout": answer})()   # noqa: E731
    got, by = handover.translate_titles(["Apple beats estimates"], runner=runner)
    assert got == {"Apple beats estimates": "애플 호실적"} and by == who and len(calls) == (who == "Claude")
    for cmd, kw in calls:
        assert cmd[cmd.index("--tools") + 1] == "" and "TELEGRAM_BOT_TOKEN" not in kw["env"]


def test_news_translation_is_stored_once_per_three_hours(box, monkeypatch, tmp_path):
    import translator
    monkeypatch.setattr(translator, "DATA", tmp_path)
    (tmp_path / "news_raw.json").write_text(json.dumps({"items": [{"title": "Apple beats estimates", "ts": 1}]}))
    monkeypatch.setattr(handover, "translate_titles", lambda titles, *a: ({titles[0]: "애플 호실적"}, "Gemini"))
    assert handover.translate_news(now=100_000)["translated"] == 1
    assert json.loads((tmp_path / "news_ko.json").read_text())["titles"] == {"Apple beats estimates": "애플 호실적"}
    assert "3시간" in handover.translate_news(now=100_010)["reason"]


def test_clerks_wait_when_claude_budget_is_tight(box, tmp_path):
    (tmp_path / "usage.json").write_text(json.dumps({"windows": {"five_hour": {"utilization": 0.9, "resetsAt": 9e9}}}))
    assert "매매에 남겨" in handover.claude_clerks(runner=lambda *a, **k: pytest.fail("호출 금지"))["reason"]


def test_gemini_analysis_roles_get_pro_and_enough_output_room(monkeypatch):
    import llm_router
    for task in ("corpus_macro", "event_parse", "hypothesis", "red_team_gemini"):
        assert llm_router.CHAINS[task][0] == ("gemini", "pro")
    gc, seen = handover.gemini_client, {}
    monkeypatch.setattr(gc, "api_key", lambda: "k")
    reply = {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}
    gc.generate("x", tier="pro", http=lambda url, **kw: seen.update(kw) or type("R", (), {"status_code": 200, "json": lambda self: reply})())
    assert seen["json"]["generationConfig"]["maxOutputTokens"] >= 8192 and seen["timeout"][1] >= 120


def _row(role):
    return {"symbol": "NVDA", "title": f"{role} headline number one", "src": "X:s", "ts": 1.0, "kind": "news", "scout": role, "url": ""}


def _wire(monkeypatch, codex, agy, claude):
    """가족별 결과를 흉내 낸다. 각 함수는 받은 roles 를 기록한다."""
    import codex_team
    calls = []
    monkeypatch.setattr(codex_team, "clerks", lambda cutoff, runner=None, save=True: calls.append(("codex", None)) or codex)
    monkeypatch.setattr(ag, "collect", lambda cutoff, runner=None, roles=None, save=True: calls.append(("antigravity", roles)) or agy(roles))
    monkeypatch.setattr(handover, "claude_clerks", lambda cutoff, runner=None, roles=None, save=True: calls.append(("claude", roles)) or claude(roles))
    monkeypatch.setattr(ag, "merge", lambda rows, end: len(rows))
    monkeypatch.setattr(ag, "window", lambda cutoff: (0, 1))
    return calls


def test_plan_picks_first_available_family_per_role():
    assert handover.plan() == {"calendar-clerk": "codex", "link-clerk": "codex", "news-clerk": "antigravity", "community-clerk": "antigravity"}
    got = handover.plan({"codex"})
    assert got["calendar-clerk"] == "antigravity" and got["news-clerk"] == "antigravity"
    got = handover.plan({"codex", "antigravity"})
    assert set(got.values()) == {"claude"}
    assert set(handover.plan({"codex", "antigravity", "claude"}).values()) == {""}
    assert handover.CHAINS["news-clerk"][0] != "codex" and "news-clerk" not in __import__("codex_team").ROLES   # 코덱스는 가장 쉬운 일만


def test_codex_quota_hands_only_its_roles_to_antigravity(box, monkeypatch):
    cx = {"ok": False, "rows": [], "quota": True, "reason": "코덱스 한도"}
    calls = _wire(monkeypatch, cx, lambda roles: {"ok": True, "rows": [_row(r) for r in roles], "quota": False},
                  lambda roles: {"ok": True, "rows": [_row(r) for r in roles]})
    out = handover.backoffice()
    assert out["ok"] and out["by"] == "antigravity" and out["items"] == 4
    assert [c[0] for c in calls] == ["codex", "antigravity"]                  # Claude 토큰은 쓰지 않는다
    assert set(calls[1][1]) == set(ag.TEAM)


def test_antigravity_quota_midway_leaves_only_undone_roles_for_claude(box, monkeypatch):
    cx = {"ok": True, "rows": [_row("calendar-clerk"), _row("link-clerk")], "quota": False}
    calls = _wire(monkeypatch, cx, lambda roles: {"ok": True, "rows": [_row("news-clerk")], "quota": True},
                  lambda roles: {"ok": True, "rows": [_row(r) for r in roles]})
    out = handover.backoffice()
    assert out["by"] == "codex+antigravity+claude" and out["items"] == 4
    assert calls[-1] == ("claude", ["community-clerk"])


def test_everything_unavailable_returns_not_ok_without_orders(box, monkeypatch):
    gone = {"ok": False, "rows": [], "quota": True, "reason": "없음"}
    calls = _wire(monkeypatch, gone, lambda roles: gone, lambda roles: {"ok": False, "rows": [], "reason": "Claude 토큰을 남겨 둠"})
    out = handover.backoffice()
    assert out["ok"] is False and out["items"] == 0 and "Claude" in out["reason"]


def test_antigravity_resting_after_handover_skips_to_claude(box, monkeypatch):
    cx = {"ok": True, "rows": [_row("calendar-clerk"), _row("link-clerk")], "quota": False}
    calls = _wire(monkeypatch, cx, lambda roles: pytest.fail("쉬는 중인 안티그래비티를 불렀다"),
                  lambda roles: {"ok": True, "rows": [_row(r) for r in roles]})
    monkeypatch.setattr(handover, "active", lambda now=None, send=None: True)
    assert handover.backoffice()["by"] == "codex+claude" and calls[-1][1] == ["news-clerk", "community-clerk"]


def test_router_translate_falls_antigravity_gemini_claude_in_order(box, monkeypatch):
    import llm_router
    assert [f for f, _ in llm_router.CHAINS["translate"]] == ["antigravity", "gemini", "claude"]
    assert [f for f, _ in llm_router.CHAINS["clerical"]] == ["antigravity", "claude"]
    assert "codex" not in {f for c in llm_router.CHAINS.values() for f, _ in c}       # 코덱스는 라우터 밖(가장 쉬운 서류 전용)
    monkeypatch.setattr(handover.usage, "family_file", lambda: box / "llm_usage.json")
    tried = []

    def dead(prompt, tier):
        tried.append("antigravity")
        e = RuntimeError("limit")
        e.kind = "quota"
        raise e

    def gem(prompt, tier):
        tried.append("gemini")
        raise TimeoutError

    out = llm_router.route("translate", "x", {"antigravity": dead, "gemini": gem, "claude": lambda p, t: tried.append("claude") or "한글"})
    assert out["ok"] and out["family"] == "claude" and tried == ["antigravity", "gemini", "claude"]
    tried.clear()                                    # 이제 두 가족은 쿨다운 중이라 곧장 Claude 로 간다
    out = llm_router.route("translate", "x", {"antigravity": dead, "gemini": gem, "claude": lambda p, t: tried.append("claude") or "한글"})
    assert tried == ["claude"] and out["family"] == "claude"


ANSWER = '[{"i":0,"ko":"애플 호실적"}]'


def _agy(monkeypatch, tmp_path, pct=80):
    import translator
    monkeypatch.setattr(translator, "SEATBELT", tmp_path)                        # 존재하는 경로
    monkeypatch.setattr(handover, "quota", lambda exe, runner, group="Gemini": (pct, 9e9))
    monkeypatch.setattr(handover.gemini_client, "available", lambda: True)


@pytest.mark.parametrize("entry", ["handover", "translator"])
def test_both_translation_entry_points_share_one_chain(box, monkeypatch, tmp_path, entry):
    import translator
    _agy(monkeypatch, tmp_path)
    monkeypatch.setattr(handover.gemini_client, "generate", lambda *a, **k: ANSWER)
    cmds = []
    runner = lambda cmd, **kw: cmds.append(cmd) or type("R", (), {"stdout": "", "stderr": "RESOURCE_EXHAUSTED"})()   # noqa: E731
    fn = {"handover": handover, "translator": translator}[entry].translate_titles
    got, who = fn(["Apple beats estimates"], runner=runner, exe="/x/agy")
    assert who == "Gemini" and cmds[0][0] == str(translator.SEATBELT) and "(deny file-read*" in cmds[0][2]
    book = json.loads((tmp_path / "llm_usage.json").read_text())
    assert book["antigravity"]["quota_hits"] == 1 and book["gemini"]["ok"] == 1 and book["gemini"]["fallbacks_in"] == 1


def test_low_antigravity_quota_notifies_in_house_format_then_recovers(box, monkeypatch, tmp_path):
    _agy(monkeypatch, tmp_path, pct=2)
    monkeypatch.setattr(handover.gemini_client, "generate", lambda *a, **k: ANSWER)
    sent = []
    monkeypatch.setattr(handover, "notify", sent.append)
    got, who = handover.translate_titles(["Apple beats estimates"], runner=lambda *a, **k: pytest.fail("agy 호출 금지"),
                                         exe="/x/agy", now=100.0)
    assert who == "Gemini" and len(sent) == 1
    assert "주인님" in sent[0] and "Antigravity Pro 잔량 부족으로 Gemini API / Claude 대체 경로가 가동 중입니다." in sent[0]
    assert handover.active(now=1e10) is False and "복귀" in sent[1]


def test_translation_never_uses_claude_at_85_percent(box, monkeypatch, tmp_path):
    (tmp_path / "usage.json").write_text(json.dumps({"windows": {"seven_day": {"utilization": 0.85, "resetsAt": 9e9}}}))
    monkeypatch.setattr(handover.gemini_client, "available", lambda: False)
    assert handover.translate_titles(["x"], runner=lambda *a, **k: pytest.fail("호출 금지"))[1] == "실패"
