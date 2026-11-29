"""PreToolUse(Bash) 훅: 위험 명령 차단. stdin 으로 Claude Code 훅 JSON 을 받는다. exit 2 = 차단."""
import json
import re
import sys

BLOCK = [
    (r"\.env\b(?!\.example)", ".env 접근 금지"),
    (r"token_cache", "토큰 캐시 접근 금지"),
    (r"rm\s+-rf", "rm -rf 금지"),
    (r"\bcurl\b|\bwget\b", "직접 네트워크 호출 금지 (fetch_market_data.py 사용)"),
    (r"admins\.json|live_armed", "관리자 계정/무장 파일 접근 금지"),
    (r"arm_live\.py(?!\s+--disarm)", "실전 자동 집행 무장은 사용자만 합니다 (Claude Code 입력창에서 ! 로 직접 실행)"),
    (r"execute_order\.py.*--live", None),  # 아래에서 별도 처리
]


def main() -> int:
    # fail-closed: 어떤 오류든 차단(exit 2). exit 1 은 Claude Code 가 차단으로 보지 않는다.
    try:
        return check(json.load(sys.stdin))
    except Exception as e:
        sys.stderr.write(f"BLOCKED: 훅 오류로 차단 ({type(e).__name__})\n")
        return 2


def check(payload) -> int:
    cmd = (payload.get("tool_input") or {}).get("command", "")
    for pat, msg in BLOCK:
        if re.search(pat, cmd):
            if msg is None:
                # --live --auto 는 execute_order.py 가 (1) .env LIVE_AUTONOMOUS (2) 오늘의 사용자 승인(arm) 을 직접 검사한다.
                if re.search(r"--live\b.*--auto\b|--auto\b.*--live\b", cmd):
                    continue
                sys.stderr.write("BLOCKED: --live 실전 주문은 에이전트가 직접 실행할 수 없습니다. 사용자가 터미널에서 직접 실행하세요.\n")
                return 2
            sys.stderr.write(f"BLOCKED: {msg}\n")
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
