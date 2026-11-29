"""텔레그램 대화 흐름: /start → 모드 질문 → /1 /2 /3 → 세션 시작. 등록된 채팅만 리스너가 넘겨준다."""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import session  # noqa: E402
from common import DATA, ROOT, load_json, save_json  # noqa: E402

PENDING = DATA / "tg_pending.json"
ASK_TTL = 600
CHOICE = {"/1": "beast", "/2": "scalp", "/3": "long"}
DEFAULT_CHOICE = "/1"
QUESTION = ("어떤 모드로 투자할까요?\n"
            "/1 야수 모드: 급등주 초단타, 당일 정리\n"
            "/2 스윙 모드: 며칠~7일 보유\n"
            "/3 장기투자 모드: 우량주 분할 매수")
HELP = "\n".join([
    "📖 주인님, 텔레그램 명령어 모음입니다.",
    "",
    "■ 투자 시작·종료 (모의투자)",
    "/start  1번 야수(단타) 모드로 바로 시작",
    "/1  야수 모드 (급등주 단타)",
    "/2  스윙 모드 (며칠~7일)",
    "/3  장기투자 모드 (우량주 분할 매수)",
    "/start 2  모드를 한 번에 지정해 시작",
    "/stop  세션 종료 후 보고서 발송",
    "",
    "■ 확인",
    "/now  세션 상태 (라운드·수익률·보유)",
    "/status  계좌 현황",
    "/site  사이트와 수집기 켜기",
    "/help  이 명령어 모음",
    "",
    "■ 비상",
    "/pause  신규 주문만 중단 (보유 유지)",
    "/resume  중단 해제",
    "/panic_sell  전량 시장가 청산 + 매매 중단 (확인 없이 바로 실행)",
    "",
    "다른 모드는 /start 2 또는 /start 3 으로 보내 주십시오.",
    "텔레그램 리스너가 켜져 있어야 응답합니다.",
])


def start_site(runner=subprocess.run) -> str:
    r = runner([sys.executable, str(ROOT / "scripts" / "services.py"), "start"], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    return "사이트와 수집기를 켰습니다. 맥북: http://127.0.0.1:8501" if r.returncode == 0 else "사이트를 켜지 못했습니다."


def handle(text: str, now: float | None = None) -> str | None:
    """이 모듈이 처리하는 명령이면 답장 문자열, 아니면 None (기존 리스너 명령으로 넘어간다)."""
    now = now or time.time()
    words = (text or "").strip().split()
    if not words:
        return None
    cmd = words[0].split("@")[0].lower()
    if cmd == "/start":
        if session.is_active():
            return session.status_text()
        arg = f"/{words[1]}" if len(words) > 1 else DEFAULT_CHOICE      # 단타 위주: 번호가 없으면 1번으로 바로 시작
        if arg not in CHOICE:
            save_json(PENDING, {"ts": now})
            return QUESTION
        cmd = arg
        save_json(PENDING, {"ts": now})
    if cmd in CHOICE:
        asked = (load_json(PENDING, {}) or {}).get("ts", 0)
        if now - asked > ASK_TTL:
            return "먼저 /start 를 보내세요."
        PENDING.unlink(missing_ok=True)
        try:
            return session.launch(CHOICE[cmd])
        except ValueError as e:
            return f"시작하지 않았습니다. {e}"
    if cmd == "/stop":
        return session.request_stop()
    if cmd == "/now":
        return session.status_text()
    if cmd == "/site":
        return start_site()
    if cmd == "/help":
        return HELP
    return None
