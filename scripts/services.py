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
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA, ROOT, load_json  # noqa: E402

PIDS, LOGS = DATA / "pids", DATA / "logs"
SCRIPTS = ROOT / "scripts"
SERVICES = {
    "dashboard": ["dashboard.py", "--no-login"],
    "market_feed": ["market_feed.py", "--loop"],
    "live_feed": ["live_feed.py"],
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


NAMES_KO = {"dashboard": "대시보드", "market_feed": "시세 수집기", "live_feed": "실시간 시세 수집기", "news_feed": "뉴스 수집기",
            "scheduler": "스케줄러", "listener": "텔레그램 리스너"}
SITE_LOCAL = "http://127.0.0.1:8501"


def site_remote() -> str:
    """다른 기기용 주소. 도메인 연결이 data/ 에 적어 둔 값을 읽는다(코드와 깃에는 주소를 남기지 않는다)."""
    try:
        names = [x for x in (DATA / "dashboard_hosts.txt").read_text(encoding="utf-8").split() if x.endswith(".ts.net")]
    except OSError:
        names = []
    return f"https://{names[-1]}" if names else ""


def context_lines() -> list[str]:
    """안내에 덧붙일 현재 상황. 읽지 못하는 항목은 건너뛴다(알림 때문에 서버 조작이 실패하면 안 된다)."""
    out = []
    try:
        import modes
        from common import is_paper, load_state
        state = load_state()
        held = ", ".join(f"{t} {p['qty']:g}주" for t, p in (state.get("positions") or {}).items()) or "없음"
        out += [f"장부: {'모의투자' if is_paper() else '⚠️ 실전'} · 모드: {modes.MODES[modes.get_mode()]['ko']}", f"보유 종목: {held}"]
        if state.get("emergency_halt"):
            out.append("⚠️ 긴급정지 상태입니다. /resume 전에는 주문하지 않습니다.")
        from safety import market_open_local
        out.append(f"미국 장: {market_open_local()[1]}")
        import session
        if session.halted_today():
            out.append("오늘은 손실 차단기가 작동해 세션을 다시 시작할 수 없습니다.")
        if (load_json(DATA / "handover.json", {}) or {}).get("active"):
            out.append("번역: 안티그래비티 대신 Claude 가 근무 중")
    except Exception as e:  # noqa: BLE001
        print("상황 요약 실패:", type(e).__name__, file=sys.stderr)
    return out


def notice(cmd: str, running: dict[str, bool], extra: list[str], now: datetime | None = None) -> str:
    """서버를 켜거나 끈 뒤의 실제 상태를 그대로 알린다."""
    when = (now or datetime.now(timezone(timedelta(hours=9)))).strftime("%m-%d %H:%M")
    on = [n for n, v in running.items() if v]
    marks = [f"{'✅ 켜짐' if v else '⬛ 꺼짐'}  {NAMES_KO[n]}" for n, v in running.items()]
    if cmd == "start":
        failed = [NAMES_KO[n] for n, v in running.items() if not v]
        head = "🟢 주인님, 서버를 모두 켰습니다." if not failed else f"⚠️ 주인님, 서버를 켰지만 일부가 실행되지 않았습니다: {', '.join(failed)}"
        tail = [f"맥북: {SITE_LOCAL}", *([f"다른 기기: {site_remote()} (Tailscale 필요)"] if site_remote() else []), "명령어 모음: /help",
                "맥북이 잠들거나 꺼지면 멈춥니다."]
        if "listener" in on:                     # 예전의 '리스너 시작' 알림을 여기에 합쳤다
            tail = ["손절 감시: 60초마다 보유 종목의 손절가를 확인합니다 (텔레그램 리스너)."] + tail
    else:
        kept = ", ".join(NAMES_KO[n] for n in on)
        head = "🔴 주인님, 서버를 모두 껐습니다." if not on else f"🔴 주인님, 서버를 껐습니다. 계속 켜 둔 것: {kept}"
        if "listener" in on:
            tail = ["텔레그램 명령과 손절 감시는 계속됩니다. /start 로 다시 시작하실 수 있습니다."]
        else:
            tail = ["이제 텔레그램 명령에 응답하지 않고 사이트도 열리지 않습니다.", "손절 감시도 멈춥니다.",
                    '다시 켜려면 Claude Code 에 "서버 켜줘" 라고 해 주십시오.']
    return "\n".join([head, f"({when} 한국시간)", "", *marks, "", *extra, "", *tail])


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
            out(telegram_session.HELP)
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
