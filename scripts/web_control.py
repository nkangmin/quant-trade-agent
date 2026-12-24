"""웹 대시보드의 명령 버튼 처리 (로그인한 관리자만, dashboard.py 가 호출).

원칙
- 비밀 설정(키)은 대시보드 프로세스에 올리지 않는다. 필요한 일은 하위 프로세스가 한다.
- 웹에서는 실전 자동 집행 무장(arm)을 할 수 없고, '시작'과 '전량 청산'은 모의투자에서만 동작한다.
  실전의 주문·청산은 기존대로 터미널(--live)과 텔레그램(/panic_sell)에서만 한다.
- 긴급정지·중지·무장 해제처럼 위험을 줄이는 동작은 항상 허용한다.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mode_playbook  # noqa: E402
import modes  # noqa: E402
import trade_journal  # noqa: E402
import common  # noqa: E402
from common import DATA, ROOT, load_json, save_json  # noqa: E402

PY = sys.executable
KST = timezone(timedelta(hours=9))
SCRIPTS = ROOT / "scripts"
ROLES_FILE = DATA / "admin_roles.json"
JOB_FILE = DATA / "web_job.json"
JOB_LOG = DATA / "logs" / "web_job.log"
ACTION_LOG = DATA / "logs" / "web_actions.log"
STATE_FILES = ("portfolio_state.json", "portfolio_state_live.json")
PANIC_PHRASE = "전량청산"
HEADLESS_NOTE = ("이 실행에서 PATH 의 python 은 프로젝트 .venv 파이썬이다. 명령은 허용 목록과 맞도록 'python scripts/...' 형태 그대로 실행하고, "
                 "source·cd·.venv/bin/ 접두어나 다른 명령과의 결합은 쓰지 않는다. 이 지시는 기억해 둔 메모보다 우선한다.")
# 11번 에이전트가 주문 제안서를 쓸 수 있게 그 파일 하나만 추가로 허용하고, 비밀·계정·무장·설정·코드 수정은 막는다.
HEADLESS_ALLOW = "Edit(data/proposal.json)"
HEADLESS_DENY = ["Edit(.env)", "Edit(data/admins.json)", "Edit(data/live_armed.json)", "Edit(data/admin_roles.json)",
                 "Edit(.claude/**)", "Edit(scripts/**)"]


# 최고 조율자(00)의 모델. 최상위 모델을 먼저 쓰고, 계정에 사용 크레딧이 없으면 session.py 가 대체 모델로 다시 돌린다.
CHIEF_MODEL, CHIEF_FALLBACK = "fable", "opus"


# 토큰 절약: 라운드에 필요한 도구만 싣는다. 쓰지 않는 도구 설명이 매 요청에 실려 입력이 38k → 16k (2026-11-28 측정).
LEAN = ["--tools", "Read,Write,Bash,Agent", "--strict-mcp-config"]


def claude_command(exe: str, prompt: str, model: str | None = None) -> list[str]:
    """권한 우회 옵션은 쓰지 않는다: .claude/settings.json 의 허용 목록과 차단 훅이 그대로 적용된다."""
    command = prompt.split(" ")[0]
    chief = ["--model", model or CHIEF_MODEL] if command in ("/round", "/loss-review") else []
    if command in ("/round", "/loss-review", "/start"):
        chief += LEAN
    return [exe, "-p", prompt, *chief, "--append-system-prompt", HEADLESS_NOTE,
            "--allowedTools", HEADLESS_ALLOW, "--disallowedTools", *HEADLESS_DENY]
_lock = threading.Lock()
_proc: subprocess.Popen | None = None


class Refused(Exception):
    """사용자에게 그대로 보여줄 거절 사유."""


def role_label(user: str | None) -> str:
    """화면에는 아이디 대신 직책만 보여준다."""
    roles = load_json(ROLES_FILE, {}) or {}
    return str(roles.get((user or "").lower()) or "관리자")[:20]


def _py(*args: str, timeout: int = 60) -> str:
    r = subprocess.run([PY, *args], cwd=str(ROOT), capture_output=True, text=True, timeout=timeout)
    out = (r.stdout + r.stderr).strip()
    if r.returncode:
        raise Refused(out.splitlines()[-1][:200] if out else f"실패(코드 {r.returncode})")
    return out


def is_paper() -> bool:
    code = "import sys; sys.path.insert(0,'scripts'); from common import load_env, is_paper; load_env(); print(int(is_paper()))"
    return _py("-c", code, timeout=20).strip().endswith("1")


# ---------------------------------------------------------------- 백그라운드 작업(시작·새로고침): 한 번에 하나
def _alive() -> bool:
    if _proc is not None:
        return _proc.poll() is None
    j = load_json(JOB_FILE, {}) or {}
    pid = j.get("pid")
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        cmd = subprocess.run(["ps", "-p", str(int(pid)), "-o", "command="], capture_output=True, text=True, timeout=5).stdout
        return j.get("needle", "\0") in cmd
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def _spawn(kind: str, label: str, cmd: list[str], needle: str, env: dict | None = None) -> None:
    global _proc
    if _alive():
        raise Refused("이미 실행 중인 작업이 있습니다. 끝난 뒤에 누르거나 '중지'를 누르세요.")
    JOB_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(JOB_LOG, "wb") as log:
        _proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                                 start_new_session=True, env=env)
    save_json(JOB_FILE, {"pid": _proc.pid, "kind": kind, "label": label, "needle": needle,
                         "started": datetime.now().isoformat(timespec="seconds")})


def claude_binary() -> str | None:
    p = shutil.which("claude")
    if p:
        return p
    cand = Path.home() / ".local" / "bin" / "claude"
    return str(cand) if cand.exists() else None


def claude_env() -> dict:
    """이 프로세스를 띄운 Claude 세션의 변수는 빼고, `python` 이 프로젝트 .venv 를 가리키게 한다."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC"))}
    env["PATH"] = os.pathsep.join([str(ROOT / ".venv" / "bin"), str(Path.home() / ".local" / "bin"), env.get("PATH", "/usr/bin:/bin")])
    return env


