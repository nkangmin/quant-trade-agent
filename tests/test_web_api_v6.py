"""FastAPI 백엔드: 라우트·인증·Host·쿠키·CSRF·비밀 제거·경로 순회·SSE. 외부 호출 없음."""
import gzip
import http.client
import json
import sys
import threading
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dashboard  # noqa: E402
import dashboard_auth as da  # noqa: E402
import insights  # noqa: E402
import market_feed  # noqa: E402
import scheduler  # noqa: E402
import web_control as wc  # noqa: E402
from test_dashboard import data_dir  # noqa: E402,F401
from web_api import app as web  # noqa: E402
from web_api import routes  # noqa: E402
from web_api.security import scrub  # noqa: E402

PW = "correct-horse-battery"
TS_HOST = "quant-trade-agent.tail1.ts.net"

API_GETS = [
    "/api/snapshot", "/api/tickers", "/api/chart?symbol=AAPL", "/api/book?symbol=AAPL", "/api/microstructure?symbol=AAPL",
    "/api/news?symbol=AAPL", "/api/futures", "/api/pods", "/api/pod_signals", "/api/portfolio_opt", "/api/tca",
    "/api/telemetry", "/api/watchdog", "/api/research", "/api/alpha_dsl", "/api/performance", "/api/usage", "/api/org",
    "/api/system", "/api/runtime_metrics", "/api/doctor", "/api/job", "/api/journal", "/api/journal.xlsx", "/api/reports",
]


@pytest.fixture(autouse=True)
def isolate(data_dir, monkeypatch):  # noqa: F811
    monkeypatch.setattr(wc, "DATA", data_dir)
    for name, filename in (("JOB_FILE", "web_job.json"), ("JOB_LOG", "web_job.log"), ("ACTION_LOG", "web_actions.log"),
                           ("ROLES_FILE", "admin_roles.json")):
        monkeypatch.setattr(wc, name, data_dir / filename)
    monkeypatch.setattr(wc, "_proc", None)
    monkeypatch.setattr(wc, "doctor_status", lambda force=False: {"ts": None, "rows": [], "running": False, "error": None})
    monkeypatch.setattr(scheduler, "CONFIG", data_dir / "auto_start.json")
    monkeypatch.setattr(scheduler, "DATA", data_dir)
    monkeypatch.setattr(dashboard.modes, "DYNAMIC_FILE", data_dir / "universe_dynamic.json")
    monkeypatch.setattr(insights.system, "__defaults__", (None, lambda name: None))       # ps 를 부르지 않는다
    monkeypatch.setattr(market_feed, "download", lambda symbols, interval, period: {})     # 네트워크 차단
    routes._chart_cache.clear()
    monkeypatch.setattr(routes.host_metrics.services, "PIDS", data_dir / "pids")
    routes.host_metrics._cache.clear()


def serve(app):
    sock = web.bind(0)
    server = web.make_uvicorn(app)
    t = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    t.start()
    for _ in range(500):
        if server.started:
            break
        time.sleep(0.01)
    assert server.started

    def stop():
        server.should_exit = True
        t.join(10)
        sock.close()
    return sock.getsockname()[1], stop


@pytest.fixture
def srv(data_dir):  # noqa: F811
    admins = data_dir / "admins.json"
    da.add_admin("alice", PW, admins)
    app = web.create_app(admins_path=admins, sse_interval=0.05, heartbeat=0.2)
    port, stop = serve(app)
    yield types.SimpleNamespace(port=port, app=app, data=data_dir, admins=admins)
    stop()


def call(port, method, path, body=None, headers=None, cookie=None):
    h = dict(headers or {})
    if cookie:
        h["Cookie"] = cookie
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        h.setdefault("X-Swarm", "1")
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request(method, path, body=data, headers=h)
    r = c.getresponse()
    raw = r.read()
    hd = {k.lower(): v for k, v in r.getheaders()}
    c.close()
    if hd.get("content-encoding") == "gzip":
        raw = gzip.decompress(raw)
    js = json.loads(raw) if raw and hd.get("content-type", "").startswith("application/json") else raw
    return r.status, hd, js


def login(port, pw=PW, headers=None):
    st, hd, _ = call(port, "POST", "/api/login", {"user": "alice", "password": pw}, headers=headers)
    return st, hd.get("set-cookie", "").split(";")[0] or None, hd


