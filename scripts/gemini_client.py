"""Gemini REST 클라이언트(순수 requests). 키는 환경변수 GEMINI_API_KEY 에서만 읽고 어디에도 기록하지 않는다.

테스트에서는 http 인자(post 함수)를 주입한다. 실제 호출은 키가 있을 때만 일어난다.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

DEFAULT_MODELS = {"pro": "gemini-2.5-pro", "flash": "gemini-2.5-flash"}
MODELS = dict(DEFAULT_MODELS)      # 하위 호환 이름. 실제 모델은 model_for() 가 환경변수로 덮어쓴다.
ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
TIMEOUT = 45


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
    return api_key() is not None


def generate(prompt: str, tier: str = "flash", json_mode: bool = True, http=None, max_tokens: int = 1024, temperature: float = 0.0,
             system_instruction: str | None = None) -> str:
    """텍스트를 돌려준다. 실패하면 GeminiError(kind). 키는 URL 이 아닌 헤더로 보낸다."""
    key = api_key()
    if not key:
        raise GeminiError("GEMINI_API_KEY 없음", "no_key")
    model = model_for(tier)
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens}}
    if system_instruction:
        body["systemInstruction"] = {"parts": [{"text": str(system_instruction)}]}
    if json_mode:
        body["generationConfig"]["responseMimeType"] = "application/json"
    if http is None:
        import requests
        http = requests.post
    try:
        r = http(ENDPOINT.format(model=model), json=body, headers={"x-goog-api-key": key, "Content-Type": "application/json"}, timeout=TIMEOUT)
    except Exception as e:
        kind = "timeout" if "timeout" in type(e).__name__.lower() or "timed out" in str(e).lower() else "error"
        raise GeminiError(f"요청 실패: {type(e).__name__}", kind)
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
        try:
            out = generate('{"ping": "ok"} 라고만 JSON 으로 답하라.', tier=tier, http=http, max_tokens=32)
            print(f"{tier} ({model_for(tier)}): 성공 ({len(out)}자)")
        except GeminiError as e:
            print(f"{tier} ({model_for(tier)}): 실패 [{e.kind}] {e}")
            rc = 1
    return rc


if __name__ == "__main__":
    if "--smoke" in sys.argv[1:]:
        sys.exit(smoke())
    print("사용법: python scripts/gemini_client.py --smoke")
