"""사이트의 'AI 토큰 남은 양' 칸. 세 도구에 남은 양을 물어본다. 묻는 것 자체는 토큰을 쓰지 않는다.

  python scripts/usage_board.py        data/usage_board.json 을 새로 쓴다

- Claude Code: `claude -p /usage` (현재 5시간 창, 주간).
- 안티그래비티: `agy -p /usage` (모델 묶음별 남은 %).
- 코덱스: `codex app-server` 의 account/rateLimits/read. 인증 파일은 읽지 않고, 계정 식별자는 저장하지 않는다.
"""
from __future__ import annotations

import json
import os
import re
import select
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import antigravity_team as ag  # noqa: E402
import codex_team  # noqa: E402
from common import solo_claude  # noqa: E402
from common import DATA, load_json, save_json  # noqa: E402

KST = timezone(timedelta(hours=9))
STALE = 60                       # 보는 사람이 있을 때만, 1분에 한 번
CACHE = Path.home() / "Library" / "Caches" / "qta-usage"
MONTHS = {m: i for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}


def board() -> Path:
    return DATA / "usage_board.json"


def window(label: str, used: float, resets: float | None) -> dict:
    used = min(max(float(used), 0), 100)
    return {"label": label, "used": round(used), "left": round(100 - used), "resets": resets}


def parse_reset(text: str, now: float) -> float | None:
    """'Nov 28 at 11:30am (Asia/Seoul)' 또는 'Dec 2 at 5am' → epoch (한국시간으로 표시된 값)."""
    m = re.search(r"([A-Z][a-z]{2}) (\d{1,2}) at (\d{1,2})(?::(\d\d))?\s*([ap]m)", text)
    if not m or m.group(1) not in MONTHS:
        return None
    hour = int(m.group(3)) % 12 + (12 if m.group(5) == "pm" else 0)
    year = datetime.fromtimestamp(now, KST).year
    when = datetime(year, MONTHS[m.group(1)], int(m.group(2)), hour, int(m.group(4) or 0), tzinfo=KST)
    if when.timestamp() < now - 86400:                 # 해를 넘긴 초기화
        when = when.replace(year=year + 1)
    return when.timestamp()


def parse_claude(stdout: str, now: float) -> list[dict]:
    try:
        text = str(json.loads(stdout).get("result", ""))
    except (ValueError, AttributeError):
        return []
    out = []
    for name, used, reset in re.findall(r"^Current ([^:\n]+): (\d+(?:\.\d+)?)% used(?: · resets ([^\n]+))?", text, re.M):
        label = "5시간 창" if name.startswith("session") else name.replace("week", "주간").replace("all models", "전체 모델")
        out.append(window(label, float(used), parse_reset(reset, now) if reset else None))
    return out


def parse_antigravity(stdout: str) -> list[dict]:
    try:
        text = str(json.loads(stdout).get("response", ""))
    except (ValueError, AttributeError):
        return []
    out = []
    for group, kind, left, reset in re.findall(r"^([^\t\n]+)\t([^\t\n]+)\t(\d+)%\t(\S+)", text, re.M):
        try:
            ts = datetime.fromisoformat(reset.replace("Z", "+00:00")).timestamp()
        except ValueError:
            ts = None
        span = "주간" if "Weekly" in kind else "5시간" if "Five" in kind else kind
        out.append(window(f"{group.replace(' Models', '').replace(' models', '').replace(' and ', '·')} · {span}", 100 - int(left), ts))
    return out


def parse_codex(result: dict) -> list[dict]:
    limits = (result or {}).get("rateLimits") or {}
    out = []
    for key in ("primary", "secondary"):
        w = limits.get(key)
        if w and w.get("usedPercent") is not None:
            minutes = int(w.get("windowDurationMins") or 0)
            label = f"{round(minutes / 1440)}일 창" if minutes >= 1440 else f"{round(minutes / 60)}시간 창"
            out.append(window(f"{label} ({limits.get('planType', '')})", w["usedPercent"], w.get("resetsAt")))
    return out


def ask_claude(runner=subprocess.run, now: float | None = None) -> list[dict]:
    import web_control
    exe = web_control.claude_binary()
    if not exe:
        return []
    CACHE.mkdir(parents=True, exist_ok=True)
    r = runner([exe, "-p", "/usage", "--output-format", "json", "--no-session-persistence"], cwd=str(CACHE), env=web_control.claude_env(),
               capture_output=True, text=True, timeout=45, stdin=subprocess.DEVNULL)
    return parse_claude(r.stdout or "", now or time.time())


def ask_antigravity(runner=subprocess.run) -> list[dict]:
    exe = ag.agy_binary()
    if not exe:
        return []
    CACHE.mkdir(parents=True, exist_ok=True)
    r = runner([exe, "-p", "/usage", "--output-format", "json", "--print-timeout", "40s"], cwd=str(CACHE), capture_output=True,
               text=True, timeout=60, stdin=subprocess.DEVNULL)
    return parse_antigravity(r.stdout or "")


_codex_model: str | None = None


ALIASES = ("fable", "opus", "sonnet", "haiku")
VERSION_EVERY = 600                  # 별칭이 가리키는 버전은 10분에 한 번 확인 (토큰 미사용)


def parse_model(stdout: str) -> str | None:
    try:
        m = re.search(r"Current model: `([^`]{3,40})`", str(json.loads(stdout).get("result", "")))
    except (ValueError, AttributeError):
        return None
    return m.group(1) if m else None


