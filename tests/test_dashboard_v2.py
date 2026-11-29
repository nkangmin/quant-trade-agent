import http.client
import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dashboard  # noqa: E402
import dashboard_auth as da  # noqa: E402
from test_dashboard import data_dir  # noqa: E402,F401

PW = "correct-horse-battery"


@pytest.fixture
def srv(data_dir, monkeypatch):
    monkeypatch.setattr(dashboard.modes, "DYNAMIC_FILE", data_dir / "universe_dynamic.json")
    admins = data_dir / "admins.json"
    da.add_admin("alice", PW, admins)
    s = dashboard.make_server(0, admins_path=admins)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s.server_address[1], data_dir, admins
    s.shutdown()
    s.server_close()


def call(port, method, path, body=None, headers=None, cookie=None):
    h = dict(headers or {})
    if cookie:
        h["Cookie"] = cookie
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h.setdefault("X-Swarm", "1")
        h["Content-Type"] = "application/json"
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request(method, path, body=data, headers=h)
    r = c.getresponse()
    raw = r.read()
    c.close()
    try:
        js = json.loads(raw)
    except ValueError:
        js = None
    return r.status, dict(r.getheaders()), js


def login(port, pw=PW, user="alice"):
    st, hd, js = call(port, "POST", "/api/login", {"user": user, "password": pw})
    return st, (hd.get("Set-Cookie", "").split(";")[0] or None), hd


def test_api_requires_login(srv):
    port, *_ = srv
    for p in ("/api/snapshot", "/api/tickers", "/api/chart?symbol=AAPL", "/api/book?symbol=AAPL", "/api/news"):
        assert call(port, "GET", p)[0] == 401
    st, _, js = call(port, "GET", "/api/me")
    assert st == 200 and js["user"] is None and js["has_admin"] is True


def test_login_cookie_flags_and_logout(srv):
    port, *_ = srv
    st, ck, hd = login(port)
    assert st == 200 and ck.startswith("swarm_session=")
    sc = hd["Set-Cookie"]
    assert "HttpOnly" in sc and "SameSite=Strict" in sc
    assert call(port, "GET", "/api/snapshot", cookie=ck)[0] == 200
    assert call(port, "GET", "/api/me", cookie=ck)[2]["user"] == "alice"
    call(port, "POST", "/api/logout", {}, cookie=ck)
    assert call(port, "GET", "/api/snapshot", cookie=ck)[0] == 401


def test_secure_cookie_behind_https_proxy(srv):
    port, *_ = srv
    st, hd, js = call(port, "POST", "/api/login", {"user": "alice", "password": PW}, headers={"X-Forwarded-Proto": "https"})
    assert st == 200, js
    assert "Secure" in hd["Set-Cookie"]


def test_bad_login_and_lockout(srv):
    port, *_ = srv
    for _ in range(da.FAIL_LIMIT):
        assert login(port, "wrong-password-xx")[0] == 401
    assert login(port)[0] == 429
    assert call(port, "POST", "/api/login", {"user": "nobody", "password": "x"})[0] == 401


def test_csrf_and_body_limits(srv):
    port, *_ = srv
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("POST", "/api/login", body=json.dumps({"user": "alice", "password": PW}), headers={"Content-Type": "application/json"})
    assert c.getresponse().status == 403
    st, *_ = call(port, "POST", "/api/login", {"user": "alice", "password": PW}, headers={"Origin": "http://evil.example"})
    assert st == 403
    st, *_ = call(port, "POST", "/api/login", {"user": "a", "password": "x" * 5000})
    assert st == 413
    assert call(port, "POST", "/api/snapshot", {})[0] == 405


def test_no_admin_means_no_data(data_dir, tmp_path):
    s = dashboard.make_server(0, admins_path=tmp_path / "none.json")
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        st, _, js = call(s.server_address[1], "GET", "/api/snapshot")
        assert st == 503 and js["error"] == "no_admin"
    finally:
        s.shutdown()
        s.server_close()


def test_domain_host_allowed_only_when_configured(srv, monkeypatch):
    port, *_ = srv
    assert call(port, "GET", "/api/me", headers={"Host": "mymac.tail1234.ts.net"})[0] == 403
    monkeypatch.setenv("DASHBOARD_HOSTS", "mymac.tail1234.ts.net")
    assert call(port, "GET", "/api/me", headers={"Host": "mymac.tail1234.ts.net"})[0] == 200
    assert call(port, "GET", "/api/me", headers={"Host": "evil.example"})[0] == 403