def _no_replay() -> None:
    if (DATA / "replay_active.json").exists():
        raise Refused("과거 시점 재현 중입니다. '재현 끝내고 실시간 복귀'를 먼저 누르세요.")


def end_replay() -> str:
    flag = DATA / "replay_active.json"
    if not flag.exists():
        raise Refused("재현 중이 아닙니다.")
    flag.unlink()
    _py(str(SCRIPTS / "services.py"), "start", timeout=40)
    try:
        refresh_data()
    except Refused:
        pass
    return "재현을 끝내고 실시간 수집을 다시 켰습니다."


def start_cycle(mode: str = "") -> str:
    import session
    _no_replay()
    mode = mode or modes.MODE                     # 규칙은 하나뿐: 비워 두면 단일 규칙
    if not modes.normalize(mode):
        raise Refused("알 수 없는 운용 규칙입니다. 규칙은 하나뿐이니 /start 만 쓰세요.")
    if not is_paper():
        raise Refused("실전 모드에서는 웹에서 시작할 수 없습니다.")
    try:
        return session.launch(mode)
    except ValueError as e:
        raise Refused(str(e)) from None


def stop() -> str:
    global _proc
    msgs = []
    try:
        _py(str(SCRIPTS / "arm_live.py"), "--disarm", timeout=20)
        msgs.append("실전 자동 집행 해제")
    except (Refused, subprocess.SubprocessError):
        msgs.append("⚠️ 자동 집행 해제 확인 실패")
    (DATA / "stop.flag").write_text("stop", encoding="utf-8")
    msgs.append("대기 중인 라운드 중단")
    sess = load_json(DATA / "session.json", {}) or {}
    if sess.get("active"):
        save_json(DATA / "session.json", {**sess, "stop": True})
        msgs.append("투자 세션 종료 요청")
    j = load_json(JOB_FILE, {}) or {}
    if _alive():
        pid = _proc.pid if _proc is not None else int(j["pid"])
        try:
            os.killpg(pid, signal.SIGTERM)
            msgs.append("실행 중이던 작업 종료")
        except OSError:
            msgs.append("⚠️ 작업 종료 실패")
    return " · ".join(msgs) + ". 보유 종목은 그대로 둡니다."