def test_every_route_needs_login_and_survives_missing_files(srv):
    for p in API_GETS:
        assert call(srv.port, "GET", p)[0] == 401, p
    assert call(srv.port, "GET", "/api/stream")[0] == 401
    st, ck, _ = login(srv.port)
    assert st == 200
    for p in API_GETS:
        assert call(srv.port, "GET", p, cookie=ck)[0] == 200, p
    for f in srv.data.glob("*.json"):                        # 자료 파일이 하나도 없어도 500 이 아니다
        if f.name != "admins.json":
            f.unlink()
    for p in API_GETS:
        assert call(srv.port, "GET", p, cookie=ck)[0] == 200, p
    assert call(srv.port, "GET", "/api/portfolio_opt", cookie=ck)[2]["rows"] == []
    assert call(srv.port, "GET", "/api/watchdog", cookie=ck)[2] == {"ts": None, "alerts": []}
    assert call(srv.port, "GET", "/api/pod_signals", cookie=ck)[2]["candidates"] == []


def test_every_registered_api_get_answers_200_when_logged_in(srv):
    reports = srv.data / "reports"
    reports.mkdir()
    (reports / "2026-12-01_daily.html").write_text("<!doctype html><html><head></head><body>r</body></html>")
    (srv.data / "toss_home.json").write_text(json.dumps({"stocks": {"AAPL": {}}}))     # 종목 화면은 홈 자료에 있는 종목만
    query = {"/api/market_stock": "?symbol=AAPL", "/api/report": "?name=2026-12-01_daily.html",
             "/api/report_preview": "?name=2026-12-01_daily.html"}
    listed = {p.split("?")[0]: p for p in API_GETS}
    paths = [r.path for router in (routes.public, routes.api) for r in router.routes
             if "GET" in r.methods and r.path.startswith("/api/") and r.path != "/api/stream"]     # 스트림은 따로 검사
    assert set(listed) <= set(paths)
    _, ck, _ = login(srv.port)
    for p in paths:
        full = listed.get(p, p + query.get(p, ""))
        if p != "/api/me":
            assert call(srv.port, "GET", full)[0] == 401, p
        assert call(srv.port, "GET", full, cookie=ck)[0] == 200, p


def test_public_routes_and_security_headers(srv):
    st, hd, body = call(srv.port, "GET", "/healthz")
    assert (st, body) == (200, b"ok")
    assert "default-src 'none'" in hd["content-security-policy"] and hd["x-content-type-options"] == "nosniff"
    assert hd["referrer-policy"] == "no-referrer" and "server" not in hd and "strict-transport-security" not in hd
    assert "strict-transport-security" in call(srv.port, "GET", "/healthz", headers={"X-Forwarded-Proto": "https"})[1]
    assert call(srv.port, "GET", "/api/me")[2] == {"user": None, "label": None, "has_admin": True}
    assert call(srv.port, "GET", "/")[0] == 200 and call(srv.port, "HEAD", "/app.js")[0] == 200
    for p in ("/docs", "/openapi.json", "/.env", "/data/admins.json", "/%2e%2e/.env", "/..%2f.env", "//etc/passwd"):
        assert call(srv.port, "GET", p)[0] == 404, p
    assert call(srv.port, "PUT", "/api/snapshot")[0] == 405


def test_host_allowlist(srv):
    (srv.data / "dashboard_hosts.txt").write_text(TS_HOST + "\n")
    for host in (TS_HOST, "localhost", "127.0.0.1", "[::1]", f"localhost:{srv.port}"):
        assert call(srv.port, "GET", "/healthz", headers={"Host": host})[0] == 200, host
    (srv.data / "dashboard_hosts.txt").write_text("mine.tail1.ts.net\n")
    assert call(srv.port, "GET", "/healthz", headers={"Host": "mine.tail1.ts.net"})[0] == 200
    for host in ("evil.example.com", f"attacker.com:{srv.port}", "localhost:1", f"{TS_HOST}.evil.com"):
        assert call(srv.port, "GET", "/healthz", headers={"Host": host})[0] == 403, host


