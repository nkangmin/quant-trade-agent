"""서류·번역 업무의 대체 근무.

- 백오피스 서류작업은 역할별 대체 순서(CHAINS)로 맡는다: 일정·링크는 코덱스(무료라 가장 쉬운 일만) → 안티그래비티 Pro → Claude 22~25,
  기사·게시글은 안티그래비티 Pro → Claude. 앞 가족이 한도·미설치면 못 한 역할만 다음 가족이 이어받는다.
- 번역은 안티그래비티 Pro → Gemini API → Claude haiku 순이다(translate_titles). 안티그래비티 잔량이 5% 미만이면 텔레그램으로 알린다.
- Claude 서류직원은 프로젝트 밖 빈 폴더에서 웹 검색·페이지 읽기만 갖고 돈다. 3시간에 한 번, Claude 사용률 85% 미만일 때만.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import antigravity_team as ag  # noqa: E402
import gemini_client  # noqa: E402
import usage  # noqa: E402
from client_comms import compose, header, section, status_tag  # noqa: E402
from common import DATA, ROOT, is_paper, load_json, save_json, solo_claude  # noqa: E402
from safety import notify  # noqa: E402

LOW_PCT = 5            # 남은 양이 이 값 미만이면 인수인계
MIN_GAP = 3 * 3600
CLAUDE_CEILING = 0.85
CLERK_MODEL = "sonnet"     # 2026-11-27 시험: haiku 는 3회 모두 빈손, sonnet 은 페이지를 열어 20건 확인
# 검색 결과에는 게시 시각이 잘 안 보여 빈손이 되기 쉽다. 날짜만 확인되면 정오(UTC)로 적게 하되, 날짜를 지어내지는 못하게 한다.
CLAUDE_NOTE = ("\nIf the search result or page shows only the publication date, use that date with T12:00Z. "
               "Dates visible in a URL or headline snippet count. Never invent a date; skip items with no visible date.")
AGENT_FILES = {"news-clerk": "22_news_clerk", "community-clerk": "23_community_clerk",
               "calendar-clerk": "24_calendar_clerk", "link-clerk": "25_link_clerk"}


def book() -> Path:
    return DATA / "handover.json"


def read() -> dict:
    h = load_json(book(), {}) or {}
    if solo_claude():          # 외부 AI 를 안 쓰므로 남아 있는 인수인계 상태는 의미가 없다
        h.pop("active", None)
    return h


def parse_quota(stdout: str, group: str = "Gemini") -> tuple[int, float] | None:
    """(남은 %, 갱신 epoch). 그 모델 묶음에서 가장 적게 남은 창."""
    try:
        text = str(json.loads(stdout).get("response", ""))
    except (ValueError, AttributeError):
        return None
    rows = re.findall(rf"^{re.escape(group)}[^\t\n]*\t[^\t\n]*\t(\d+)%\t(\S+)", text, re.M)
    if not rows:
        return None
    pct, reset = min(rows, key=lambda r: int(r[0]))
    try:
        return int(pct), datetime.fromisoformat(reset.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def quota(exe: str, runner=subprocess.run, group: str = "Gemini") -> tuple[int, float] | None:
    ag.SANDBOX.mkdir(parents=True, exist_ok=True)
    try:
        r = runner([exe, "-p", "/usage", "--output-format", "json", "--sandbox", "--print-timeout", "40s"], cwd=str(ag.SANDBOX),
                   capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except (subprocess.SubprocessError, OSError):
        return None
    return parse_quota(r.stdout or "", group)


def _message(title: str, *blocks: str) -> str:
    import modes
    return compose(header(title, paper=is_paper(), pod=f"{modes.PODS[modes.get_pod()]['ko']} pod"), *blocks)


def hand_over(remaining: int, until: float, send=None) -> None:
    if read().get("active"):
        return
    save_json(book(), {"active": True, "since": time.time(), "until": until, "remaining": remaining, "last_run": 0})
    (send or notify)(_message(
        "번역 업무 대체 통지",
        f"주인님, {status_tag('주의')} Antigravity Pro 잔량 부족으로 Gemini API / Claude 대체 경로가 가동 중입니다.",
        section("대체 순서", "Antigravity Pro → Gemini API → Claude (haiku)", "Gemini 키가 없거나 실패하면 Claude 가 맡습니다"),
        section("현황", f"잔량 {remaining}% · 갱신 예정 {usage.when_kst(until)} KST"),
        section("유의", "갱신 전까지 Antigravity 는 호출하지 않습니다", "번역은 3시간에 한 번 수행합니다", "추가 결제는 하지 않았습니다")))


def active(now: float | None = None, send=None) -> bool:
    """인수인계 중인가. 갱신 시각이 지났으면 안티그래비티에게 돌려준다."""
    h = read()
    if not h.get("active"):
        return False
    if (now or time.time()) < float(h.get("until", 0)):
        return True
    save_json(book(), {**h, "active": False})
    (send or notify)(_message("번역 업무 복귀 통지",
                              f"주인님, {status_tag('정상')} Antigravity 갱신 시각이 지나 번역 업무를 복귀시켰습니다."))
    return False


def agent_rules(role: str) -> str:
    text = (ROOT / ".claude" / "agents" / f"{AGENT_FILES[role]}.md").read_text(encoding="utf-8")
    return text.split("---", 2)[-1].strip()


def claude_command(exe: str, role: str, prompt: str) -> list[str]:
    return [exe, "-p", prompt, "--model", CLERK_MODEL, "--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch", "WebFetch",
            "--strict-mcp-config", "--append-system-prompt", agent_rules(role)]


def claude_tight(now: float) -> bool:
    """Claude 토큰을 매매에 남겨 둬야 하는가."""
    windows = (load_json(usage.cache(), {}) or {}).get("windows") or {}
    return any(w.get("utilization", 0) >= CLAUDE_CEILING and w.get("resetsAt", 0) > now for w in windows.values())


def claude_clerks(cutoff: str | None = None, runner=subprocess.run, exe: str | None = None, now: float | None = None,
                  roles: list[str] | None = None, save: bool = True) -> dict:
    import web_control
    now = now or time.time()
    h = read()
    if now - float(h.get("last_run", 0)) < MIN_GAP:
        return {"ok": False, "items": 0, "reason": "Claude 서류직원은 3시간에 한 번만 일합니다."}
    if claude_tight(now):
        return {"ok": False, "items": 0, "reason": "Claude 토큰을 매매에 남겨 두려고 서류작업을 건너뜁니다."}
    exe = exe or web_control.claude_binary()
    if not exe:
        return {"ok": False, "items": 0, "reason": "claude 명령을 찾지 못했습니다."}
    save_json(book(), {**h, "last_run": now})
    env = {k: v for k, v in web_control.claude_env().items() if not k.startswith(("TOSS", "TELEGRAM"))}
    start, end = ag.window(cutoff)
    ag.SANDBOX.mkdir(parents=True, exist_ok=True)
    items = []
    for job in [j for j in ag.assignments() if roles is None or j["role"] in roles]:
        prompt = ag.prompt_for(job["role"], job["symbols"], start, end, job["focus"]) + CLAUDE_NOTE
        try:
            r = runner(claude_command(exe, job["role"], prompt), cwd=str(ag.SANDBOX), env=env, capture_output=True, text=True,
                       timeout=420, stdin=subprocess.DEVNULL)
        except (subprocess.SubprocessError, OSError) as e:
            print(f"{job['role']}: 실패 {type(e).__name__}", file=sys.stderr)
            continue
        got = ag.parse_items(r.stdout or "", start, end, job["role"])
        items += [{**i, "src": "CL:" + i["src"][3:]} for i in got]
    items = ag.drop_dead_links(items)
    if not save:
        return {"ok": bool(items), "rows": items, "by": "claude"}
    return {"ok": bool(items), "items": ag.merge(items, end) if items else 0, "by": "claude"}


# 역할별 대체 순서(앞이 우선). 코덱스(무료)는 가장 쉬운 일정·링크만, 안티그래비티 Pro 는 기사·게시글까지, Claude 는 마지막 보루.
CHAINS = {"calendar-clerk": ("codex", "antigravity", "claude"), "link-clerk": ("codex", "antigravity", "claude"),
          "news-clerk": ("antigravity", "claude"), "community-clerk": ("antigravity", "claude")}


FAMILIES = ("codex", "antigravity", "claude")


def plan(unavailable: set[str] | frozenset = frozenset()) -> dict[str, str]:
    """역할 → 담당. 쓸 수 없는(한도·미설치·인수인계 중) 가족을 건너뛰고 대체 순서의 첫 번째를 고른다. 모두 막히면 빈 문자열."""
    return {r: next((f for f in chain if f not in unavailable), "") for r, chain in CHAINS.items()}


def backoffice(cutoff: str | None = None, runner=subprocess.run) -> dict:
    """서류작업 한 번. 가족을 순서대로(FAMILIES) 돌리며, 한도·미설치로 못 한 역할만 다음 가족이 이어받는다. 결과는 한 번만 합친다."""
    import codex_team
    pending = list(ag.TEAM)
    rows, by, last_reason = [], [], ""
    for fam in ("claude",) if solo_claude() else ("codex", "antigravity", "claude"):
        roles = [r for r in pending if CHAINS[r][0] == fam or (fam in CHAINS[r] and r in pending)]
        if not roles:
            continue
        if fam == "antigravity" and active():
            continue                                   # 안티그래비티 토큰이 5% 미만이면 갱신 때까지 쉰다
        if fam == "codex":
            roles = [r for r in roles if r in codex_team.ROLES]
            out = codex_team.clerks(cutoff, runner=runner, save=False) if roles else {}
        elif fam == "antigravity":
            out = ag.collect(cutoff, runner=runner, roles=roles, save=False)
        else:
            out = claude_clerks(cutoff, runner=runner, roles=roles, save=False)
        got = out.get("rows", [])
        rows += got
        if got:
            by.append(fam)
        last_reason = out.get("reason") or last_reason
        done = {i["scout"] for i in got}
        if out.get("quota"):
            pending = [r for r in pending if r not in done and r not in (roles if fam == "claude" else [])] if roles else pending
            continue                                   # 못 한 역할은 다음 가족에게
        pending = [r for r in pending if r not in roles]
    if not rows:
        return {"ok": False, "items": 0, "reason": last_reason or "받은 항목이 없습니다."}
    return {"ok": True, "items": ag.merge(rows, ag.window(cutoff)[1]), "by": "+".join(by)}


def translate_titles(titles: list[str], runner=subprocess.run, http=None, now: float | None = None,
                     exe: str | None = None) -> tuple[dict[str, str], str]:
    """(번역, 담당). 모든 번역 진입점이 쓰는 하나의 순서: 안티그래비티 Pro(격리 실행, 잔량 5% 이상) → Gemini API flash
    (키가 있고 쿨다운 아님) → Claude haiku(사용률 85% 미만). 시도마다 usage.record_call 로 기록한다. 지시문·검사는 translator 것을 쓴다."""
    import translator
    import web_control
    if not titles:
        return {}, "없음"
    prompt = translator.prompt_for(titles)

    def done(family: str, model: str, got: dict, kind: str = "") -> bool:
        usage.record_call(family, model, bool(got), "" if got else kind or "error",
                          fallback_from="antigravity" if got and family != "antigravity" else "", now=now)
        return bool(got)

    exe = exe or ag.agy_binary()
    if exe and translator.SEATBELT.exists() and usage.family_available("antigravity", now) and not active(now):
        model = translator.pick_model(exe, runner)
        if model:
            env = {k: os.environ[k] for k in ("HOME", "USER", "LANG") if k in os.environ}
            env["PATH"] = "/usr/bin:/bin"
            ag.SANDBOX.mkdir(parents=True, exist_ok=True)
            got, kind = {}, ""
            try:
                r = runner(translator.agy_command(exe, prompt, model), cwd=str(ag.SANDBOX), env=env, capture_output=True, text=True,
                           timeout=240, stdin=subprocess.DEVNULL)
                got = translator.parse(r.stdout or "", titles)
                kind = "quota" if "RESOURCE_EXHAUSTED" in (getattr(r, "stderr", "") or "") else ""
            except (subprocess.SubprocessError, OSError) as e:
                kind = "timeout" if isinstance(e, subprocess.TimeoutExpired) else "error"
            if done("antigravity", model, got, kind):
                return got, "안티그래비티"
    if gemini_client.available() and usage.family_available("gemini", now):
        usage.note_gemini_call(now)
        got, kind = {}, ""
        try:
            got = translator.parse(gemini_client.generate(prompt, tier="flash", http=http), titles)
        except gemini_client.GeminiError as e:
            kind = e.kind
            print(f"번역: Gemini 실패 [{e.kind}]", file=sys.stderr)
        if done("gemini", "gemini:flash", got, kind):
            return got, "Gemini"
    claude = web_control.claude_binary()
    if claude and not claude_tight(now or time.time()):
        ag.SANDBOX.mkdir(parents=True, exist_ok=True)
        env = {k: v for k, v in web_control.claude_env().items() if not k.startswith(("TOSS", "TELEGRAM", "GEMINI"))}
        got, kind = {}, ""
        try:
            r = runner([claude, "-p", prompt, "--model", "haiku", "--tools", "", "--strict-mcp-config"], cwd=str(ag.SANDBOX),
                       env=env, capture_output=True, text=True, timeout=240, stdin=subprocess.DEVNULL)
            got = translator.parse(r.stdout or "", titles)
        except (subprocess.SubprocessError, OSError) as e:
            kind = "timeout" if isinstance(e, subprocess.TimeoutExpired) else "error"
        if done("claude", "claude:haiku", got, kind):
            return got, "Claude"
    return {}, "실패"


def translate_news(runner=subprocess.run, http=None, now: float | None = None) -> dict:
    """새 뉴스 제목을 번역해 translator.store() 에 쌓는다. 3시간에 한 번."""
    import translator
    now = now or time.time()
    stored = load_json(translator.store(), {}) or {}
    if now - float(stored.get("last_run", 0)) < translator.MIN_GAP:
        return {"ok": False, "reason": "3시간에 한 번만 부릅니다."}
    titles = translator.pending(stored)
    if not titles:
        return {"ok": False, "reason": "번역할 새 제목이 없습니다."}
    save_json(translator.store(), {**stored, "last_run": now})
    got, who = translate_titles(titles, runner, http, now)
    if not got:
        return {"ok": False, "reason": "번역을 받지 못했습니다."}
    merged = {**(stored.get("titles") or {}), **got}
    save_json(translator.store(), {"titles": dict(list(merged.items())[-translator.KEEP:]), "last_run": now})
    return {"ok": True, "translated": len(got), "asked": len(titles), "by": who}
