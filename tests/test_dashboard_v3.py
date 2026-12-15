import http.client
import json
import re
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dashboard  # noqa: E402
import dashboard_auth as da  # noqa: E402
from test_dashboard import data_dir  # noqa: E402,F401

WEB = Path(__file__).resolve().parent.parent / "dashboard"


def _serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def get(port, path, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("GET", path, headers=headers or {})
    r = c.getresponse()
    raw = r.read()
    hdr = dict(r.getheaders())
    c.close()
    return r.status, hdr, raw


@pytest.fixture
def authed(data_dir):
    s = _serve(dashboard.make_server(0, auth_required=False))
    yield s.server_address[1], data_dir
    s.shutdown()
    s.server_close()


@pytest.fixture
def locked(data_dir):
    acct = data_dir / "acct_test.json"
    da.add_admin("alice", "correct-horse-battery", acct)
    s = _serve(dashboard.make_server(0, admins_path=acct))
    yield s.server_address[1]
    s.shutdown()
    s.server_close()


def seed(d):
    (d / "anip_bus").mkdir()
    (d / "anip_bus" / "latest.json").write_text(json.dumps({"ts": "t", "symbols": {"AAPL": {
        "beliefs": [{"family": "claude", "p_up": 0.6, "api_key": "x"}],
        "fused": {"p_up": 0.55, "jsd": 0.1}}}}), encoding="utf-8")
    (d / "telemetry.json").write_text(json.dumps({"ts": "t", "jsd_mean": 0.1, "rmt": {"absorption_ratio": 0.4},
        "llm_usage": {"claude": {"calls": 1, "auth_token": "zzz"}}}), encoding="utf-8")
    (d / "research").mkdir()
    (d / "research" / "hypotheses.json").write_text(json.dumps([
        {"id": "h1", "statement": "s", "status": "rejected", "reason": "lookahead"}, {"id": "h2", "statement": "t", "status": "passed"}]), encoding="utf-8")
    (d / "reports").mkdir()
    (d / "reports" / "2026-12-01_daily.md").write_text("# 일일", encoding="utf-8")
    (d / "reports" / "2026-12-01_daily.html").write_text("<script>alert(1)</script>", encoding="utf-8")
    (d / "reports" / "2026-12-01_daily.xlsx").write_bytes(b"PK\x03\x04")
    (d / "reports" / "notes.txt").write_text("x", encoding="utf-8")
    (d / "secret.md").write_text("top", encoding="utf-8")


def test_requires_login(locked):
    for p in ("/api/telemetry", "/api/reports", "/api/report?name=2026-12-01_daily.md"):
        assert get(locked, p)[0] == 401


def test_empty_data_ok(authed):
    port, _ = authed
    st, _, raw = get(port, "/api/telemetry")
    assert st == 200 and json.loads(raw)["anip"]["symbols"] == {}
    st, _, raw = get(port, "/api/reports")
    assert st == 200 and json.loads(raw)["reports"] == []


def test_sample_structure_and_no_secrets(authed):
    port, d = authed
    seed(d)
    raw = get(port, "/api/telemetry")[2].decode()
    js = json.loads(raw)
    assert js["anip"]["symbols"]["AAPL"]["fused"]["p_up"] == 0.55
    assert js["hypotheses"]["by_status"] == {"rejected": 1, "passed": 1}
    assert js["hypotheses"]["rejected"][0]["reason"] == "lookahead"
    assert "api_key" not in raw and "auth_token" not in raw and "zzz" not in raw
    names = {r["name"] for r in json.loads(get(port, "/api/reports")[2])["reports"]}
    assert names == {"2026-12-01_daily.md", "2026-12-01_daily.html", "2026-12-01_daily.xlsx"}


def test_report_serving(authed):
    port, d = authed
    seed(d)
    st, h, raw = get(port, "/api/report?name=2026-12-01_daily.md")
    assert st == 200 and "# 일일".encode() in raw
    st, h, _ = get(port, "/api/report?name=2026-12-01_daily.html")
    assert st == 200 and h["Content-Type"].startswith("text/plain") and "sandbox" in h["Content-Security-Policy"]
    st, h, _ = get(port, "/api/report?name=2026-12-01_daily.xlsx")
    assert st == 200 and "attachment" in h["Content-Disposition"]


@pytest.mark.parametrize("name", ["../secret.md", "..%2Fsecret.md", "%2Fetc%2Fpasswd", "/etc/passwd", "notes.txt",
                                  "reports/2026-12-01_daily.md", "nonexistent.md", "", "..%5Csecret.md", "2026-12-01_daily.md%00.txt"])
def test_report_rejects_traversal(authed, name):
    port, d = authed
    seed(d)
    assert get(port, "/api/report?name=" + name)[0] == 404


def test_scrub_secrets():
    out = dashboard.scrub_secrets({"a": 1, "API_KEY": 2, "n": [{"Password": 1, "ok": 2}], "x": {"my_token": 1}})
    assert out == {"a": 1, "n": [{"ok": 2}], "x": {}}


def test_no_innerhtml_in_frontend():
    for f in ("index.html", "app.js", "trading.js"):
        src = (WEB / f).read_text(encoding="utf-8")
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", src), f
        assert "onclick=" not in src


def test_host_check_kept():
    src = Path(dashboard.__file__).read_text(encoding="utf-8")
    assert "_proxied()" in src and '("127.0.0.1", "localhost", "[::1]")' in src


def test_anip_belief_fills_empty_legacy_fields():
    belief = {"symbol": "AAPL", "p_up": 0.62, "expected_return_bps": 14, "jsd": 0.08, "model_family": "claude",
              "falsification_trigger": "종가 < 180"}
    for step in ("05", "06", "07", "08", "09", "10"):
        m = dashboard._trade_message(step, dict(belief))
        assert m and "AAPL" in m["text"] and "0.62" in m["text"] and "종가 < 180" in m["text"], step
        assert m["chips"] and m["chips"][0]["t"] == "AAPL"
    legacy = dashboard._trade_message("05", {"top_picks": ["MSFT"], "bull_case": "강하다"})
    assert "강하다" in legacy["text"]
    assert dashboard._trade_message("07", {"votes": {"AAPL": "BUY"}})["chips"][0]["v"]


def test_telemetry_includes_usage_board_scrubbed(authed):
    port, d = authed
    (d / "usage_board.json").write_text(json.dumps({"ts": 1, "llm_families": {"claude": {"calls": 3, "api_key": "k9"}},
                                                    "tools": [{"key": "claude", "name": "Claude", "ok": True, "windows": []}]}), encoding="utf-8")
    raw = get(port, "/api/telemetry")[2].decode()
    ub = json.loads(raw)["usage_board"]
    assert ub["llm_families"]["claude"]["calls"] == 3 and "k9" not in raw


def test_telemetry_missing_usage_board_ok(authed):
    port, _ = authed
    assert json.loads(get(port, "/api/telemetry")[2])["usage_board"]["llm_families"] == {}