def test_no_login_mode_still_requires_login_for_proxied_requests(data_dir):  # noqa: F811
    admins = data_dir / "admins.json"
    da.add_admin("alice", PW, admins)
    (data_dir / "dashboard_hosts.txt").write_text(TS_HOST + "\n")
    port, stop = serve(web.create_app(auth_required=False, admins_path=admins))
    try:
        assert call(port, "GET", "/api/snapshot")[0] == 200
        for h in ({"X-Forwarded-For": "100.64.0.2"}, {"X-Forwarded-Host": TS_HOST}, {"X-Forwarded-Anything": "1"},
                  {"Tailscale-User-Login": "a@b"}, {"Forwarded": "for=1.2.3.4"}, {"Host": TS_HOST}):
            assert call(port, "GET", "/api/snapshot", headers=h)[0] == 401, h
    finally:
        stop()


def test_no_admin_gives_503(data_dir):  # noqa: F811
    port, stop = serve(web.create_app(admins_path=data_dir / "none.json"))
    try:
        st, _, js = call(port, "GET", "/api/snapshot")
        assert st == 503 and js["error"] == "no_admin"
    finally:
        stop()


def test_cookie_attributes_logout_and_lockout(srv):
    _, ck, hd = login(srv.port)
    sc = hd["set-cookie"]
    assert all(x in sc for x in ("HttpOnly", "SameSite=Lax", "Path=/", "Max-Age=86400")) and "Secure" not in sc
    assert "Secure" in login(srv.port, headers={"X-Forwarded-Proto": "https"})[2]["set-cookie"]
    assert call(srv.port, "POST", "/api/logout", {}, cookie=ck)[0] == 200
    assert call(srv.port, "GET", "/api/snapshot", cookie=ck)[0] == 401
    codes = [login(srv.port, pw="nope-nope-nope", headers={"X-Forwarded-For": f"10.0.0.{i}"})[0] for i in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429           # X-Forwarded-For 를 바꿔도 잠금을 피하지 못한다


def test_csrf_and_body_limits(srv):
    _, ck, _ = login(srv.port)
    for path in ("/api/login", "/api/logout", "/api/focus", "/api/command"):
        assert call(srv.port, "POST", path, {}, headers={"X-Swarm": "0"}, cookie=ck)[0] == 403, path
        assert call(srv.port, "POST", path, {}, headers={"Origin": "https://evil.example.com"}, cookie=ck)[0] == 403, path
        assert call(srv.port, "POST", path, {}, headers={"Origin": "null"}, cookie=ck)[0] == 403, path
    same = {"Origin": f"http://127.0.0.1:{srv.port}"}
    assert call(srv.port, "POST", "/api/focus", {"symbol": "ibm"}, headers=same, cookie=ck)[2] == {"focus": "IBM"}
    assert json.loads((srv.data / "focus.json").read_text())["symbol"] == "IBM"
    for bad in ("../x", "A/B", "TOOLONGX", "", 5, None):
        assert call(srv.port, "POST", "/api/focus", {"symbol": bad}, cookie=ck)[0] == 400, bad
    assert call(srv.port, "POST", "/api/focus", {"symbol": "IBM"})[0] == 401
    assert call(srv.port, "POST", "/api/command", {"action": "stop"})[0] == 401
    assert call(srv.port, "POST", "/api/focus", b"x" * 3000, cookie=ck)[0] == 413
    assert call(srv.port, "POST", "/api/focus", b"[1]", cookie=ck)[0] == 400


def test_commands_analysis_jobs_are_paper_only(srv, monkeypatch):
    _, ck, _ = login(srv.port)
    spawned = []
    monkeypatch.setattr(wc, "_spawn", lambda kind, label, cmd, needle, env=None: spawned.append(cmd[1:]))
    monkeypatch.setattr(wc, "is_paper", lambda: False)
    for action in wc.ANALYSIS_JOBS:
        assert call(srv.port, "POST", "/api/command", {"action": action}, cookie=ck)[0] == 409
    assert not spawned and call(srv.port, "POST", "/api/command", {"action": "order"}, cookie=ck)[0] == 409
    monkeypatch.setattr(wc, "is_paper", lambda: True)
    for action in wc.ANALYSIS_JOBS:
        assert call(srv.port, "POST", "/api/command", {"action": action}, cookie=ck)[0] == 200, action
    assert spawned == [["scripts/pod_engines.py", "scan"], ["scripts/portfolio_constructor.py"],
                       ["scripts/alpha_factory.py", "evolve"], ["scripts/telemetry.py"]]


def test_secrets_are_scrubbed_but_identifiers_survive(srv):
    assert scrub({"api_key": "x", "key": "Sk-LIVE-abc", "access_token": "t", "client_secret": "s", "password": 1,
                  "a": [{"refresh_token": "r", "key": "beast", "input_tokens": 3, "n": float("nan")}]}) \
        == {"a": [{"key": "beast", "input_tokens": 3, "n": None}]}
    (srv.data / "pod_engine.json").write_text(json.dumps({"pod": "micro", "candidates": [{"symbol": "AAPL", "api_key": "LEAK1"}]}))
    (srv.data / "watchdog_alerts.json").write_text(json.dumps({"ts": 1, "alerts": [{"symbol": "AAPL", "token": "LEAK2"}]}))
    (srv.data / "tca_log.jsonl").write_text('{"symbol":"AAPL","total_tca_bps":4,"secret":"LEAK3"}\nbroken\n{"total_tca_bps":2}\n')
    _, ck, _ = login(srv.port)
    for p in ("/api/pod_signals", "/api/watchdog", "/api/tca", "/api/snapshot"):
        assert "LEAK" not in json.dumps(call(srv.port, "GET", p, cookie=ck)[2]), p
    tca = call(srv.port, "GET", "/api/tca", cookie=ck)[2]
    assert tca["count"] == 2 and tca["averages"]["total_tca_bps"] == 3
    snap = call(srv.port, "GET", "/api/snapshot", cookie=ck)[2]
    assert snap["status"]["modes"][0]["key"]                     # 화면이 쓰는 모드 key 는 남는다


def test_path_traversal_and_report_preview(srv):
    reports = srv.data / "reports"
    reports.mkdir()
    (reports / "2026-12-01_daily.html").write_text("<!doctype html><html><head></head><body>r</body></html>")
    (srv.data / "secret.md").write_text("LEAK")
    _, ck, _ = login(srv.port)
    for bad in ("../secret.md", "..%2Fsecret.md", "%2Fetc%2Fpasswd", "..%5Csecret.md", "2026-12-01_daily.html%00.txt", ""):
        for route in ("report", "report_preview"):
            st, _, body = call(srv.port, "GET", f"/api/{route}?name={bad}", cookie=ck)
            assert st == 404 and "LEAK" not in str(body), (route, bad)
    for route in ("chart", "book", "microstructure"):
        for bad in ("..%2Fadmins", "%2Fetc", "A%2F..", ""):
            assert call(srv.port, "GET", f"/api/{route}?symbol={bad}", cookie=ck)[0] == 400, (route, bad)
    st, hd, body = call(srv.port, "GET", "/api/report_preview?name=2026-12-01_daily.html", cookie=ck)
    assert st == 200 and body.startswith(b"<!doctype html>") and b'name="viewport"' in body
    assert "sandbox" in hd["content-security-policy"] and "script-src" not in hd["content-security-policy"]
    assert hd["x-frame-options"] == "SAMEORIGIN"


def test_gzip_and_etag(srv):
    _, ck, _ = login(srv.port)
    st, hd, _ = call(srv.port, "GET", "/api/snapshot", headers={"Accept-Encoding": "gzip"}, cookie=ck)
    assert st == 200 and hd["content-encoding"] == "gzip"
    assert call(srv.port, "GET", "/api/snapshot", headers={"If-None-Match": hd["etag"]}, cookie=ck)[0] == 304


def test_chart_fetches_missing_symbol_once(srv, monkeypatch):
    import pandas as pd
    calls = []

    def fake(symbols, interval, period):
        calls.append((symbols[0], interval))
        frame = pd.DataFrame({c: [1.0, 2.0] for c in ("open", "high", "low", "close", "volume")},
                             index=pd.to_datetime(["2026-12-01", "2026-12-02"], utc=True))
        return {symbols[0]: frame}
    monkeypatch.setattr(market_feed, "download", fake)
    _, ck, _ = login(srv.port)
    for _ in range(2):
        js = call(srv.port, "GET", "/api/chart?symbol=MES&tf=d", cookie=ck)[2]
    assert len(js["candles"]) == 2 and js["source"] == "yfinance" and calls == [("MES=F", "1d"), ("MES=F", "5m"), ("MES=F", "1m")]
    (srv.data / "replay_active.json").write_text("{}")
    assert call(srv.port, "GET", "/api/chart?symbol=IBM", cookie=ck)[2]["candles"] == [] and len(calls) == 3


def read_events(response, until, limit=10.0):
    seen, name, end = {}, None, time.time() + limit
    while time.time() < end and not until(seen):
        line = response.fp.readline()
        if not line:
            break
        line = line.decode().rstrip("\r\n")
        if line.startswith("event: "):
            name = line[7:]
        elif line.startswith("data: "):
            seen.setdefault(name, []).append(json.loads(line[6:]))
    return seen


def open_stream(port, ck):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", "/api/stream", headers={"Cookie": ck, "Accept-Encoding": "gzip"})
    r = c.getresponse()
    r.chunked = False                      # 청크 경계 줄은 'event:'·'data:' 가 아니라서 그냥 지나간다
    return c, r


def test_stream_delivers_events_and_stops_when_session_ends(srv):
    _, ck, _ = login(srv.port)
    token = ck.split("=", 1)[1]
    before = srv.app.state.sessions._s[token]["last"]
    c, r = open_stream(srv.port, ck)
    assert r.status == 200 and r.getheader("content-type").startswith("text/event-stream")
    assert r.getheader("content-encoding") is None and r.getheader("x-content-type-options") == "nosniff"
    got = read_events(r, lambda s: {"snapshot", "telemetry", "job", "heartbeat"} <= set(s))
    assert got["snapshot"][0]["view"] == "paper"
    (srv.data / "toss").mkdir()
    (srv.data / "toss" / "AAPL.quote.json").write_text(json.dumps({"price": {"last": 401.5, "ts": 1}}))
    got = read_events(r, lambda s: "quote" in s)
    assert got["quote"][0]["quotes"]["AAPL"]["last"] == 401.5
    assert srv.app.state.sessions._s[token]["last"] == before       # 열린 스트림은 무활동 만료를 미루지 않는다
    srv.app.state.sessions.logout(token)
    deadline = time.time() + 10
    while srv.app.state.streams and time.time() < deadline:
        time.sleep(0.05)
    assert srv.app.state.streams == 0
    c.close()


def test_dashboard_main_runs_uvicorn_app(monkeypatch):
    ran = []
    monkeypatch.setattr(web, "make_uvicorn", lambda app: types.SimpleNamespace(
        run=lambda sockets: ran.append((app.state.auth_required, sockets[0].getsockname()[0]))))
    assert dashboard.main(["--port", "0"]) == 0 and dashboard.main(["--port", "0", "--no-login"]) == 0
    assert ran == [(True, "127.0.0.1"), (False, "127.0.0.1")]


def test_live_mode_blocks_web_resume_rehearsal_and_hides_keys(monkeypatch):
    import services
    import web_control as wc
    from web_api import routes
    monkeypatch.setattr(wc, "is_paper", lambda: False)
    monkeypatch.setattr(wc, "_spawn", lambda *a: pytest.fail("실전에서 실행됨"))
    for action in ("resume", "rehearsal"):
        with pytest.raises(wc.Refused):
            wc.run(action, {}, "u")
    monkeypatch.setattr(routes, "_PAPER", [0.0, True])
    assert routes._paper_mode() is False
    keys = {"TOSS_CLIENT_ID": "a", "TELEGRAM_BOT_TOKEN": "b", "GEMINI_API_KEY": "c", "PATH": "/bin", "PAPER_TRADING": "False"}
    assert services.web_env(keys) == {"PATH": "/bin", "PAPER_TRADING": "False"}


def test_first_run_setup_creates_admin_once_and_only_locally(data_dir):  # noqa: F811
    path = data_dir / "fresh_accounts.json"
    port, stop = serve(web.create_app(admins_path=path))
    try:
        assert call(port, "POST", "/api/setup", {"user": "me", "password": "short"})[0] == 400
        assert call(port, "POST", "/api/setup", {"user": "owner1", "password": "a-long-pass-123"},
                    headers={"X-Forwarded-For": "100.64.0.9"})[0] == 403          # 프록시를 거치면 거부
        assert not path.exists()
        st, hd, js = call(port, "POST", "/api/setup", {"user": "Owner1", "password": "a-long-pass-123"})
        assert st == 200 and js["user"] == "owner1" and "set-cookie" in hd
        assert call(port, "POST", "/api/setup", {"user": "other1", "password": "another-pass-456"})[0] == 409   # 두 번째는 거부
        assert call(port, "POST", "/api/login", {"user": "owner1", "password": "a-long-pass-123"})[0] == 200
    finally:
        stop()
