"""서류·번역 업무의 대체 근무.

- 백오피스 서류작업은 코덱스가 맡는다. 코덱스 한도 오류면 Claude 서류직원(22~25)이 대신한다.
- 번역은 안티그래비티가 맡는다. 남은 토큰이 5% 미만이면 Claude 가 인수하고 텔레그램으로 알린다(translator.py).
- Claude 서류직원은 프로젝트 밖 빈 폴더에서 웹 검색·페이지 읽기만 갖고 돈다. 3시간에 한 번, Claude 사용률 85% 미만일 때만.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import antigravity_team as ag  # noqa: E402
import usage  # noqa: E402
from common import DATA, ROOT, load_json, save_json  # noqa: E402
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
    return load_json(book(), {}) or {}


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


def hand_over(remaining: int, until: float, send=None) -> None:
    if read().get("active"):
        return
    save_json(book(), {"active": True, "since": time.time(), "until": until, "remaining": remaining, "last_run": 0})
    (send or notify)("\n".join([
        "🔁 주인님, 안티그래비티 토큰이 5% 미만이라 번역 업무를 인수인계했습니다.",
        f"남은 양 {remaining}% · 갱신 예정 {usage.when_kst(until)} (한국시간)",
        "인수: Claude 번역 담당(haiku)",
        "안티그래비티는 갱신 때까지 부르지 않습니다. 추가 결제는 하지 않았습니다.",
        "Claude 토큰을 아끼려고 번역은 3시간에 한 번만 합니다.",
    ]))


def active(now: float | None = None, send=None) -> bool:
    """인수인계 중인가. 갱신 시각이 지났으면 안티그래비티에게 돌려준다."""
    h = read()
    if not h.get("active"):
        return False
    if (now or time.time()) < float(h.get("until", 0)):
        return True
    save_json(book(), {**h, "active": False})
    (send or notify)("🔁 주인님, 안티그래비티 토큰이 갱신되어 번역 업무를 돌려보냈습니다.")
    return False


def agent_rules(role: str) -> str:
    text = (ROOT / ".claude" / "agents" / f"{AGENT_FILES[role]}.md").read_text(encoding="utf-8")
    return text.split("---", 2)[-1].strip()


def claude_command(exe: str, role: str, prompt: str) -> list[str]:
    return [exe, "-p", prompt, "--model", CLERK_MODEL, "--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch", "WebFetch",
            "--strict-mcp-config", "--append-system-prompt", agent_rules(role)]


def claude_clerks(cutoff: str | None = None, runner=subprocess.run, exe: str | None = None, now: float | None = None) -> dict:
    import web_control
    now = now or time.time()
    h = read()
    if now - float(h.get("last_run", 0)) < MIN_GAP:
        return {"ok": False, "items": 0, "reason": "Claude 서류직원은 3시간에 한 번만 일합니다."}
    windows = (load_json(usage.cache(), {}) or {}).get("windows") or {}
    if any(w.get("utilization", 0) >= CLAUDE_CEILING and w.get("resetsAt", 0) > now for w in windows.values()):
        return {"ok": False, "items": 0, "reason": "Claude 토큰을 매매에 남겨 두려고 서류작업을 건너뜁니다."}
    exe = exe or web_control.claude_binary()
    if not exe:
        return {"ok": False, "items": 0, "reason": "claude 명령을 찾지 못했습니다."}
    save_json(book(), {**h, "last_run": now})
    env = {k: v for k, v in web_control.claude_env().items() if not k.startswith(("TOSS", "TELEGRAM"))}
    start, end = ag.window(cutoff)
    ag.SANDBOX.mkdir(parents=True, exist_ok=True)
    items = []
    for job in ag.assignments():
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
    return {"ok": bool(items), "items": ag.merge(items, end) if items else 0, "by": "claude"}


def backoffice(cutoff: str | None = None, runner=subprocess.run) -> dict:
    """서류작업 한 번: 코덱스가 맡고, 코덱스가 한도에 걸리면 Claude 서류직원(22~25)."""
    import codex_team
    out = codex_team.clerks(cutoff, runner=runner)
    if not out.get("quota"):
        return out
    return claude_clerks(cutoff, runner=runner)
