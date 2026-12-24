"""Gemini REST 클라이언트(순수 requests). 키는 환경변수 GEMINI_API_KEY 에서만 읽고 어디에도 기록하지 않는다.

테스트에서는 http 인자(post 함수)를 주입한다. 실제 호출은 키가 있을 때만 일어난다.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

# 2026-12-18 ListModels·실호출 확인. 이 키는 Pro 계열 쿼터가 없어(429) pro 등급도 Flash 계열을 쓴다.
DEFAULT_MODELS = {"pro": "gemini-3-flash-preview", "flash": "gemini-3.5-flash-lite"}
MODELS = dict(DEFAULT_MODELS)      # 하위 호환 이름. 실제 모델은 model_for() 가 환경변수로 덮어쓴다.
ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
TIMEOUT = 120
PRO_TIMEOUT = 300
CONNECT_TIMEOUT = 15
RETRY_503_WAIT = 5             # 과부하(503)는 잠깐 쉬고 1회 재시도
THINKING_BUDGET = {"flash": 1024, "pro": 4096}   # 무한 추론으로 인한 타임아웃 방지
MIN_OUTPUT = 8192        # 사고형 모델은 사고(thinking) 토큰도 출력 한도에서 빠져, 작게 잡으면 본문 없이 끝날 수 있다


class GeminiError(RuntimeError):
    def __init__(self, msg: str, kind: str = "error"):
        super().__init__(msg)
        self.kind = kind          # quota | timeout | auth | error | no_key


def api_key() -> str | None:
    common.load_env()
    return os.environ.get("GEMINI_API_KEY") or None


def model_for(tier: str) -> str:
    """등급 → 모델 이름. GEMINI_MODEL_PRO / GEMINI_MODEL_FLASH 환경변수가 기본값을 덮어쓴다."""
    t = tier if tier in DEFAULT_MODELS else "flash"
    return (os.environ.get(f"GEMINI_MODEL_{t.upper()}") or "").strip() or DEFAULT_MODELS[t]


def available() -> bool:
    return not common.solo_claude() and api_key() is not None


def thinking_config(tier: str) -> dict:
    """GEMINI_THINKING_BUDGET(정수) > GEMINI_THINKING_LEVEL > 등급 기본값."""
    budget = (os.environ.get("GEMINI_THINKING_BUDGET") or "").strip()
    try:
        return {"thinkingBudget": int(budget)}
    except ValueError:
        pass
    level = (os.environ.get("GEMINI_THINKING_LEVEL") or "").strip()
    if level:
        return {"thinkingLevel": level}
    return {"thinkingBudget": THINKING_BUDGET["pro" if tier == "pro" else "flash"]}


def _note_call() -> None:
    """실제 호출 1회를 일일 카운터에 올린다(대시보드 사용량용). 실패해도 호출을 막지 않는다."""
    try:
        import usage
        usage.note_gemini_call()
    except Exception:       # noqa: BLE001
        pass


def generate(prompt: str, tier: str = "flash", json_mode: bool = True, http=None, max_tokens: int = 1024, temperature: float = 0.0,
             system_instruction: str | None = None, retry: bool = True) -> str:
    """텍스트를 돌려준다. 실패하면 GeminiError(kind). 키는 URL 이 아닌 헤더로 보낸다."""
    if common.solo_claude():
        raise GeminiError("SOLO_CLAUDE: 외부 AI 를 부르지 않는다", "no_key")
    key = api_key()
    if not key:
        raise GeminiError("GEMINI_API_KEY 없음", "no_key")
    model = model_for(tier)
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": temperature, "maxOutputTokens": max(max_tokens, MIN_OUTPUT)}}
    if system_instruction:
        body["systemInstruction"] = {"parts": [{"text": str(system_instruction)}]}
    if json_mode:
        body["generationConfig"]["responseMimeType"] = "application/json"
    body["generationConfig"]["thinkingConfig"] = thinking_config(tier)
    real_call = http is None
    if real_call:
        import requests
        http = requests.post
    read_timeout = max(TIMEOUT, PRO_TIMEOUT) if tier == "pro" else TIMEOUT

    def post():
        for attempt in ((1, 2) if retry else (2,)):   # ReadTimeout·503 만 1회 재시도. retry=False 는 호출 1번
            try:
                res = http(ENDPOINT.format(model=model), json=body, headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                            timeout=(CONNECT_TIMEOUT, read_timeout))
                if getattr(res, "status_code", 200) == 503 and attempt == 1:
                    time.sleep(RETRY_503_WAIT)
                    continue
                return res
            except Exception as e:
                name = type(e).__name__.lower()
                if "readtimeout" in name and attempt == 1:
                    continue
                kind = "timeout" if "timeout" in name or "timed out" in str(e).lower() else "error"
                raise GeminiError(f"요청 실패: {type(e).__name__}", kind)

    r = post()
    if real_call:
        _note_call()
    if getattr(r, "status_code", 200) == 400 and retry:   # thinkingConfig 를 모르는 모델
        del body["generationConfig"]["thinkingConfig"]
        r = post()
    code = getattr(r, "status_code", 200)
    if code == 429:
        raise GeminiError("쿼터 초과", "quota")
    if code in (401, 403):
        raise GeminiError("인증 거부", "auth")
    if code >= 400:
        raise GeminiError(f"HTTP {code}", "error")
    try:
        return r.json()["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, ValueError, TypeError):
        raise GeminiError("응답 형식 오류", "error")


def smoke(http=None) -> int:
    """명시 호출 때만 실제 연결을 시험한다. 키는 출력하지 않는다. 키가 없으면 안내만 한다."""
    if not available():
        print("Gemini 키(환경변수 GEMINI_API_KEY)가 없어 시험하지 않습니다. 키를 설정한 뒤 다시 실행하세요.")
        return 0
    rc = 0
    for tier in ("flash", "pro"):
        started = time.monotonic()
        try:
            out = generate('{"ping": "ok"} 라고만 JSON 으로 답하라.', tier=tier, http=http, max_tokens=32)
            print(f"{tier} ({model_for(tier)}): 성공 ({len(out)}자, {time.monotonic() - started:.1f}초)")
        except GeminiError as e:
            print(f"{tier} ({model_for(tier)}): 실패 [{e.kind}] {e} ({time.monotonic() - started:.1f}초)")
            rc = 1
    return rc


if __name__ == "__main__":
    if "--smoke" in sys.argv[1:]:
        sys.exit(smoke())
    print("사용법: python scripts/gemini_client.py --smoke")
