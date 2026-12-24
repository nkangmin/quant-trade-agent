"""자동 시작 예약: 켜 두면 미국 정규장 개장(뉴욕 09:30, 한국 겨울 23:30·여름 22:30)에 모의투자 사이클을 시작한다.

기본값은 꺼짐. 대시보드의 '자동 시작' 스위치로 켠다. 모의투자에서만 시작되고(web_control.start_cycle 이 실전을 거절),
휴장일·재현 중·긴급정지 상태에서는 시작하지 않는다. 하루에 한 번만 시도한다.
"""
from __future__ import annotations

import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import modes  # noqa: E402
import web_control  # noqa: E402
from common import DATA, load_json, save_json  # noqa: E402
from safety import NY, market_open_local  # noqa: E402

CONFIG = DATA / "auto_start.json"
WINDOW_MIN = 20          # 개장 후 이 시간 안에만 시작 (맥이 늦게 깨어나도 한낮에 갑자기 시작하지 않게)


def config() -> dict:
    j = load_json(CONFIG, {}) or {}
    return {"enabled": bool(j.get("enabled")), "last_date": j.get("last_date"), "last_result": j.get("last_result")}


def set_enabled(on: bool) -> None:
    save_json(CONFIG, {**config(), "enabled": bool(on)})


def due(now: datetime, cfg: dict) -> bool:
    if not cfg.get("enabled") or cfg.get("last_date") == now.date().isoformat():
        return False
    opened = now.replace(hour=9, minute=30, second=0, microsecond=0)
    return opened <= now < opened + timedelta(minutes=WINDOW_MIN) and market_open_local(now)[0]


def next_run(now: datetime | None = None) -> str | None:
    """다음 개장 시각(한국시간 문자열)."""
    if NY is None:
        return None
    now = (now or datetime.now(NY)).astimezone(NY)
    for i in range(0, 12):
        t = (now + timedelta(days=i)).replace(hour=9, minute=30, second=0, microsecond=0)
        if t > now and market_open_local(t)[0]:
            return t.astimezone(web_control.KST).strftime("%m-%d %H:%M")
    return None


def tick(now: datetime | None = None) -> str | None:
    now = (now or datetime.now(NY)).astimezone(NY)
    cfg = config()
    if not due(now, cfg):
        return None
    try:
        if (load_json(DATA / "portfolio_state.json", {}) or {}).get("emergency_halt"):
            raise web_control.Refused("긴급정지 상태")
        result = web_control.start_cycle(modes.get_mode())          # 세션을 띄운다 (모의 전용)
    except web_control.Refused as e:
        result = f"시작하지 않음: {e}"
    save_json(CONFIG, {**cfg, "last_date": now.date().isoformat(), "last_result": result[:200]})
    return result


_record_tried = 0.0
RECORD_RETRY = 1800


_forward_tried = 0.0
FETCH_TIMEOUT = 600


def _forward(now, run=None, ledger=None) -> None:
    """전진검증 장부: 마감 뒤~다음 개장 전(휴일 포함), 완료 거래일이 안 남았으면 시세를 새로 받아 기록. 실패해도 루프는 돈다."""
    global _forward_tried
    import scorecard
    if (scorecard.trading_day(now) and 9 <= now.hour < 17) or now.timestamp() - _forward_tried < RECORD_RETRY:
        return                                                  # 개장 전후에는 받기가 자동 시작을 막지 않게 쉰다
    _forward_tried = now.timestamp()
    try:
        import subprocess
        import forward_tracker as ft
        ledger = ledger or ft.LEDGER
        day = ft.completed_date(now).isoformat()
        rows = ft.verify(ledger)
        if day < ft.START or (rows and rows[-1]["date"] >= day):
            return
        try:                                                    # --refresh 가 없으면 있는 파일은 다시 받지 않는다
            (run or subprocess.run)([sys.executable, str(Path(__file__).resolve().parent / "cross_asset_data.py"),
                                     "fetch", "--refresh"], timeout=FETCH_TIMEOUT, check=True)
        except (OSError, subprocess.SubprocessError) as e:
            print("전진검증 시세 받기 실패:", type(e).__name__, flush=True)
        print("전진검증:", ft.record(ledger, now=now), flush=True)
    except Exception as e:  # noqa: BLE001
        print("전진검증 기록 안 함:", type(e).__name__, e, flush=True)


def daily_record(now=None, run=None) -> str | None:
    """거래일 뉴욕 16:20 이후 하루 한 번 성적표와 장부 점검 (자동 세션이 없던 날도 남긴다)."""
    import scorecard
    from safety import NY
    now = now or datetime.now(NY)
    if (now.hour, now.minute) < (16, 20) or not scorecard.trading_day(now):
        return None
    if any(r.get("date") == now.date().isoformat() for r in scorecard.rows()):
        return None
    global _record_tried
    if now.timestamp() - _record_tried < RECORD_RETRY:          # 종가가 아직 없으면 30분 뒤에 다시
        return None
    _record_tried = now.timestamp()
    import subprocess
    injected = run is not None                                  # 테스트 주입 실행기면 실제 data/ 를 건드리지 않는다
    run = run or subprocess.run
    for name, args in (("scorecard.py", ["record"]), ("integrity.py", [])):
        run([sys.executable, str(Path(__file__).resolve().parent / name), *args], timeout=180)
    try:
        if not injected:
            import calibrate_outcomes
            calibrate_outcomes.run()
    except Exception:       # noqa: BLE001  교정 실패는 일일 기록을 막지 않는다
        pass
    return "성적표 기록"


def main() -> int:
    from common import load_env
    load_env()
    while True:
        try:
            r = tick() or daily_record()
            if r:
                print(f"{datetime.now():%F %T} {r}", flush=True)
            _forward(datetime.now(NY))
        except Exception as e:  # noqa: BLE001
            print("예약 오류:", type(e).__name__, e, flush=True)
        time.sleep(20)


if __name__ == "__main__":
    raise SystemExit(main())
