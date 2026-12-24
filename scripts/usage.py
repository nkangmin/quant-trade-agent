"""Claude 사용 한도(토큰) 감시.

`claude -p --output-format stream-json --verbose` 출력의 rate_limit_event 에는 창(5시간·7일)별 사용률과 초기화 시각이 들어 있다.
남은 양이 3% 미만(97% 이상 사용)이면 매매와 에이전트를 멈추고 그날 투자를 마무리한다(winddown.py).
기준 사용률은 data/usage_config.json 의 {"threshold": 0.97} 로 바꾼다.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA, ROOT, load_json, save_json  # noqa: E402

KST = timezone(timedelta(hours=9))
THRESHOLD = 0.97       # 남은 토큰 3% 미만
STALE = 600
WINDOW_KO = {"five_hour": "5시간 한도", "seven_day": "주간 한도"}


def cache() -> Path:
    return DATA / "usage.json"


def threshold() -> float:
    try:
        return min(max(float((load_json(DATA / "usage_config.json", {}) or {}).get("threshold", THRESHOLD)), 0.5), 0.99)
    except (TypeError, ValueError):
        return THRESHOLD


def parse_line(line: str) -> dict | None:
    """stream-json 한 줄에서 창별 {utilization, resetsAt, status} 를 뽑는다."""
    try:
        j = json.loads(line)
    except (ValueError, TypeError):
        return None
    info = j.get("rate_limit_info") if isinstance(j, dict) else None
    if not isinstance(info, dict) or info.get("errorCode") == "credits_required":   # 유료 모델 거절은 사용 한도가 아니다
        return None
    windows = info.get("unifiedWindows") or {info.get("rateLimitType", "five_hour"): info}
    out = {}
    for name, w in windows.items():
        status = str(w.get("status") or info.get("status") or "")
        used = w.get("utilization")
        reset = w.get("resetsAt")
        if reset and (used is not None or status == "rejected"):
            out[name] = {"utilization": float(used if used is not None else 1.0), "resetsAt": float(reset), "status": status}
    return out or None


def save(windows: dict, now: float | None = None) -> None:
    old = (load_json(cache(), {}) or {}).get("windows") or {}
    save_json(cache(), {"ts": now or time.time(), "windows": {**old, **windows}})


def blocked(windows: dict, now: float | None = None) -> dict | None:
    """멈춰야 하면 {window, utilization, resetsAt, wait}. 여러 창이 걸리면 가장 늦게 풀리는 것."""
    now = now or time.time()
    hits = []
    for name, w in (windows or {}).items():
        wait = w["resetsAt"] - now
        exhausted = w.get("status") == "rejected"
        low = exhausted or w["utilization"] >= threshold()
        if low and wait > 0:
            hits.append({"window": name, "utilization": w["utilization"], "resetsAt": w["resetsAt"], "wait": wait})
    return max(hits, key=lambda h: h["resetsAt"]) if hits else None


def probe(runner=subprocess.run) -> dict | None:
    """`claude -p /usage` 로 최신 한도를 읽는다. 모델을 부르지 않아 토큰이 들지 않는다. 실패하면 None."""
    import usage_board
    try:
        windows = usage_board.ask_claude(runner)
    except (subprocess.SubprocessError, OSError, ValueError):
        return None
    names = {"5시간 창": "five_hour", "주간 (전체 모델)": "seven_day"}
    found = {names[w["label"]]: {"utilization": w["used"] / 100, "resetsAt": w["resets"], "status": "allowed"}
             for w in windows if w["label"] in names and w["resets"]}
    if found:
        save(found)
    return found or None


def check(now: float | None = None, probe_fn=None) -> dict | None:
    """저장된 값이 오래됐으면 다시 읽고, 멈춰야 하는지 돌려준다. 못 읽으면 멈추지 않는다(라운드 중 오류로 다시 잡힌다)."""
    now = now or time.time()
    j = load_json(cache(), {}) or {}
    windows = j.get("windows")
    if not windows or now - float(j.get("ts", 0)) > STALE:
        windows = (probe_fn or probe)() or windows
    return blocked(windows, now)


def remaining_text(seconds: float) -> str:
    m = max(1, int((seconds + 59) // 60))
    d, m = divmod(m, 1440)
    h, m = divmod(m, 60)
    return (f"{d}일 " if d else "") + f"{h}시간 {m}분"


def when_kst(ts: float) -> str:
    return datetime.fromtimestamp(ts, KST).strftime("%m-%d %H:%M")


if __name__ == "__main__":
    w = probe() or (load_json(cache(), {}) or {}).get("windows") or {}
    for name, x in w.items():
        print(f"{WINDOW_KO.get(name, name)}: {x['utilization']:.0%} 사용, {remaining_text(x['resetsAt'] - time.time())} 뒤 초기화 ({when_kst(x['resetsAt'])})")
    print("자동 세션:", "마무리해야 함" if blocked(w) else "진행 가능")


# ── 모델 가족(Claude·Gemini)별 호출·쿼터·폴백 기록 ──────────────────────────
COOLDOWN = {"quota": 3600, "timeout": 120, "auth": 86400, "error": 60, "no_key": 3600}


def family_file() -> Path:
    return DATA / "llm_usage.json"


def record_call(family: str, model: str, ok: bool, kind: str = "", fallback_from: str = "", now: float | None = None) -> None:
    """호출 결과를 data/llm_usage.json 에 쌓는다. 실패하면 종류별로 쿨다운을 건다. 비밀은 기록하지 않는다."""
    now = now or time.time()
    j = load_json(family_file(), {}) or {}
    f = j.setdefault(family, {"calls": 0, "ok": 0, "fail": 0, "quota_hits": 0, "timeouts": 0, "fallbacks_in": 0, "cooldown_until": 0, "by_model": {}})
    f["calls"] += 1
    f["by_model"][model] = f["by_model"].get(model, 0) + 1
    if ok:
        f["ok"] += 1
    else:
        f["fail"] += 1
        f["quota_hits"] += kind == "quota"
        f["timeouts"] += kind == "timeout"
        f["cooldown_until"] = max(f.get("cooldown_until", 0), now + COOLDOWN.get(kind, 60))
        f["last_error"] = kind
    if fallback_from:
        f["fallbacks_in"] += 1
    f["ts"] = now
    save_json(family_file(), j)


def family_available(family: str, now: float | None = None) -> bool:
    j = load_json(family_file(), {}) or {}
    return (now or time.time()) >= float((j.get(family) or {}).get("cooldown_until", 0))


def family_summary() -> dict:
    return load_json(family_file(), {}) or {}


# ── 쿼터 스냅샷(남은 한도 확인용) ──────────────────────────────
import os  # noqa: E402

LOW_LIMIT = 0.85
GEMINI_DEFAULT_DAILY = 150


def gemini_counter_file() -> Path:
    return DATA / "gemini_daily_calls.json"


def _kst_date(now: float) -> str:
    return datetime.fromtimestamp(now, KST).strftime("%Y-%m-%d")


def _next_kst_midnight(now: float) -> float:
    d = datetime.fromtimestamp(now, KST)
    return (d.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp()


def note_gemini_call(now: float | None = None) -> int:
    """Gemini 호출 1회를 KST 날짜별 카운터에 기록한다(gemini_client 는 수정하지 않으므로 호출하는 쪽이 부른다)."""
    now = now or time.time()
    j = load_json(gemini_counter_file(), {}) or {}
    n = (int(j.get("count", 0)) if j.get("date") == _kst_date(now) else 0) + 1
    save_json(gemini_counter_file(), {"date": _kst_date(now), "count": n})
    return n


def gemini_calls_today(now: float | None = None) -> int:
    now = now or time.time()
    j = load_json(gemini_counter_file(), {}) or {}
    return int(j.get("count", 0)) if j.get("date") == _kst_date(now) else 0


def gemini_daily_limit() -> int:
    try:
        return max(1, int(os.environ.get("GEMINI_DAILY_CALL_LIMIT", GEMINI_DEFAULT_DAILY)))
    except ValueError:
        return GEMINI_DEFAULT_DAILY


def _entry(status: str, reset_at: float | None, **extra) -> dict:
    return {"status": status, "reset_at": reset_at, "reset_kst": when_kst(reset_at) if reset_at else None, **extra}


def quota_snapshot(now: float | None = None, usage_limit: float = LOW_LIMIT) -> dict:
    """{ok, claude{status,reset_at,reset_kst}, gemini{...}}. status: ok | low | exhausted. 모델을 부르지 않는다."""
    now = now or time.time()
    windows = (load_json(cache(), {}) or {}).get("windows") or {}
    c_status, c_reset = "ok", None
    for name in ("five_hour", "seven_day"):
        w = windows.get(name)
        if not w or float(w.get("resetsAt", 0)) <= now:
            continue
        used = float(w.get("utilization", 0))
        if w.get("status") == "rejected" or used >= THRESHOLD:
            st = "exhausted"
        elif used >= usage_limit:
            st = "low"
        else:
            continue
        if c_status == "ok" or (st == "exhausted" and c_status == "low") or (st == c_status and float(w["resetsAt"]) > (c_reset or 0)):
            c_status, c_reset = st, float(w["resetsAt"])
    claude = _entry(c_status, c_reset)

    g = (load_json(family_file(), {}) or {}).get("gemini") or {}
    cool = float(g.get("cooldown_until", 0))
    calls, limit = gemini_calls_today(now), gemini_daily_limit()
    import gemini_client
    if not gemini_client.available():
        gemini = _entry("exhausted", None, reason="no_key")
    elif g.get("last_error") == "quota" and cool > now:
        gemini = _entry("exhausted", cool, cooldown_until=cool, reason="quota_429")
    elif calls >= limit:
        gemini = _entry("exhausted", _next_kst_midnight(now), reason="daily_limit", calls=calls, limit=limit)
    elif calls >= limit * LOW_LIMIT:
        gemini = _entry("low", _next_kst_midnight(now), reason="daily_calls", calls=calls, limit=limit)
    else:
        gemini = _entry("ok", None, calls=calls, limit=limit)
    from common import solo_claude
    return {"ok": claude["status"] == "ok" and (solo_claude() or gemini["status"] == "ok"), "claude": claude, "gemini": gemini}