def change_mode(mode: str) -> str:
    m = modes.normalize(mode)
    if not m:
        raise Refused("알 수 없는 운용 규칙입니다. 규칙은 하나뿐이니 /start 만 쓰세요.")
    running = _alive()
    if (load_json(DATA / "session.json", {}) or {}).get("active") or (running and (load_json(JOB_FILE, {}) or {}).get("kind") == "start"):
        raise Refused("투자 사이클이 도는 중에는 규칙을 바꿀 수 없습니다. '사이클 중지' 후 바꾸세요.")
    modes.set_mode(m)
    modes.write_brief(m)             # 브리프와 에이전트 사고방식 파일을 함께 갱신
    note = ""
    if not running:
        try:
            refresh_data()           # 새 모드의 후보 종목·차트분석을 바로 다시 만든다
            note = " 후보 종목과 차트분석을 새로 만드는 중입니다."
        except Refused:
            pass
    return f"투자 모드는 폐지되어 {modes.MODES[m]['ko']}만 적용합니다(포드 전환을 사용하세요). 보유 종목은 그대로입니다." + note


def mode_info() -> str:
    m = modes.get_mode()
    return f"{modes.brief(m)}\n\n[사고방식] {mode_playbook.COMMON[m]}"


def shutdown() -> str:
    """/stop 과 같다: 사이클 중지 후 대시보드·수집기까지 끈다. 텔레그램 킬스위치 리스너는 남긴다."""
    msg = stop()
    code = "import time, subprocess, sys; time.sleep(1.5); subprocess.run([sys.executable, 'scripts/services.py', 'stop'])"
    subprocess.Popen([PY, "-c", code], cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     stdin=subprocess.DEVNULL, start_new_session=True)
    return msg + " 곧 대시보드와 수집기가 꺼집니다. 다시 켜려면 Claude Code 에서 /start 를 보내거나 터미널에서 python scripts/services.py start 를 실행하세요."


def set_halt(on: bool) -> str:
    if on:
        names = STATE_FILES                       # 정지는 두 장부 모두
    elif not is_paper():
        raise Refused("실전 장부의 정지는 웹 버튼으로 풀 수 없습니다.")
    else:
        names = (STATE_FILES[0],)
    n, broken = 0, []
    with common.ledger_lock():           # 집행 중인 주문의 저장이 정지를 덮어쓰지 않게
        for name in names:
            if not (DATA / name).exists():
                continue
            st = load_json(DATA / name, None)
            if not isinstance(st, dict):
                broken.append(name)        # 읽히지 않는 장부는 알리고, 나머지는 계속 처리한다
                continue
            st["emergency_halt"] = on
            save_json(DATA / name, st)
            n += 1
    if broken:
        raise Refused(f"장부 손상으로 처리하지 못했습니다: {', '.join(broken)} (처리한 장부 {n}개)")
    if not n:
        raise Refused("장부 파일이 없습니다.")
    return "신규 주문을 중단했습니다 (보유 유지, 손절 감시는 계속)." if on else "긴급 정지를 해제했습니다."


def panic_sell(confirm: str) -> str:
    if confirm != PANIC_PHRASE:
        raise Refused(f"확인 문구 '{PANIC_PHRASE}' 를 정확히 입력해야 합니다.")
    if not is_paper():
        raise Refused("실전 전량 청산은 웹에서 할 수 없습니다. 텔레그램 /panic_sell 을 사용하세요.")
    code = ("import sys; sys.path.insert(0,'scripts'); from common import load_env, is_paper; load_env()\n"
            "assert is_paper()\n"
            "import telegram_bot_listener as t; print(t.handle_command('/panic_sell'))")
    return _py("-c", code)


def account_status() -> str:
    code = ("import sys; sys.path.insert(0,'scripts'); from common import load_env; load_env()\n"
            "import telegram_bot_listener as t; print(t.handle_command('/status'))")
    return _py("-c", code)


# 현재 pod 로 pod_engine.json 과 engine_state.json 을 다시 만든다 (순서 고정: scan → plan)
ENGINE_STEPS = ("pod_engines.py scan", "engine.py plan")


def refresh_data() -> str:
    _no_replay()
    steps = ["fetch_market_data.py", "news_feed.py", "screener.py", "market_feed.py --once --no-book", *ENGINE_STEPS]
    runner = ("import subprocess, sys\n"
              f"for s in {steps!r}:\n"
              "    a = s.split()\n"
              "    r = subprocess.run([sys.executable, 'scripts/' + a[0], *a[1:]], capture_output=True, text=True)\n"
              "    print(('OK ' if r.returncode == 0 else 'FAIL ') + a[0], flush=True)\n")
    _spawn("refresh", "데이터 새로고침", [PY, "-c", runner], "scripts/")
    return "시장 데이터·뉴스·차트분석을 새로 받는 중입니다."