def test_tickers_chart_book_news_focus(srv):
    port, d, _ = srv
    _, ck, _ = login(port)
    t = call(port, "GET", "/api/tickers", cookie=ck)[2]
    syms = [x["symbol"] for x in t["tickers"]]
    assert syms[0] == "AAPL" and {x["tag"] for x in t["tickers"]} == {"held"} and "NVDA" not in syms   # 투자하지 않은 후보는 탭이 없다
    (d / "executions.json").write_text(json.dumps({"results": [{"ticker": "AAPL", "side": "BUY", "status": "FILLED", "avg_price": 355.5}]}))
    (d / "charts").mkdir()
    rows = [[1_700_000_000 + i * 86400, 100 + i, 101 + i, 99 + i, 100.5 + i, 1000] for i in range(30)]
    (d / "charts" / "AAPL.json").write_text(json.dumps({"symbol": "AAPL", "asof": "x", "source": "yfinance", "daily": rows, "m5": rows[:5]}))
    (d / "ta").mkdir()
    (d / "ta" / "AAPL.json").write_text(json.dumps({"symbol": "AAPL", "score": 40, "levels": {"support": [98.0], "resistance": [140.0]}}))
    ch = call(port, "GET", "/api/chart?symbol=AAPL&tf=d", cookie=ck)[2]
    assert len(ch["candles"]) == 30 and isinstance(ch["candles"][0]["time"], str)
    kinds = {l["kind"] for l in ch["lines"]}
    assert {"avg", "stop", "support", "resistance"} <= kinds and ch["markers"][0]["side"] == "BUY"
    m5 = call(port, "GET", "/api/chart?symbol=AAPL&tf=m5", cookie=ck)[2]
    assert len(m5["candles"]) == 5 and isinstance(m5["candles"][0]["time"], int)
    assert call(port, "GET", "/api/chart?symbol=../../x", cookie=ck)[0] == 400
    assert call(port, "GET", "/api/chart?symbol=ZZZZ", cookie=ck)[2]["candles"] == []
    (d / "orderbook").mkdir()
    (d / "orderbook" / "AAPL.json").write_text(json.dumps({"symbol": "AAPL", "asks": [{"price": 1, "volume": 2}], "bids": [], "spread": None}))
    assert call(port, "GET", "/api/book?symbol=AAPL", cookie=ck)[2]["asks"][0]["volume"] == 2
    (d / "news_digest.md").write_text("[뉴스]\n- 헤드라인")
    assert call(port, "GET", "/api/news", cookie=ck)[2]["lines"][1] == "- 헤드라인"
    assert call(port, "POST", "/api/focus", {"symbol": "AAPL"}, cookie=ck)[0] == 200
    assert json.loads((d / "focus.json").read_text())["symbol"] == "AAPL"
    assert call(port, "POST", "/api/focus", {"symbol": "EVIL"}, cookie=ck)[0] == 400
    assert call(port, "POST", "/api/focus", {"symbol": "AAPL"})[0] == 401


def test_snapshot_has_status_and_talk(srv):
    port, d, _ = srv
    _, ck, _ = login(port)
    (d / "chat_log.json").write_text(json.dumps([{"ts": "t", "agent": "05", "ch": "trade", "to": "06", "text": "<b>x</b> 반박"},
                                                  {"agent": "99", "ch": "trade", "text": "bad"}]))
    snap = call(port, "GET", "/api/snapshot", cookie=ck)[2]
    assert snap["status"]["mode"] in ("beast", "scalp", "long") and len(snap["status"]["modes"]) == 3
    assert [m["agent"] for m in snap["talk"]] == ["05"]


def test_chat_messages_carry_time(tmp_path, monkeypatch):
    import log_step
    path = tmp_path / "debate.json"
    log_step.record_step("03", {"agent": "03", "regime": "SIDEWAYS", "risk_appetite": 5, "reason": "x"}, path)
    msgs, _ = dashboard.build_chat(json.loads(path.read_text()), None)
    spoken = [m for m in msgs if m["agent"] == "03"]
    assert spoken and len(spoken[0]["ts"]) == 19 and spoken[0]["ts"][10] == "T"
