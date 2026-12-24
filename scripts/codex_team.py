"""코덱스(OpenAI, 무료 요금제) 백오피스: 가장 쉬운 서류작업 두 가지(일정표 옮겨 적기·원문 링크 찾기)만.

  python scripts/codex_team.py            (보통은 antigravity_team.py collect → handover.backoffice 가 부른다)

원칙
- 보내는 것은 공개 종목코드·기간뿐이다. 장부·계좌·키·전략·프로젝트 파일은 보내지 않는다.
- 터미널·파일·플러그인 도구는 모두 끄고 웹 검색만 켠다. 프로젝트 밖 빈 폴더, 낮은 추론 단계, 환경변수의 키는 넘기지 않는다.
- 의견은 받지 않고, 없는 페이지(404)와 사이트 첫 화면뿐인 링크는 버린다. 자료는 참고용이며 매매 근거가 아니다.
- 3시간에 한 번. 코덱스가 없거나 무료 한도 오류가 나면 Claude 서류직원(22~25)에게 넘긴다. 결제하지 않는다.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import antigravity_team as ag  # noqa: E402  (서류 지시문·정제·병합은 함께 쓴다)
from common import DATA, load_json, save_json  # noqa: E402
from common import solo_claude  # noqa: E402

BUNDLED = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex")
SANDBOX = Path.home() / "Library" / "Caches" / "qta-codex"
MIN_GAP = 3 * 3600
ROLES = ("calendar-clerk", "link-clerk")
OFF = ("shell_tool", "unified_exec", "plugins", "apps", "browser_use", "browser_use_external", "browser_use_full_cdp_access",
       "computer_use", "image_generation", "hooks", "multi_agent", "goals", "skill_search")
LIMIT = re.compile(r"usage limit|rate limit|not logged in|unauthorized|quota", re.I)


def book() -> Path:
    return DATA / "codex_state.json"


def binary() -> str | None:
    if solo_claude():
        return None
    return shutil.which("codex") or (str(BUNDLED) if BUNDLED.exists() else None)


def command(exe: str, prompt: str, out: Path, search: bool = True) -> list[str]:
    cmd = [exe, "exec", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config", "--ignore-rules",
           "--color", "never", "-c", 'model_reasoning_effort="low"', "-c", f'web_search="{"live" if search else "disabled"}"',
           "-o", str(out)]
    for feature in OFF:
        cmd += ["--disable", feature]
    return cmd + [prompt]


def real_links(items: list[dict]) -> list[dict]:
    """사이트 첫 화면 주소는 원문 링크가 아니므로 지운다."""
    return [{**i, "url": i["url"] if urlparse(i.get("url") or "").path.strip("/") else ""} for i in items]


def clerks(cutoff: str | None = None, runner=subprocess.run, exe: str | None = None, now: float | None = None,
           save: bool = True) -> dict:
    now = now or time.time()
    state = load_json(book(), {}) or {}
    today = date.fromtimestamp(now).isoformat()
    if state.get("blocked") == today:
        return {"ok": False, "items": 0, "quota": True, "reason": "코덱스 한도: 오늘은 쉽니다."}
    if now - float(state.get("last_run", 0)) < MIN_GAP:
        return {"ok": False, "items": 0, "reason": "코덱스 서류작업은 3시간에 한 번만 합니다."}
    exe = exe or binary()
    if not exe:
        return {"ok": False, "items": 0, "quota": True, "reason": "코덱스를 찾지 못했습니다."}
    save_json(book(), {**state, "last_run": now})
    SANDBOX.mkdir(parents=True, exist_ok=True)
    env = {k: os.environ[k] for k in ("HOME", "USER", "LANG") if k in os.environ}
    env["PATH"] = "/usr/bin:/bin"
    start, end = ag.window(cutoff)
    items, quota = [], False
    for job in [j for j in ag.assignments() if j["role"] in ROLES]:
        out = SANDBOX / f"{job['role']}.txt"
        out.unlink(missing_ok=True)
        prompt = ag.prompt_for(job["role"], job["symbols"], start, end, job["focus"])
        try:
            r = runner(command(exe, prompt, out), cwd=str(SANDBOX), env=env, capture_output=True, text=True, timeout=420,
                       stdin=subprocess.DEVNULL)
        except (subprocess.SubprocessError, OSError) as e:
            print(f"{job['role']}: 실패 {type(e).__name__}", file=sys.stderr)
            continue
        got = ag.parse_items(out.read_text(encoding="utf-8") if out.exists() else "", start, end, job["role"])
        if not got and LIMIT.search((r.stderr or "")[-2000:]):
            quota = True
            save_json(book(), {"last_run": now, "blocked": today})
            break
        items += [{**i, "src": "CX:" + i["src"][3:]} for i in real_links(got)]
    items = ag.drop_dead_links([i for i in items if i["scout"] != "link-clerk" or i["url"]])
    if not save:
        return {"ok": bool(items), "rows": items, "quota": quota, "by": "codex"}
    return {"ok": bool(items), "items": ag.merge(items, end) if items else 0, "quota": quota, "by": "codex"}


if __name__ == "__main__":
    print(json.dumps(clerks(), ensure_ascii=False))
