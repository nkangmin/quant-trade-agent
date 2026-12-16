"""공동개발 백로그. 첫 실행 때 data/co_dev/backlog.json 을 만든다. 완료 표시는 명시 호출로만 한다."""
from __future__ import annotations

import copy
from pathlib import Path

from common import DATA, load_json, save_json

# (id, title, priority, status) — 의존 순서대로. 앞 작업이 끝나거나 건너뛰어야 다음으로 간다.
SEED = [
    ("T001", "기준 테스트 2건 실패 긴급 수정", "critical", "DONE"),
    ("T002", "alpha_dsl + alpha_factory 고도화", "high", "TODO"),
    ("T003", "portfolio_constructor + TCA(거래비용 분석)", "high", "TODO"),
    ("T004", "falsification_watchdog + session 연동", "high", "TODO"),
    ("T005", "리포트·텔레메트리 성과 기여도 + 10시트 xlsx", "medium", "TODO"),
    ("T006", "FastAPI + SSE web_api", "medium", "TODO"),
    ("T007", "Apple HIG ES 모듈 PWA 재구축", "medium", "TODO"),
    ("T008", "SwiftUI apple_app 뼈대", "low", "TODO"),
    ("T009", "전 구간 종합 검증", "high", "TODO"),
]


def path(data_dir: Path | None = None) -> Path:
    return Path(data_dir or DATA / "co_dev") / "backlog.json"


def _seed() -> list[dict]:
    return [{"id": i, "title": t, "priority": p, "status": s} for i, t, p, s in SEED]


def load(data_dir: Path | None = None, create: bool = True) -> list[dict]:
    j = load_json(path(data_dir), None)
    if isinstance(j, dict) and isinstance(j.get("tasks"), list):
        return copy.deepcopy(j["tasks"])
    tasks = _seed()
    if create:
        save(tasks, data_dir)
    return tasks


def save(tasks: list[dict], data_dir: Path | None = None) -> None:
    path(data_dir).parent.mkdir(parents=True, exist_ok=True)
    save_json(path(data_dir), {"tasks": tasks})


def next_task(data_dir: Path | None = None) -> dict | None:
    return next((t for t in load(data_dir) if t["status"] == "TODO"), None)


def _set(task_id: str, data_dir, **fields) -> dict:
    tasks = load(data_dir)
    for t in tasks:
        if t["id"] == task_id:
            t.update(fields)
            save(tasks, data_dir)
            return t
    raise KeyError(task_id)


def mark_done(task_id: str, data_dir: Path | None = None, commit: str = "") -> dict:
    return _set(task_id, data_dir, status="DONE", commit=commit)


def mark_skipped(task_id: str, reason: str, data_dir: Path | None = None) -> dict:
    return _set(task_id, data_dir, status="SKIPPED", reason=str(reason)[:300])


def reopen(task_id: str, data_dir: Path | None = None) -> dict:
    return _set(task_id, data_dir, status="TODO", commit="")