def send_journal() -> str:
    days = trade_journal.dates()
    return _py(str(SCRIPTS / "send_telegram.py"), "--journal-only", *(["--date", days[-1]] if days else []), timeout=90)


def job_status() -> dict:
    j = load_json(JOB_FILE, {}) or {}
    tail = ""
    try:
        tail = JOB_LOG.read_bytes()[-1500:].decode("utf-8", "replace")
    except OSError:
        pass
    return {"running": _alive(), "kind": j.get("kind"), "label": j.get("label"), "started": j.get("started"), "log": tail}


def set_auto_start(on: bool) -> str:
    import scheduler
    if on:
        _no_replay()
    if on and not is_paper():
        raise Refused("자동 시작은 모의투자에서만 켤 수 있습니다.")
    scheduler.set_enabled(on)
    if not on:
        return "자동 시작을 껐습니다."
    _py(str(SCRIPTS / "services.py"), "start", timeout=40)
    return f"자동 시작을 켰습니다. 다음 개장(한국시간 {scheduler.next_run() or '확인 불가'})에 현재 편성된 포드로 모의 운용을 개시합니다. 맥은 전원을 켜 두세요."


def restart_services() -> str:
    _no_replay()
    out = _py(str(SCRIPTS / "services.py"), "start", timeout=40)
    return "꺼져 있던 수집기를 켰습니다. " + " / ".join(out.splitlines())[:300]


def change_pod(pod: str) -> str:
    """포드 전환: 사이클·재현·다른 작업 중에는 금지(같은 파일을 겹쳐 쓰지 않는다). modes.set_pod 가 레거시 모드까지 맞춘다."""
    p = modes.normalize_pod(pod)
    if not p:
        raise Refused("알 수 없는 포드입니다.")
    _no_replay()
    running = _alive()
    if (load_json(DATA / "session.json", {}) or {}).get("active") or (running and (load_json(JOB_FILE, {}) or {}).get("kind") == "start"):
        raise Refused("투자 사이클이 도는 중에는 포드를 바꿀 수 없습니다. '사이클 중지' 후 바꾸세요.")
    if running:
        raise Refused("다른 작업이 실행 중입니다. 끝난 뒤에 포드를 바꾸세요.")
    try:
        modes.set_pod(p)
    except ValueError as e:
        raise Refused(str(e)[:200]) from None
    legacy = modes.PODS[p]["legacy"]
    modes.write_brief(legacy)
    note = ""
    try:                                 # 새로고침을 못 하거나 도중에 끊겨도 이전 pod 결과가 남지 않게 바로 갱신
        for step in ENGINE_STEPS:
            script, *args = step.split()
            _py(str(SCRIPTS / script), *args)
    except (Refused, OSError, subprocess.SubprocessError):
        note = " ⚠️ 포드 엔진 갱신에 실패했습니다. '데이터 새로고침'을 눌러 주세요."
    try:
        refresh_data()
        note += " 후보 종목과 차트분석을 새로 만드는 중입니다."
    except Refused:
        pass
    return f"{modes.PODS[p]['ko']} 포드로 바꿨습니다(운용 규칙 {modes.MODES[legacy]['ko']}). 보유 종목은 그대로입니다." + note


def rehearsal() -> str:
    """모의 리허설(doctor_v3 rehearsal, LLM 실호출 없음). 백그라운드 작업으로 돌고 진행은 /api/job 에서 본다."""
    _no_replay()
    if not is_paper():
        raise Refused("실전 모드에서는 웹에서 실행할 수 없습니다.")
    _spawn("rehearsal", "리허설(모의)", [PY, "scripts/doctor_v3.py", "rehearsal"], "doctor_v3.py")
    return "모의 리허설을 시작했습니다(실제 LLM·주문 없음). 결과는 기관 보고서의 rehearsal_daily 로 남습니다."


# ---------------------------------------------------------------- 점검(doctor_v3 check) 캐시
# 점검은 .env 를 읽으므로 대시보드 프로세스가 아니라 하위 프로세스에서 돈다. 화면은 캐시만 받는다(막지 않음).
DOCTOR_TTL = 300
_doctor_lock = threading.Lock()
_doctor: dict = {"ts": None, "rows": None, "running": False, "error": None, "_at": 0.0}


