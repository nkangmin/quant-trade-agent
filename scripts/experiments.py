"""과거 검증 실험 장부. 시험을 많이 할수록 우연히 통과하는 것이 늘어나므로, 버린 시험까지 모두 남긴다."""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


def path() -> Path:
    return common.DATA / "experiments.jsonl"


def log(name: str, tried: int, passed: list[str], note: str = "") -> dict:
    row = {"ts": datetime.now().isoformat(timespec="seconds"), "name": name, "tried": int(tried), "passed": list(passed), "note": note[:200]}
    path().parent.mkdir(parents=True, exist_ok=True)
    with open(path(), "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def summary() -> dict:
    rows = []
    try:
        for line in path().read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    except OSError:
        pass
    tried = sum(r.get("tried", 0) for r in rows)
    passed = sum(len(r.get("passed", [])) for r in rows)
    return {"runs": len(rows), "tried": tried, "passed": passed, "expected_by_luck": round(tried * 0.05, 1),
            "note": "시험한 조합의 5% 정도는 우위가 없어도 통과처럼 보일 수 있습니다."}
