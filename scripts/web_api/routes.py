"""라우트. 조립은 dashboard.py 의 build_* 를 재사용하고, 여기서는 인증·입력 검사·응답만 한다."""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, PlainTextResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

import common
import dashboard as d  # noqa: E402
import host_metrics
import dashboard_auth
import insights
import org_chart
import research_view
import scheduler
import trade_journal
import usage_board
import web_control
from web_api import sse, v12
from web_api.security import (ApiError, check_csrf, current_user, reply, require_user, require_user_passive,
                              session_cookie, token)
from web_api import security

public = APIRouter()
api = APIRouter(dependencies=[Depends(require_user)])
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
GET = ["GET", "HEAD"]

CHART_TTL, CHART_CACHE_MAX = 30, 200
_chart_cache: dict[str, tuple[float, dict | None]] = {}
_chart_lock = threading.Lock()
_login_lock = threading.Lock()


def get(router, path):
    return router.api_route(path, methods=GET)


def _view(request: Request) -> str:
    return "live" if request.query_params.get("view") == "live" else "paper"


def _q(request: Request, name: str) -> str:
    return request.query_params.get(name, "")


def _data_json(name: str) -> dict:
    j = d._read_path(d.DATA / name)
    return j if isinstance(j, dict) else {}


def _symbol(request: Request) -> str:
    sym = d.valid_symbol(_q(request, "symbol"))
    if not sym:
        raise ApiError(400, {"error": "bad_symbol"})
    return sym


# ---------------------------------------------------------------- 공개
@get(public, "/healthz")
def healthz():
    return PlainTextResponse("ok")


@get(public, "/favicon.ico")
def favicon():
    return Response(status_code=204)


@get(public, "/api/me")
def me(request: Request):
    st = request.app.state
    user = current_user(request)
    has_admin = bool(dashboard_auth.load_admins(st.admins_path)) or not st.auth_required
    return reply({"user": user, "label": web_control.role_label(user) if user else None, "has_admin": has_admin})


# ---------------------------------------------------------------- 쓰기 (모두 X-Swarm: 1 + Origin 검사)
async def post_body(request: Request) -> dict:
    check_csrf(request)
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = -1
    if declared < 0 or declared > d.MAX_BODY:
        raise ApiError(413, {"error": "too_large"})
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > d.MAX_BODY:
            raise ApiError(413, {"error": "too_large"})
    try:
        body = json.loads(raw or b"{}")
        if not isinstance(body, dict):
            raise ValueError
    except (ValueError, RecursionError):
        raise ApiError(400, {"error": "bad_json"}) from None
    return body


@public.post("/api/login")
def login(request: Request, body: dict = Depends(post_body)):
    st = request.app.state
    ip = request.client.host if request.client else "?"
    user, pw = str(body.get("user", ""))[:40], str(body.get("password", ""))[:200]
    with _login_lock:                      # 동시에 여러 번 시도해 잠금 횟수를 건너뛰지 못하게 한 번에 하나씩
        wait = st.sessions.locked(ip, user)
        if wait:
            return reply({"error": "locked", "retry_after": wait}, 429)
        if not dashboard_auth.verify(user, pw, st.admins_path):
            st.sessions.fail(ip, user)
            return reply({"error": "bad_credentials"}, 401)
        tok = st.sessions.login_ok(ip, user)
    return reply({"user": user.strip().lower(), "label": web_control.role_label(user.strip())},
                 headers=session_cookie(request, tok, dashboard_auth.SESSION_ABS))


@public.post("/api/setup")
def setup(request: Request, body: dict = Depends(post_body)):
    """처음 한 번: 관리자가 하나도 없을 때, 이 맥 자신(루프백·프록시 아님)에서만 첫 계정을 만든다."""
    st = request.app.state
    ip = request.client.host if request.client else "?"
    local_host = security.host_name(request.headers.get("host", "")) in security.LOCAL_NAMES
    if ip not in ("127.0.0.1", "::1") or not local_host or security.proxied(request.headers):
        return reply({"error": "local_only"}, 403)
    user, pw = str(body.get("user", ""))[:40], str(body.get("password", ""))[:200]
    with _login_lock:
        if dashboard_auth.load_admins(st.admins_path):
            return reply({"error": "already_setup"}, 409)
        try:
            dashboard_auth.add_admin(user, pw, st.admins_path)
        except ValueError as e:
            return reply({"error": "invalid", "message": str(e)}, 400)
        tok = st.sessions.login_ok(ip, user)
    return reply({"user": user.strip().lower(), "label": web_control.role_label(user.strip())},
                 headers=session_cookie(request, tok, dashboard_auth.SESSION_ABS))


