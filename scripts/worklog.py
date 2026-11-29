"""사이트의 '작업 현황' 칸에 지금 하는 일을 올린다. 주인님이 수정·실행 과정을 실시간으로 볼 수 있게.

  python scripts/worklog.py "손절 감시 수정 중"            진행 중
  python scripts/worklog.py "테스트 210개 통과" --done      완료
  python scripts/worklog.py "서버 재시작 실패" --fail        실패
  python scripts/worklog.py --test                           전체 테스트를 돌리며 시작·결과를 올린다

비밀값(키·비밀번호·계좌번호)은 적지 않는다. 최근 60줄만 남는다.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA, ROOT, load_json, save_json  # noqa: E402

KEEP = 60


def path() -> Path:
    return DATA / "work_log.json"


def add(text: str, status: str = "run") -> dict:
    rows = load_json(path(), []) or []
    row = {"ts": datetime.now().isoformat(timespec="seconds"), "text": " ".join(str(text).split())[:200],
           "status": status if status in ("run", "done", "fail") else "run"}
    save_json(path(), (rows + [row])[-KEEP:])
    return row


def run_tests(runner=subprocess.run) -> int:
    add("전체 테스트 실행 중")
    r = runner([sys.executable, "-m", "pytest", "-q", "tests"], cwd=str(ROOT), capture_output=True, text=True, timeout=600)
    found = re.findall(r"(\d+ (?:passed|failed|error)[^\n]*)", r.stdout or "")
    add(f"테스트 결과: {found[-1] if found else '확인 불가'}", "done" if r.returncode == 0 else "fail")
    print(r.stdout[-1500:])
    return r.returncode


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("text", nargs="?")
    ap.add_argument("--done", action="store_true")
    ap.add_argument("--fail", action="store_true")
    ap.add_argument("--test", action="store_true")
    a = ap.parse_args(argv)
    if a.test:
        return run_tests()
    if not a.text:
        ap.error("올릴 내용이 필요합니다")
    add(a.text, "fail" if a.fail else "done" if a.done else "run")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