def claude_versions(runner=subprocess.run) -> dict[str, str]:
    """{별칭: 'Opus 5.5'}. `claude -p /model` 은 답만 알려주고 모델을 부르지 않는다."""
    import web_control
    exe = web_control.claude_binary()
    if not exe:
        return {}
    CACHE.mkdir(parents=True, exist_ok=True)
    out = {}
    for alias in ALIASES:
        try:
            r = runner([exe, "-p", "/model", "--model", alias, "--output-format", "json", "--no-session-persistence"], cwd=str(CACHE),
                       env=web_control.claude_env(), capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        except (subprocess.SubprocessError, OSError):
            continue
        name = parse_model(r.stdout or "")
        if name:
            out[alias] = name
    return out


def default_model(result: dict | None) -> str | None:
    rows = (result or {}).get("data") or []
    return next((str(r.get("model") or r.get("id")) for r in rows if r.get("isDefault")), None)


def ask_codex(popen=subprocess.Popen, timeout: float = 25) -> list[dict]:
    exe = codex_team.binary()
    if not exe:
        return []
    env = {k: os.environ[k] for k in ("HOME", "USER", "LANG") if k in os.environ}
    env["PATH"] = "/usr/bin:/bin"
    CACHE.mkdir(parents=True, exist_ok=True)
    p = popen([exe, "app-server"], cwd=str(CACHE), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
              stderr=subprocess.DEVNULL, text=True)
    deadline = time.time() + timeout

    def send(message):
        p.stdin.write(json.dumps(message) + "\n")
        p.stdin.flush()

    def read(want):
        while time.time() < deadline:
            if not select.select([p.stdout], [], [], 1)[0]:
                continue
            line = p.stdout.readline()
            if not line:
                return None
            j = json.loads(line)
            if j.get("id") == want:
                return j.get("result")
        return None
    try:
        send({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "qta-usage", "title": "usage", "version": "1"}}})
        read(1)
        send({"method": "initialized"})
        send({"id": 2, "method": "account/rateLimits/read"})
        windows = parse_codex(read(2))
        global _codex_model
        send({"id": 3, "method": "model/list", "params": {}})
        _codex_model = default_model(read(3)) or _codex_model
        return windows
    finally:
        p.terminate()


def ask_gemini(now: float | None = None) -> list[dict]:
    """Gemini API 는 남은 양을 알려 주지 않아, 이 프로그램이 센 오늘 호출 수를 일일 한도(GEMINI_DAILY_CALL_LIMIT)에 견준다."""
    import gemini_client
    import usage
    if not gemini_client.available():
        return []
    now = now or time.time()
    used = usage.gemini_calls_today(now) / usage.gemini_daily_limit() * 100
    return [window("일일 호출(자체 집계)", used, usage._next_kst_midnight(now))]


TOOLS = (("claude", "Claude Code", "투자팀 담당", ask_claude),
         ("gemini", "Gemini API", "분석·번역 보조", ask_gemini),
         ("antigravity", "안티그래비티", "번역 담당", ask_antigravity),
         ("codex", "코덱스", "백오피스 담당 (무료)", ask_codex))


def collect(tools=TOOLS, now: float | None = None, versions=claude_versions) -> dict:
    saved = load_json(board(), {}) or {}
    old = {t.get("key"): t for t in saved.get("tools", [])}
    models, checked = saved.get("claude_models") or {}, float(saved.get("models_ts") or 0)
    if (now or time.time()) - checked >= VERSION_EVERY or not models:
        fresh = versions()
        if fresh:
            models, checked = {**models, **fresh}, now or time.time()
    out = []
    if solo_claude():
        tools = [t for t in tools if t[0] == "claude"]
    for key, name, note, ask in tools:
        try:
            windows = ask()
        except (subprocess.SubprocessError, OSError, ValueError):
            windows = []
        if windows:
            out.append({"key": key, "name": name, "note": note, "ok": True, "windows": windows, "ts": now or time.time()})
        else:                                           # 못 읽으면 마지막 값을 '오래됨' 으로 남긴다
            last = old.get(key) or {"windows": [], "ts": None}
            out.append({"key": key, "name": name, "note": note, "ok": False, "windows": last.get("windows", []), "ts": last.get("ts")})
    result = {"ts": now or time.time(), "tools": out, "codex_model": _codex_model or saved.get("codex_model"),
              "claude_models": models, "models_ts": checked}
    try:
        import usage
        fam = usage.family_summary()
        if isinstance(fam, dict) and fam:
            result["llm_families"] = fam
    except Exception:       # noqa: BLE001  가족별 요약 실패는 보드를 막지 않는다
        pass
    save_json(board(), result)
    return result


_busy = threading.Lock()


def refresh_if_stale(now: float | None = None, start=None) -> bool:
    """오래됐으면 뒤에서 새로 묻는다. 화면 요청은 기다리지 않는다."""
    now = now or time.time()
    if now - float((load_json(board(), {}) or {}).get("ts", 0)) < STALE or not _busy.acquire(blocking=False):
        return False

    def work():
        try:
            collect()
        finally:
            _busy.release()
    (start or (lambda f: threading.Thread(target=f, daemon=True).start()))(work)
    return True


if __name__ == "__main__":
    for t in collect()["tools"]:
        print(t["name"], "확인" if t["ok"] else "읽지 못함", [(w["label"], f"남음 {w['left']}%") for w in t["windows"]])
