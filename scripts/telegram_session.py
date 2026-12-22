"""텔레그램 운용 지시: /start [pod] · /pod · /stop · /now · /site · /help. 등록된 채팅만 리스너가 넘겨준다."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import modes  # noqa: E402
import services  # noqa: E402
import session  # noqa: E402
from client_comms import compose, header, section, status_tag  # noqa: E402
from common import DATA as DATA_DIR, ROOT, load_json  # noqa: E402

COMPAT = {"/1": "1", "/2": "2", "/3": "3"}          # 옛 번호 명령 = /start 1·2·3
POD_GUIDE = "0 옴니 · 1 단타 · 2 이벤트 스윙 · 3 거시 장기 · 4 통계차익 중립 · 5 방어"
HELP = compose(
    "주인님, 텔레그램 지시 체계를 안내드립니다.",
    section("운용 개시 및 종료",
            "/start  현재 pod 로 모의 세션 즉시 개시",
            "/start <pod>  pod 지정 후 개시 (omni·micro·event·macro·statarb·shield 또는 0~5)",
            "/1 /2 /3  호환 별칭 (/start 1·2·3 과 동일)",
            "/stop  세션 종료 후 보고서 발송"),
    section("포트폴리오 및 현황 조회",
            "/status  NAV·수익률·보유 및 손절 여유",
            "/now  세션 진행 현황",
            "/site  운용 화면 접속 주소 (수집기 가동 포함)",
            "서버켜 · 서버꺼  사이트와 수집기 켜기·끄기",
            "시연시작 · 시연중지  15분 장 재생 시연 (모의)",
            "/help  지시 안내"),
    section("포드 편성",
            "/pod  현재 편성 조회",
            f"/pod [이름|번호]  {POD_GUIDE}",
            "투자 사이클 진행 중에는 전환할 수 없으며, 방어 pod 해제는 /pod 전환으로만 가능합니다."),
    section("리스크 통제 및 비상 조치",
            "/pause  신규 주문 중단 (보유 및 손절 보호 유지)",
            "/resume  주문 재개",
            "/panic_sell  전량 시장가 청산 및 매매 중단 (확인 절차 없이 즉시 집행)"),
    "운용 규칙: 단일 스윙 기반 위험 규칙 · 최대 7일 보유 · 당일 강제 청산 없음\n"
    "텔레그램 수신 서비스가 [가동] 중일 때만 응답합니다.",
)


def _head(title: str) -> str:
    return header(title, paper=common.is_paper(), pod=session.pod_label())


def help_text() -> str:
    return compose(_head("운용 지시 안내"), HELP)


def _reply(title: str, *blocks: str) -> str:
    return compose(_head(title), *blocks)


def parse_pod(raw: str) -> str | None:
    """pod 영문명·번호·별칭. '이벤트 스윙' 같은 표시 이름도 받는다."""
    key = raw.replace(" ", "")
    return modes.normalize_pod(raw) or next((p for p, v in modes.PODS.items() if v["ko"].replace(" ", "") == key), None)


def _cycle_running() -> bool:
    """대시보드의 pod 전환과 같은 조건: 세션 진행 중이거나 개시 작업이 도는 중."""
    if session.is_active():
        return True
    import web_control
    return bool(web_control._alive() and (load_json(web_control.JOB_FILE, {}) or {}).get("kind") == "start")


def switch_pod(pod: str) -> str | None:
    """pod 를 바꾼다. 거부하면 사유, 성공하면 None."""
    if _cycle_running():
        return "투자 사이클이 진행 중이어서 pod 를 전환하지 않았습니다. /stop 후 다시 지시해 주시기 바랍니다."
    modes.set_pod(pod)
    modes.write_brief()
    return None


def _unknown_pod(raw: str) -> str:
    return _reply("지시 처리 결과", f"주인님, {status_tag('거부')} 알 수 없는 pod 입니다: {raw[:30]}", section("선택 가능 pod", POD_GUIDE))


def pod_command(raw: str) -> str:
    if not raw:
        return _reply("포드 편성 현황", f"주인님, 현재 편성은 {session.pod_label()} 입니다.",
                      section("전환 지시", f"/pod [이름|번호]  {POD_GUIDE}"))
    pod = parse_pod(raw)
    if not pod:
        return _unknown_pod(raw)
    why = switch_pod(pod)
    if why:
        return _reply("포드 편성 결과", f"주인님, {status_tag('거부')} {why}")
    note = "방어 pod: 안전자산 외 신규 매수는 코드가 거부합니다." if pod == "shield" else None
    return _reply("포드 편성 결과", f"주인님, {status_tag('승인')} {modes.PODS[pod]['ko']} pod 로 전환했습니다.",
                  section("유의", "보유 종목과 손실 한도는 그대로입니다.", note))


def start_command(raw: str) -> str:
    if session.is_active():
        note = f"주인님, {status_tag('주의')} 세션 진행 중에는 pod 를 바꾸지 않습니다." if raw else ""
        return compose(session.status_text(), note)
    if raw:
        pod = parse_pod(raw)
        if not pod:
            return _unknown_pod(raw)
        if modes.get_pod() == "shield" and pod != "shield":
            return _reply("지시 처리 결과", f"주인님, {status_tag('차단')} 방어 pod 는 /start 로 해제되지 않습니다.",
                          section("다음 조치", f"/pod {pod} 전환 후 /start"))
        why = switch_pod(pod)
        if why:
            return _reply("지시 처리 결과", f"주인님, {status_tag('거부')} {why}")
    try:
        return session.launch()
    except ValueError as e:
        return _reply("모의 세션 개시 결과", f"주인님, {status_tag('차단')} 세션을 개시하지 않았습니다.", section("사유", str(e)), section("편성", f"{session.pod_label()} 로 전환된 상태입니다") if raw else "")


def start_site(runner=subprocess.run) -> str:
    r = runner([sys.executable, str(ROOT / "scripts" / "services.py"), "start"], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    lead = (f"주인님, {status_tag('가동')} 사이트와 수집기를 가동했습니다." if r.returncode == 0
            else f"주인님, {status_tag('주의')} 사이트를 가동하지 못했습니다.")
    return _reply("접속 안내", lead, section("접속 주소", *services.address_lines()))


def korean_command(text: str) -> str:
    """"서버 켜", "시연 시작" 처럼 띄어 써도 같은 지시로 본다."""
    return "".join((text or "").split()).lstrip("/").rstrip(".!")


KOREAN = ("서버켜", "서버꺼", "시연시작", "시연중지")
DEMO_PID = DATA_DIR / "pids" / "demo.pid"


def demo_running() -> int | None:
    try:
        pid = int(DEMO_PID.read_text())
        r = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
    except (OSError, ValueError):
        return None
    return pid if "demo_day.py" in r.stdout else None


def stop_site(runner=subprocess.run) -> str:
    r = runner([sys.executable, str(ROOT / "scripts" / "services.py"), "stop"], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    ok = r.returncode == 0
    return _reply("서버 종료", f"주인님, {status_tag('승인' if ok else '주의')} " + ("사이트와 수집기를 껐습니다. 텔레그램 수신은 유지합니다." if ok else "서버를 끄지 못했습니다."))


def last_session(now: datetime) -> str:
    """뉴욕 시각 기준으로 이미 마감한 가장 최근 평일 (휴장일은 따지지 않는다)."""
    d = now.date() if now.hour >= 16 else now.date() - timedelta(days=1)
    while d.weekday() > 4:
        d -= timedelta(days=1)
    return d.isoformat()


def start_demo(spawn=subprocess.Popen, day: str | None = None) -> str:
    if demo_running():
        return _reply("시연", f"주인님, {status_tag('거부')} 시연이 이미 진행 중입니다.")
    site = start_site()
    if day is None:                                   # 뉴욕 기준 직전 평일
        day = last_session(datetime.now(ZoneInfo("America/New_York")))
    DEMO_PID.parent.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "logs").mkdir(parents=True, exist_ok=True)
    with open(DATA_DIR / "logs" / "demo.log", "ab") as log:
        p = spawn([sys.executable, "-u", str(ROOT / "scripts" / "demo_day.py"), day, "--minutes", "15", "--send"],
                  cwd=str(ROOT), stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True,
                  env={**os.environ, "PAPER_TRADING": "True"})
    DEMO_PID.write_text(str(p.pid))
    return _reply("시연 시작", f"주인님, {status_tag('가동')} {day} 장 재생 시연을 시작했습니다. 약 15분 뒤 결과를 보내겠습니다.",
                  site.split("\n", 1)[-1])


def stop_demo() -> str:
    pid = demo_running()
    if not pid:
        return _reply("시연", "주인님, 진행 중인 시연이 없습니다.")
    os.kill(pid, signal.SIGINT)
    return _reply("시연 중지", f"주인님, {status_tag('승인')} 시연을 중지했습니다.")


def handle(text: str) -> str | None:
    """이 모듈이 처리하는 명령이면 답장 문자열, 아니면 None (기존 리스너 명령으로 넘어간다)."""
    words = (text or "").strip().split()
    if not words:
        return None
    korean = korean_command(text)
    if korean in KOREAN:
        return {"서버켜": start_site, "서버꺼": stop_site, "시연시작": start_demo, "시연중지": stop_demo}[korean]()
    cmd = words[0].split("@")[0].lower()
    arg = " ".join(words[1:])
    if cmd == "/start":
        return start_command(arg)
    if cmd in COMPAT:
        return start_command(COMPAT[cmd])
    if cmd == "/pod":
        return pod_command(arg)
    if cmd == "/stop":
        return session.request_stop()
    if cmd == "/now":
        return session.status_text()
    if cmd == "/site":
        return start_site()
    if cmd == "/help":
        return help_text()
    return None
