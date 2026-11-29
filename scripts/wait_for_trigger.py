"""에이전트가 '기다리는 동안' 토큰을 쓰지 않도록, 조건이 될 때까지 이 스크립트가 대신 기다린다(1회 최대 9분).

  python scripts/wait_for_trigger.py --open            정규장 개장까지
  python scripts/wait_for_trigger.py --until 15:30     오늘 뉴욕시간 HH:MM 까지
  python scripts/wait_for_trigger.py --seconds 300     N초 대기

종료코드: 0 조건 충족 / 10 아직 대기 중(같은 명령을 다시 실행) / 20 중단(긴급정지·stop.flag·일시정지)
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA, load_state  # noqa: E402
from safety import NY, market_open_local  # noqa: E402

CHUNK = 540
STOP_FLAG = DATA / "stop.flag"


def should_abort(state: dict | None = None) -> str | None:
    if STOP_FLAG.exists():
        return "stop.flag"
    st = state if state is not None else load_state()
    if st.get("emergency_halt"):
        return "긴급정지(EMERGENCY_HALT)"
    return None


def target_time(hhmm: str, now: datetime) -> datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return now.replace(hour=h, minute=m, second=0, microsecond=0)


def wait(cond, max_seconds: float = CHUNK, poll: float = 5.0, sleep=time.sleep, clock=time.monotonic, abort=should_abort):
    start = clock()
    while True:
        why = abort()
        if why:
            return 20, why
        if cond():
            return 0, "조건 충족"
        if clock() - start >= max_seconds:
            return 10, "대기 계속"
        sleep(poll)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--open", action="store_true")
    g.add_argument("--until")
    g.add_argument("--seconds", type=float)
    ap.add_argument("--chunk", type=float, default=CHUNK)
    a = ap.parse_args(argv)
    if a.open:
        cond = lambda: market_open_local()[0]
    elif a.until:
        t = target_time(a.until, datetime.now(NY))
        cond = lambda: datetime.now(NY) >= t
    else:
        end = time.monotonic() + a.seconds
        cond = lambda: time.monotonic() >= end
    code, why = wait(cond, a.chunk)
    print(why)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
