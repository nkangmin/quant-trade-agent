"""실행 하나의 상태를 data/run_state.json 한 곳에 기록한다 (상태 표시줄·진행 점·대화방·작업 현황이 같은 값을 읽는다).
날짜 비교로 '실행 중'을 판정하지 않는다. 기록자(실행 프로세스)가 pid 와 갱신 시각을 남기고, 읽는 쪽이 살아 있는지 확인한다."""
from __future__ import annotations

import contextlib
import json
import os
import time
import uuid
from pathlib import Path

import common
from common import save_json

AGENT_STATES = {"QUEUED", "RUNNING", "COMPLETED", "FAILED", "SKIPPED", "VETOED", "UNKNOWN"}
LIVE = {"queued", "running", "waiting"}
STALE_AFTER = 180        # 초. 살아 있는 실행은 이 시간 안에 한 번은 갱신한다 (재생은 봉마다 갱신)
REPLAY_ABANDONED = 6 * 3600   # 실행 기록 없이 이만큼 갱신 없는 재현 표시는 버려진 것


def _p(path: Path | None) -> Path:
    return path or (common.DATA / "run_state.json")   # 시험이 common.DATA 를 바꾸면 따라간다


def _now() -> float:
    return time.time()


@contextlib.contextmanager
def _lock(path: Path | None):
    p = _p(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_name(p.name + ".lock"), "w") as f:
        try:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)
        except ImportError:       # Windows
            pass
        yield


def load(path: Path | None = None) -> dict:
    try:
        v = json.loads(_p(path).read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(s: dict, path: Path | None) -> None:
    s["updated"] = _now()
    save_json(_p(path), s)


def start(run_type: str, mode: str, symbol: str | None, agents: list[str], market_time: str | None = None,
          roles: dict | None = None, path: Path | None = None, pid: int | None = None) -> dict:
    """run_type: replay | paper | backtest | shadow. agents 는 이번 실행에 투입할 에이전트 ID(QUEUED 로 시작)."""
    s = {"run_id": time.strftime("%Y%m%d-%H%M%S-", time.localtime()) + uuid.uuid4().hex[:6], "run_type": run_type, "mode": mode,
         "symbol": symbol, "status": "running", "stage": "시작", "last_ok_stage": None, "started": _now(), "finished": None,
         "market_time": market_time, "pid": pid or os.getpid(), "last_error": None, "recovery": None,
         "agents": {a: {"state": "QUEUED", "role": (roles or {}).get(a), "since": _now()} for a in agents}}
    _save(s, path)
    return s


def update(path: Path | None = None, *, stage: str | None = None, status: str | None = None, market_time: str | None = None,
           error: str | None = None) -> dict:
    with _lock(path):
        s = load(path)
        if not s:
            return {}
        if stage:
            if s.get("stage") and s.get("status") in LIVE:
                s["last_ok_stage"] = s["stage"]
            s["stage"] = stage
        if market_time:
            s["market_time"] = market_time
        if error:
            s["last_error"] = {"text": error[:200], "ts": _now()}
        if status:
            s["status"] = status
            if status not in LIVE:
                s["finished"] = _now()
        _save(s, path)
        return s


def agent(agent_id: str, state: str, path: Path | None = None, exclusive: bool = True) -> dict:
    """에이전트 상태를 바꾼다. exclusive 면 새 RUNNING 이 생길 때 앞선 RUNNING 은 COMPLETED 로 닫는다."""
    if state not in AGENT_STATES:
        raise ValueError(state)
    with _lock(path):
        return _agent(agent_id, state, path, exclusive)


def _agent(agent_id: str, state: str, path: Path | None, exclusive: bool) -> dict:
    s = load(path)
    if not s:
        return {}
    ag = s.setdefault("agents", {})
    if state == "RUNNING" and exclusive:
        for k, v in ag.items():
            if k != agent_id and v.get("state") == "RUNNING":
                v.update(state="COMPLETED", since=_now())
    cur = ag.setdefault(agent_id, {"role": None})
    if cur.get("state") != state:
        cur.update(state=state, since=_now())
    _save(s, path)
    return s


def finish(status: str = "completed", path: Path | None = None, error: str | None = None) -> dict:
    with _lock(path):
        s = load(path)
        if not s:
            return {}
        for v in s.get("agents", {}).values():
            if v.get("state") == "RUNNING":
                v["state"] = "FAILED" if status in ("failed", "cancelled") else "COMPLETED"
        _save(s, path)
    return update(path, status=status, error=error)


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def view(path: Path | None = None, now: float | None = None) -> dict:
    """읽는 쪽 표준 요약. 오래됐거나 프로세스가 없는 running 은 stale 로 바꿔 보여 준다(파일은 건드리지 않음)."""
    s = load(path)
    if not s:
        return {}
    now = now or _now()
    out = dict(s)
    if s.get("status") in LIVE:
        why = None
        if not _alive(s.get("pid")):
            why = "실행 프로세스가 없습니다"
        elif now - float(s.get("updated") or 0) > STALE_AFTER:
            why = f"{STALE_AFTER}초 넘게 갱신이 없습니다"
        if why:
            out["status"] = "stale"
            out["recovery"] = why
            out["agents"] = {k: dict(v, state=("UNKNOWN" if v.get("state") == "RUNNING" else v.get("state"))) for k, v in s.get("agents", {}).items()}
    ag = out.get("agents", {})
    out["active"] = [k for k, v in ag.items() if v.get("state") == "RUNNING"]
    out["counts"] = {st: sum(1 for v in ag.values() if v.get("state") == st) for st in AGENT_STATES if any(v.get("state") == st for v in ag.values())}
    out["alive"] = out["status"] in LIVE
    return out


def replay_running(data: Path, now: float | None = None) -> bool:
    """과거 재현이 지금 화면 데이터를 쥐고 있는가. 끝났거나 버려진 재현의 표시 파일(replay_active.json)은 무시한다."""
    try:
        written = (data / "replay_active.json").stat().st_mtime
    except OSError:
        return False
    now = now or _now()
    s = view(data / "run_state.json", now)
    if s.get("run_type") == "replay":
        if s.get("alive"):
            return True
        if float(s.get("finished") or s.get("updated") or 0) >= written:
            return False
    return now - written < REPLAY_ABANDONED
