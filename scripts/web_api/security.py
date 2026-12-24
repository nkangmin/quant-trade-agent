"""Host 허용 목록 · 로그인 세션 · CSRF · 쿠키 · 보안 헤더 · 비밀 필드 제거.

계정·잠금·세션 만료(무활동 12시간 / 절대 24시간)는 dashboard_auth.py 를 그대로 쓴다.
"""
from __future__ import annotations

import math
import re
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.datastructures import Headers, MutableHeaders

import dashboard
import dashboard_auth

LOCAL_NAMES = ("127.0.0.1", "localhost", "[::1]")
IDENT_RE = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
COUNT_RE = re.compile(r"tokens|token_(saving|count|used|left|budget|pct)", re.I)
BENIGN_KEYS = {"key_risk_acknowledged"}


class ApiError(Exception):
    def __init__(self, status: int, payload: dict):
        self.status, self.payload = status, payload


class Sessions(dashboard_auth.Sessions):
    def peek(self, tok: str | None) -> str | None:
        """만료 검사만 하고 '마지막 활동'은 갱신하지 않는다. 열린 SSE 가 무활동 만료를 미루면 안 된다."""
        if not tok:
            return None
        now = self.clock()
        with self._lock:
            s = self._s.get(tok)
            if not s or now - s["last"] > dashboard_auth.SESSION_IDLE or now - s["start"] > dashboard_auth.SESSION_ABS or not self.current(s):
                return None
            return s["user"]


def scrub(obj, depth: int = 0):
    """dashboard.scrub_secrets 와 같은 이름 규칙. 식별자 'key' 값과 토큰 '개수' 숫자는 남긴다. NaN/inf 는 null."""
    if depth > 12:
        return None
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            name = str(k)
            if (dashboard.SECRET_KEY_RE.search(name) and name not in BENIGN_KEYS
                    and not (name == "key" and isinstance(v, str) and IDENT_RE.match(v))
                    and not (COUNT_RE.search(name) and (v is None or isinstance(v, (int, float))))):
                continue
            out[k] = scrub(v, depth + 1)
        return out
    if isinstance(obj, (list, tuple)):
        return [scrub(v, depth + 1) for v in obj]
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    return obj


def reply(obj, status: int = 200, headers: dict | None = None) -> JSONResponse:
    return JSONResponse(scrub(obj), status_code=status, headers=headers)


def host_name(host: str) -> str:
    h = host.strip().lower()
    if h.startswith("["):
        return h[: h.find("]") + 1]
    return h.rsplit(":", 1)[0]


def host_ok(host: str, port: int) -> bool:
    return host.strip().lower() in LOCAL_NAMES or dashboard.host_allowed(host, port)


def proxied(headers) -> bool:
    """프록시(테일스케일 등)를 거친 흔적이 있으면 로그인 생략을 허용하지 않는다."""
    return any(k.startswith(("x-forwarded-", "tailscale-")) or k in ("forwarded", "x-real-ip", "cf-connecting-ip")
               for k in (h.lower() for h in headers.keys()))


def is_https(headers) -> bool:
    return headers.get("x-forwarded-proto", "").lower() == "https"


def token(request: Request) -> str | None:
    return request.cookies.get(dashboard.COOKIE)


def current_user(request: Request, touch: bool = True) -> str | None:
    st = request.app.state
    if not st.auth_required and not proxied(request.headers) and host_name(request.headers.get("host", "")) in LOCAL_NAMES:
        return "dev"
    return (st.sessions.get if touch else st.sessions.peek)(token(request))


def _require(request: Request, touch: bool) -> str:
    st = request.app.state
    if st.auth_required and not dashboard_auth.load_admins(st.admins_path):
        raise ApiError(503, {"error": "no_admin", "message": "관리자 계정이 없습니다. 터미널에서 python scripts/dashboard_auth.py add 아이디"})
    user = current_user(request, touch)
    if not user:
        raise ApiError(401, {"error": "login_required"})
    return user


def require_user(request: Request) -> str:
    return _require(request, True)


def require_user_passive(request: Request) -> str:
    return _require(request, False)


def check_csrf(request: Request) -> None:
    host = request.headers.get("host", "").lower()
    origin = request.headers.get("origin")
    if request.headers.get("x-swarm") != "1" or (origin is not None and urlsplit(origin).netloc.lower() != host):
        raise ApiError(403, {"error": "csrf"})


def session_cookie(request: Request, value: str, max_age: int) -> dict:
    secure = "; Secure" if is_https(request.headers) else ""
    return {"Set-Cookie": f"{dashboard.COOKIE}={value}; HttpOnly; SameSite=Lax; Path=/; Max-Age={max_age}{secure}"}


class Guard:
    """가장 바깥 ASGI 계층: Host 검사 후 모든 응답에 보안 헤더를 붙인다(라우트가 정한 값이 우선)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        extra = dict(dashboard.SECURITY_HEADERS)
        if is_https(headers):
            extra["Strict-Transport-Security"] = "max-age=15552000"

        async def secured(message):
            if message["type"] == "http.response.start":
                out = MutableHeaders(scope=message)
                for k, v in extra.items():
                    out.setdefault(k, v)
            await send(message)

        hosts = headers.getlist("host")
        if len(hosts) != 1 or not host_ok(hosts[0], scope["server"][1]):
            return await PlainTextResponse("forbidden host", status_code=403)(scope, receive, secured)
        await self.app(scope, receive, secured)