@public.post("/api/logout")
def logout(request: Request, body: dict = Depends(post_body)):
    request.app.state.sessions.logout(token(request))
    return reply({"ok": True}, headers=session_cookie(request, "", 0))


@public.post("/api/command")
def command(request: Request, body: dict = Depends(post_body)):
    user = require_user(request)
    try:
        msg = web_control.run(str(body.get("action", "")), body, user)
    except web_control.Refused as e:
        return reply({"ok": False, "message": str(e)}, 409)
    except Exception as e:  # noqa: BLE001
        return reply({"ok": False, "message": f"명령 실패: {type(e).__name__}"}, 500)
    return reply({"ok": True, "message": msg[:2000]})


@public.post("/api/focus")
def focus(request: Request, body: dict = Depends(post_body)):
    user = require_user(request)
    sym = d.valid_symbol(body.get("symbol") if isinstance(body.get("symbol"), str) else "")
    if not sym:
        return reply({"error": "bad_symbol"}, 400)
    prev = _data_json("focus.json").get("recent")
    prev = prev if isinstance(prev, dict) else {}
    recent = dict(sorted({**prev, sym: time.time()}.items(), key=lambda kv: -d.num(kv[1]))[:5])
    common.save_json(d.DATA / "focus.json", {"symbol": sym, "recent": recent, "by": user,
                                             "ts": datetime.now().isoformat(timespec="seconds")})
    return reply({"focus": sym})


# ---------------------------------------------------------------- 스냅샷·스트림
_PAPER = [0.0, True]


def _paper_mode() -> bool:
    """웹 프로세스는 설정 파일을 읽지 않으므로 하위 프로세스에서 판정한다(60초 캐시). 판정 실패는 실전으로 본다."""
    if time.time() - _PAPER[0] > 60:
        try:
            _PAPER[:] = [time.time(), web_control.is_paper()]
        except Exception:  # noqa: BLE001
            _PAPER[:] = [time.time(), False]
    return _PAPER[1]


def snapshot_payload(view: str) -> dict:
    version = d.full_version()
    snap = d.build_snapshot(view)
    snap["status"] = d.build_status()
    snap["talk"] = d.build_talk()
    snap["paper"] = _paper_mode()          # 앱이 모의/실전을 추정하지 않게 서버가 알려준다
    snap["version"] = version
    return snap


@get(api, "/api/snapshot")
def snapshot(request: Request):
    view = _view(request)
    etag = f'"{d.full_version()}-{view}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return reply(snapshot_payload(view), headers={"ETag": etag})


