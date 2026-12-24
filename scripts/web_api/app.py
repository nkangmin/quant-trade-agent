"""FastAPI 앱. 127.0.0.1 에만 바인딩한다(밖으로는 Tailscale serve 만). 이 프로세스는 .env·토스 키를 읽지 않는다."""
from __future__ import annotations

import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from starlette.middleware.gzip import GZipMiddleware  # noqa: E402

from web_api import routes  # noqa: E402
import dashboard_auth  # noqa: E402
from web_api.security import ApiError, Guard, Sessions, reply  # noqa: E402

HOST = "127.0.0.1"


def create_app(auth_required: bool = True, admins_path: Path | None = None,
               sse_interval: float = 1.5, heartbeat: float = 15.0) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)      # 로그인 없이 보이는 문서 화면을 만들지 않는다
    app.state.auth_required = auth_required
    app.state.admins_path = admins_path
    app.state.sessions = Sessions(stamp=lambda u: dashboard_auth.stamp(u, admins_path))
    app.state.sse_interval, app.state.heartbeat, app.state.streams = sse_interval, heartbeat, 0

    @app.exception_handler(ApiError)
    def api_error(request, exc: ApiError):
        return reply(exc.payload, exc.status)

    app.include_router(routes.public)
    app.include_router(routes.api)
    app.include_router(routes.static)
    app.add_middleware(GZipMiddleware, minimum_size=1000)               # text/event-stream 은 압축하지 않는다
    app.add_middleware(Guard)                                           # 마지막에 추가한 것이 가장 바깥
    return app


def bind(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((HOST, port))
    except OSError:
        sock.close()
        raise
    return sock


def make_uvicorn(app: FastAPI) -> uvicorn.Server:
    # proxy_headers=False: X-Forwarded-For 로 접속 IP(로그인 잠금 단위)를 바꿀 수 없게 한다.
    # timeout_graceful_shutdown: 열린 SSE 때문에 '중지'가 멈추지 않게 한다.
    return uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, proxy_headers=False,
                                         server_header=False, ws="none", timeout_graceful_shutdown=3))


app = create_app()