def _doctor_job() -> None:
    code = ("import sys, json; sys.path.insert(0, 'scripts'); import doctor_v3; "
            "print(json.dumps([list(r) for r in doctor_v3.run_check()], ensure_ascii=False))")
    rows, err = None, None
    try:
        r = subprocess.run([PY, "-c", code], cwd=str(ROOT), capture_output=True, text=True, timeout=180)
        line = (r.stdout.strip().splitlines() or [""])[-1]
        data = json.loads(line) if line.startswith("[") else None
        if isinstance(data, list):
            rows = [[str(x)[:300] for x in row[:3]] for row in data if isinstance(row, list) and len(row) >= 3]
        else:
            err = f"점검 실패(코드 {r.returncode})"
    except (subprocess.SubprocessError, OSError, ValueError):
        err = "점검 실행 실패 또는 시간 초과"
    import time
    with _doctor_lock:
        _doctor.update(running=False, error=err, _at=time.time())
        if rows is not None:
            _doctor.update(rows=rows, ts=datetime.now().isoformat(timespec="seconds"))


def doctor_status(force: bool = False) -> dict:
    """캐시된 점검 결과. 오래됐으면 백그라운드로 다시 돌린다."""
    import time
    with _doctor_lock:
        stale = time.time() - float(_doctor.get("_at") or 0) > DOCTOR_TTL
        if (force or stale or _doctor["rows"] is None) and not _doctor["running"]:
            _doctor["running"] = True
            threading.Thread(target=_doctor_job, daemon=True).start()
        return {k: v for k, v in _doctor.items() if not k.startswith("_")}


# ---------------------------------------------------------------- 분석 작업(모의에서만, 주문 없음)
ANALYSIS_JOBS = {
    "run_pod_scan": ("포드 후보 스캔", "pod_engines.py", ["scan"]),
    "run_portfolio_opt": ("포트폴리오 최적화", "portfolio_constructor.py", []),
    "run_alpha_dsl": ("알파 DSL 탐색", "alpha_factory.py", ["evolve"]),
    "refresh_telemetry": ("텔레메트리 갱신", "telemetry.py", []),
}


def analysis_job(action: str) -> str:
    label, script, args = ANALYSIS_JOBS[action]
    _no_replay()
    if not is_paper():
        raise Refused("실전 모드에서는 웹에서 실행할 수 없습니다.")
    if not (SCRIPTS / script).is_file():
        raise Refused(f"{label} 기능이 아직 설치되지 않았습니다.")
    _spawn(action, label, [PY, f"scripts/{script}", *args], script)
    return f"{label}을(를) 시작했습니다."


def run(action: str, body: dict, user: str) -> str:
    table = {
        "pod": lambda: change_pod(str(body.get("pod", ""))),
        "rehearsal": rehearsal,
        "start": lambda: start_cycle(str(body.get("mode", ""))),
        "stop": stop,
        "mode": lambda: change_mode(str(body.get("mode", ""))),
        "mode_info": mode_info,
        "shutdown": shutdown,
        "end_replay": end_replay,
        "auto_start": lambda: set_auto_start(body.get("on") is True),
        "restart_services": restart_services,
        "pause": lambda: set_halt(True),
        "resume": lambda: set_halt(False),
        "panic_sell": lambda: panic_sell(str(body.get("confirm", ""))),
        "status": account_status,
        "refresh": refresh_data,
        "send_journal": send_journal,
        **{name: (lambda n=name: analysis_job(n)) for name in ANALYSIS_JOBS},
    }
    if action not in table:
        raise Refused("알 수 없는 명령입니다.")
    result = "실패"
    try:
        with _lock:
            msg = table[action]()
        result = "완료"
        return msg
    except Refused as e:
        result = f"거절: {e}"
        raise
    except subprocess.TimeoutExpired:
        raise Refused("시간이 초과됐습니다. 잠시 뒤 다시 확인하세요.") from None
    finally:
        try:
            ACTION_LOG.parent.mkdir(parents=True, exist_ok=True)
            with open(ACTION_LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"), "user": user, "action": action,
                                    "result": result[:200]}, ensure_ascii=False) + "\n")
        except OSError:
            pass