@public.get("/api/stream")
async def stream(request: Request):
    require_user_passive(request)
    st = request.app.state
    if st.streams >= sse.MAX_STREAMS:
        return reply({"error": "too_many_streams"}, 503)
    view = _view(request)
    return sse.CountedResponse(st, sse.stream(st, lambda: current_user(request, touch=False) is not None
                                        and (not st.auth_required or bool(dashboard_auth.load_admins(st.admins_path))),
                                        lambda: snapshot_payload(view)),
                             media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------- 차트·호가·뉴스
def fetch_bars(sym: str) -> dict | None:
    """실시간이 끊긴 종목의 지연 시세(yfinance)를 받아 메모리에 30초 둔다(실패도 30초 기억). 디스크에는 쓰지 않는다."""
    if d.replay_running():                                 # 과거 재현 중에는 미래 시세를 가져오지 않는다
        return None
    with _chart_lock:
        hit = _chart_cache.get(sym)
        if hit and hit[0] > time.time():
            return hit[1]
        data = None
        try:
            import futures_risk
            import market_feed
            is_future = sym in futures_risk.CONTRACTS and sym not in common.LIQUID_UNIVERSE
            name = f"{sym}=F" if is_future else common.yahoo_symbol(sym)
            daily = market_feed.download([name], "1d", "2y")
            intra = market_feed.download([name], "5m", "5d")
            minute = market_feed.download([name], "1m", "5d")
            if name in daily or name in intra:
                data = {"source": "yfinance", "asof": datetime.now().isoformat(timespec="seconds"),
                        "daily": market_feed._rows(daily[name], 260) if name in daily else [],
                        "m5": market_feed._rows(intra[name], 400) if name in intra else [],
                        "m1": market_feed._rows(minute[name], 2000) if name in minute else []}
        except Exception as e:  # noqa: BLE001
            print(f"{sym} 차트 조회 실패: {type(e).__name__}")
        if len(_chart_cache) >= CHART_CACHE_MAX:
            _chart_cache.pop(min(_chart_cache, key=lambda k: _chart_cache[k][0]))
        _chart_cache[sym] = (time.time() + CHART_TTL, data)
        return data


@get(api, "/api/tickers")
def tickers(request: Request):
    return reply(d.build_tickers(_view(request)))


@get(api, "/api/chart")
def chart(request: Request):
    return reply(d.build_chart(_symbol(request), _q(request, "tf") or "d", _view(request), fetch=fetch_bars))


@get(api, "/api/book")
def book(request: Request):
    return reply(d.build_book(_symbol(request)))


@get(api, "/api/microstructure")
def microstructure(request: Request):
    sym = _symbol(request)
    usable = d.replay_running() or d.book_live(sym)          # 지난·추정 호가로 만든 지표는 보이지 않는다
    return reply({"symbol": sym, "data": (_data_json(f"microstructure/{sym}.json") or None) if usable else None})


@get(api, "/api/market_home")
def market_home(request: Request):
    return reply(d.home_view.build_home(d.DATA, _q(request, "country") or "all", _q(request, "kind") or "tamount",
                                        _q(request, "duration") or "realtime"))


@get(api, "/api/market_stock")
def market_stock(request: Request):
    r = d.home_view.build_stock(d.DATA, _q(request, "symbol") or "")
    return reply(r or {"error": "bad_symbol"}, 200 if r else 400)


@get(api, "/api/news")
def news(request: Request):
    return reply(d.build_news(_q(request, "symbol")))


# ---------------------------------------------------------------- 장부·포드·분석
@get(api, "/api/runtime_metrics")
def runtime_metrics(request: Request):
    return reply(host_metrics.collect(getattr(request.app.state, "streams", None)))


@get(api, "/api/futures")
def futures(request: Request):
    return reply(d.build_futures(_view(request)))


@get(api, "/api/pods")
def pods():
    return reply(d.build_pods())


@get(api, "/api/pod_signals")
def pod_signals():
    j = _data_json("pod_engine.json")
    c = j.get("candidates")
    return reply({"pod": j.get("pod"), "ts": j.get("ts"), "candidates": c if isinstance(c, (list, dict)) else []})


@get(api, "/api/portfolio_opt")
def portfolio_opt():
    j = _data_json("portfolio_opt.json")
    rows = j.get("rows")
    return reply({"ts": j.get("ts"), "method": j.get("method"),
                  "rows": [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else [],
                  "cash_weight": j.get("cash_weight"), "notes": j.get("notes") or []})


TCA_FIELDS = ("delay_bps", "spread_bps", "impact_bps", "timing_bps", "total_tca_bps")


@get(api, "/api/tca")
def tca():
    try:
        with open(d.DATA / "tca_log.jsonl", "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 262_144))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        lines = []
    rows = []
    for line in lines[-201:]:
        try:
            r = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(r, dict):
            rows.append(r)
    rows = rows[-200:]
    averages = {}
    for k in TCA_FIELDS:
        vals = [r[k] for r in rows if isinstance(r.get(k), (int, float)) and abs(r[k]) < 1e12]
        averages[k] = round(sum(vals) / len(vals), 3) if vals else None
    return reply({"rows": rows, "count": len(rows), "averages": averages})


@get(api, "/api/telemetry")
def telemetry():
    return reply(d.build_telemetry())


@get(api, "/api/watchdog")
def watchdog():
    j = _data_json("watchdog_alerts.json")
    alerts = j.get("alerts")
    return reply({"ts": j.get("ts"), "alerts": [a for a in alerts if isinstance(a, dict)][-200:] if isinstance(alerts, list) else []})


@get(api, "/api/research")
def research():
    return reply(research_view.build(d.ROOT))


@get(api, "/api/v12")
def v12_panel():
    return reply(v12.build(d.DATA, d._read_path))


@get(api, "/api/alpha_dsl")
def alpha_dsl():
    stats = None
    try:
        import alpha_factory
        fn = getattr(alpha_factory, "dsl_stats", None)
        stats = fn() if fn else None
    except Exception as e:  # noqa: BLE001
        print(f"alpha_dsl 통계 실패: {type(e).__name__}")
    return reply({"available": bool(stats), "stats": stats or {}})


@get(api, "/api/performance")
def performance(request: Request):
    return reply(insights.performance(d.active_state(_view(request))))


@get(api, "/api/usage")
def usage():
    usage_board.refresh_if_stale()
    return reply(d.read_usage())


@get(api, "/api/org")
def org():
    usage_board.refresh_if_stale()
    return reply(org_chart.build(d.AGENTS, d.DATA))


@get(api, "/api/system")
def system():
    out = insights.system(d.DATA)
    auto = scheduler.config()
    out["auto"] = {"enabled": auto["enabled"], "next": scheduler.next_run(), "last": auto["last_result"], "last_date": auto["last_date"]}
    return reply(out)


@get(api, "/api/doctor")
def doctor():
    return reply(d.build_doctor())


@get(api, "/api/job")
def job():
    return reply(web_control.job_status())


# ---------------------------------------------------------------- 매매일지·보고서
def _date(request: Request) -> str | None:
    date = _q(request, "date")
    return date if date.isascii() else None


@get(api, "/api/journal")
def journal(request: Request):
    return reply(d.build_journal(_date(request)))


@get(api, "/api/journal.xlsx")
def journal_xlsx(request: Request):
    date = d.build_journal(_date(request))["date"]
    body = trade_journal.build_xlsx(date, d.active_state(_view(request)) or {"cash_usd": 0, "positions": {}})
    return Response(body, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="trade_journal_{date}.xlsx"'})


@get(api, "/api/reports")
def reports():
    return reply({"reports": d.list_reports()})


def _report_bytes(path) -> bytes:
    if path is None:
        raise ApiError(404, {"error": "not_found"})
    try:
        if path.stat().st_size > d.MAX_REPORT_BYTES:
            raise ApiError(413, {"error": "too_large"})
        return path.read_bytes()
    except OSError:
        raise ApiError(404, {"error": "not_found"}) from None


@get(api, "/api/report")
def report(request: Request):
    path = d.resolve_report(_q(request, "name"))
    body = _report_bytes(path)
    headers = {"Content-Security-Policy": "default-src 'none'; sandbox"}
    if path.suffix == ".xlsx" or _q(request, "download") == "1":
        headers["Content-Disposition"] = f'attachment; filename="{path.name}"'
    return Response(body, headers={**headers, "Content-Type": d.REPORT_TYPES[path.suffix]})


MOBILE_HEAD = (b'<meta name="viewport" content="width=device-width, initial-scale=1">'
               b"<style>body{overflow-wrap:anywhere}img,svg{max-width:100%;height:auto}"
               b"table{display:block;max-width:100%;overflow-x:auto}pre{white-space:pre-wrap}</style>")


@get(api, "/api/report_preview")
def report_preview(request: Request):
    body = _report_bytes(d.resolve_preview(_q(request, "name")))
    if b'name="viewport"' not in body:
        head = re.search(rb"<head[^>]*>", body, re.I)
        at = head.end() if head else 0
        if not head:
            doctype = re.match(rb"\s*<!doctype[^>]*>", body, re.I)     # doctype 앞에 넣으면 쿼크 모드가 된다
            at = doctype.end() if doctype else 0
        body = body[:at] + MOBILE_HEAD + body[at:]
    return Response(body, headers={"Content-Type": "text/html; charset=utf-8", "Content-Security-Policy": d.PREVIEW_CSP,
                                   "X-Frame-Options": "SAMEORIGIN"})


# ---------------------------------------------------------------- 정적 파일 (허용 목록만, 마지막에 등록)
static = APIRouter()


@get(static, "/{path:path}")
def static_file(path: str):
    entry = d.STATIC_FILES.get("/" + path)
    if not entry or not (d.WEB / entry[0]).is_file():
        return PlainTextResponse("not found", status_code=404)
    return FileResponse(d.WEB / entry[0], headers={"Content-Type": entry[1]})
