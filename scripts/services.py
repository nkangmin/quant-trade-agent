"""백그라운드 서비스 관리: 대시보드 · 시세 수집기 · 실시간 시세 · 뉴스 수집 · 텔레그램 킬스위치 리스너.

  python scripts/services.py start      안 떠 있는 것만 켠다 (이미 떠 있으면 건드리지 않음)
  python scripts/services.py status
  python scripts/services.py stop       대시보드·수집기만 끈다 (킬스위치 리스너는 계속 둔다. 끄려면 stop --all)

PID 는 data/pids/ 에, 로그는 data/logs/ 에 쓴다. 상태 확인은 PID 가 살아 있고 명령줄이 맞는지로 한다.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from client_comms import compose, header, section, status_tag  # noqa: E402
from common import DATA, ROOT, load_json  # noqa: E402

PIDS, LOGS = DATA / "pids", DATA / "logs"
SCRIPTS = ROOT / "scripts"
SERVICES = {
    "dashboard": ["dashboard.py", "--no-login"],
    "market_feed": ["market_feed.py", "--loop"],
    "live_feed": ["live_feed.py"],
    "home_feed": ["toss_home.py"],
    "news_feed": ["news_feed.py", "--loop"],
    "scheduler": ["scheduler.py"],
    "listener": ["telegram_bot_listener.py"],
}
KEEP_ON_STOP = {"listener"}


def _alive(pid: int, needle: str) -> bool:
    try:
        os.kill(pid, 0)
        out = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=5).stdout
        return needle in out
    except (OSError, subprocess.SubprocessError):
        return False


def status(name: str) -> int | None:
    f = PIDS / f"{name}.pid"
    try:
        pid = int(f.read_text().strip())
    except (OSError, ValueError):
        return None
    return pid if _alive(pid, SERVICES[name][0]) else None


def web_env(env: dict) -> dict:
    """대시보드는 브로커·메신저 키를 갖지 않는다. 키를 읽어 들인 프로세스에서 켜도 물려주지 않는다."""
    secret = ("TOSS_", "TELEGRAM_", "API_KEY", "SECRET")
    return {k: v for k, v in env.items() if not any(s in k for s in secret)}


def start(name: str) -> str:
    if status(name):
        return "이미 실행 중"
    PIDS.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    log = open(LOGS / f"{name}.log", "ab")
    cmd = [sys.executable, str(SCRIPTS / SERVICES[name][0]), *SERVICES[name][1:]]
    if name in ("listener", "scheduler") and sys.platform == "darwin":   # 맥이 잠들면 감시·예약이 멈춘다
        cmd = ["caffeinate", "-i", *cmd]
    p = subprocess.Popen(cmd, cwd=str(ROOT), stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True,
                         env=web_env(dict(os.environ)) if name == "dashboard" else None)
    (PIDS / f"{name}.pid").write_text(str(p.pid))
    return f"시작함 (pid {p.pid})"


def stop(name: str) -> str:
    pid = status(name)
    if not pid:
        return "꺼져 있음"
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    try:
        (PIDS / f"{name}.pid").unlink()
    except OSError:
        pass
    return "껐음"


NAMES_KO = {"dashboard": "대시보드", "market_feed": "시세 수집기", "live_feed": "실시간 시세 수집기", "home_feed": "홈 화면 시세 수집기", "news_feed": "뉴스 수집기",
            "scheduler": "스케줄러", "listener": "텔레그램 리스너"}
SITE_LOCAL = "http://127.0.0.1:8501"


def site_remote() -> str:
    """다른 기기용 주소. 도메인 연결이 data/ 에 적어 둔 값을 읽는다. 없으면 빈 값."""
    try:
        names = [x for x in (DATA / "dashboard_hosts.txt").read_text(encoding="utf-8").split() if x.endswith(".ts.net")]
    except OSError:
        names = []
    return f"https://{names[-1]}" if names else ""


def address_lines() -> list[str]:
    return [f"이 맥북 · {SITE_LOCAL}/", f"Tailscale · {site_remote() + '/' if site_remote() else '주소 미등록(data/dashboard_hosts.txt)'}"]


def context_lines() -> list[str]:
    """안내에 덧붙일 현재 상황. 읽지 못하는 항목은 건너뛴다(알림 때문에 서버 조작이 실패하면 안 된다)."""
    out = []
    try:
        from common import load_state
        state = load_state()
        held = ", ".join(f"{t} {p['qty']:g}주" for t, p in (state.get("positions") or {}).items()) or "없음"
        out.append(f"보유 종목: {held}")
        import modes
        out.append(f"운용 포드: {modes.PODS[modes.get_pod()]['ko']}")
        if state.get("emergency_halt"):
            out.append(f"{status_tag('차단')} 긴급 정지 상태: /resume 전에는 주문하지 않습니다")
        from safety import market_open_local
        out.append(f"미국 장: {market_open_local()[1]}")
        import session
        if session.halted_today():
            out.append(f"{status_tag('차단')} 금일 손실 차단기 작동: 세션 재개 불가")
        if (load_json(DATA / "handover.json", {}) or {}).get("active"):
            out.append("번역: Antigravity 대체 근무 중")
    except Exception as e:  # noqa: BLE001
        print("상황 요약 실패:", type(e).__name__, file=sys.stderr)
    return out


def _context() -> dict:
    """머리말의 모의/실전·pod."""
    try:
        import modes
        from common import is_paper
        return {"paper": is_paper(), "pod": f"{modes.PODS[modes.get_pod()]['ko']} pod"}
    except Exception:  # noqa: BLE001
        return {}


def notice(cmd: str, running: dict[str, bool], extra: list[str], now: datetime | None = None) -> str:
    """서버를 켜거나 끈 뒤의 실제 상태를 그대로 알린다."""
    on = [n for n, v in running.items() if v]
    marks = [f"{status_tag('가동' if v else '중지')} {NAMES_KO[n]}" for n, v in running.items()]
    address, tail = "", []
    if cmd == "start":
        failed = [NAMES_KO[n] for n, v in running.items() if not v]
        lead = (f"주인님, {status_tag('가동')} 운용 인프라를 모두 가동했습니다." if not failed
                else f"주인님, {status_tag('주의')} 일부 서비스가 실행되지 않았습니다: {', '.join(failed)}")
        guard = (f"손절 보호 {status_tag('가동')} 60초 주기 (텔레그램 리스너)" if "listener" in on
                 else f"손절 보호 {status_tag('중지')} 텔레그램 리스너 미가동")
        address = section("접속 주소", *address_lines())
        tail = ["지시 안내 /help", "맥북이 잠들거나 꺼지면 서비스가 멈춥니다"]
    else:
        kept = ", ".join(NAMES_KO[n] for n in on)
        lead = (f"주인님, {status_tag('중지')} 운용 인프라를 모두 중지했습니다." if not on
                else f"주인님, {status_tag('중지')} 운용 인프라를 중지했습니다. 유지 서비스: {kept}")
        if "listener" in on:
            guard = f"손절 보호 {status_tag('가동')} 텔레그램 지시와 손절 감시는 계속합니다"
            tail = ["/start 로 다시 개시하실 수 있습니다"]
        else:
            guard = f"손절 보호 {status_tag('중지')} 손절 감시도 멈춥니다"
            tail = ["텔레그램 지시에 응답하지 않으며 사이트가 열리지 않습니다", '재가동은 Claude Code 에 "서버 켜줘" 라고 지시해 주시기 바랍니다']
    return compose(header("인프라 상태 보고", now=now, **_context()), lead,
                   section("위험 통제", guard), section("서비스", *marks),
                   section("장부·시장", *extra) if extra else "", address, section("다음 조치", *tail))


def announce(cmd: str, send=None) -> None:
    try:
        from common import load_env
        from safety import notify
        load_env()
        if cmd == "start":
            time.sleep(2)                        # 켜자마자 죽은 프로세스를 켜졌다고 알리지 않는다
        running = {n: bool(status(n)) for n in SERVICES}
        out = send or notify
        out(notice(cmd, running, context_lines()))
        if cmd == "start" and running.get("listener"):       # 명령을 받을 수 있을 때만 바로 이어서 명령어 모음을 보낸다
            import telegram_session
            out(telegram_session.help_text())
    except Exception as e:  # noqa: BLE001
        print("텔레그램 안내 실패:", type(e).__name__, file=sys.stderr)


def main(argv=None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    cmd = argv[0] if argv else "status"
    allflag = "--all" in argv
    changed = False
    for n in SERVICES:
        if cmd == "start":
            result = start(n)
            changed = changed or result.startswith("시작함")
            print(f"{n}: {result}")
        elif cmd == "stop":
            keep = n in KEEP_ON_STOP or (n == "scheduler" and bool((load_json(DATA / "auto_start.json", {}) or {}).get("enabled")))
            result = "유지" if keep and not allflag else stop(n)
            changed = changed or result == "껐음"
            print(f"{n}: {result}")
        else:
            pid = status(n)
            print(f"{n}: {'실행 중 pid ' + str(pid) if pid else '꺼짐'}")
    if changed:                                  # 실제로 켜거나 끈 것이 있을 때만 알린다 (같은 안내 반복 방지)
        announce(cmd)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
