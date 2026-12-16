import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import domain_setup as ds  # noqa: E402
import insights  # noqa: E402
import scheduler as sch  # noqa: E402
import web_control as wc  # noqa: E402
from safety import NY  # noqa: E402
from test_dashboard_v2 import call, data_dir, login, srv  # noqa: E402,F401

OPEN = datetime(2026, 11, 25, 9, 31, tzinfo=NY)


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(sch, "CONFIG", tmp_path / "auto.json")
    monkeypatch.setattr(sch, "DATA", tmp_path)


def test_auto_start_off_by_default_and_runs_once(monkeypatch):
    started = []
    monkeypatch.setattr(wc, "start_cycle", lambda m: started.append(m) or "시작")
    assert sch.tick(OPEN) is None and not started
    sch.set_enabled(True)
    assert sch.tick(datetime(2026, 11, 25, 9, 29, tzinfo=NY)) is None
    assert sch.tick(datetime(2026, 11, 25, 12, 0, tzinfo=NY)) is None           # 늦게 깨어나면 시작하지 않는다
    assert sch.tick(datetime(2026, 11, 26, 9, 31, tzinfo=NY)) is None           # 추수감사절
    assert sch.tick(OPEN) == "시작" and sch.tick(OPEN) is None and len(started) == 1
    assert sch.next_run(OPEN) == "11-27 23:30"


def test_performance_stats():
    state = {"cash_usd": 1100, "initial_capital": 1000, "positions": {}, "history": [{"date": "2026-11-24", "equity": 1200}, {"date": "2026-11-25", "equity": 900}]}
    rows = [{"side": "BUY", "status": "체결"}, {"side": "SELL", "status": "체결", "realized_pnl": 30},
            {"side": "SELL", "status": "체결", "realized_pnl": -10}, {"side": "BUY", "status": "VETO"}]
    p = insights.performance(state, rows)
    assert p["win_rate"] == 0.5 and p["realized"] == 20 and p["profit_factor"] == 3 and p["rejected"] == 1
    assert round(p["mdd"], 3) == 0.25 and len(p["curve"]) == 2


def test_system_hides_user_ids(tmp_path):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "web_actions.log").write_text(json.dumps({"ts": "t", "user": "secretid", "action": "pause", "result": "완료"}) + "\n")
    out = insights.system(tmp_path, status=lambda k: None)
    assert out["actions"][0]["action"] == "pause" and "secretid" not in json.dumps(out)


def test_domain_connect_uses_private_serve_only(tmp_path):
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd[1:])
        body = json.dumps({"BackendState": "Running", "Self": {"DNSName": "quant-trade-agent.tail1.ts.net."}})
        return type("R", (), {"returncode": 0, "stdout": body, "stderr": ""})()
    assert ds.connect("ts", runner=runner, hosts=tmp_path / "h.txt") == "https://quant-trade-agent.tail1.ts.net"
    assert (tmp_path / "h.txt").read_text().strip() == "quant-trade-agent.tail1.ts.net"
    assert ["serve", "--bg", "8501"] in calls and not any("funnel" in c for c in calls)
    assert ds.dns_name({"Self": {"DNSName": "evil.example.com."}}) is None


def test_new_endpoints_need_login_and_hsts(srv):  # noqa: F811
    port, *_ = srv
    for p in ("/api/performance", "/api/system"):
        assert call(port, "GET", p)[0] == 401
    _, ck, _ = login(port)
    assert call(port, "GET", "/api/performance", cookie=ck)[0] == 200 and "auto" in call(port, "GET", "/api/system", cookie=ck)[2]
    assert "Strict-Transport-Security" in call(port, "GET", "/api/me", headers={"X-Forwarded-Proto": "https"})[1]
    assert "Strict-Transport-Security" not in call(port, "GET", "/api/me")[1]
