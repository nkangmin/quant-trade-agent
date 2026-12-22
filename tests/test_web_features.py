import io
import json
import sys
import threading
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import dashboard  # noqa: E402
import execute_order  # noqa: E402
import mode_playbook  # noqa: E402
import modes  # noqa: E402
import news_feed as nf  # noqa: E402
import screener  # noqa: E402
import send_telegram as st  # noqa: E402
import trade_journal as tj  # noqa: E402
import web_control as wc  # noqa: E402
from test_dashboard_v2 import call, data_dir, login, srv  # noqa: E402,F401


@pytest.fixture(autouse=True)
def isolate_control(tmp_path, monkeypatch):
    for name, f in (("DATA", ""), ("ROLES_FILE", "roles.json"), ("JOB_FILE", "job.json"), ("JOB_LOG", "job.log"),
                    ("ACTION_LOG", "actions.log")):
        monkeypatch.setattr(wc, name, tmp_path / f if f else tmp_path)
    monkeypatch.setattr(wc, "_proc", None)


def test_role_label_hides_id(tmp_path):
    (tmp_path / "roles.json").write_text(json.dumps({"boss": "(정)관리자"}))
    assert wc.role_label("Boss") == "(정)관리자" and wc.role_label("other") == "관리자"


def test_start_without_mode_uses_the_single_rule(monkeypatch):
    import session
    launched = []
    monkeypatch.setattr(session, "launch", lambda m: launched.append(m) or "시작")
    monkeypatch.setattr(wc, "is_paper", lambda: True)
    assert wc.start_cycle() == "시작" and wc.start_cycle("") == "시작"
    assert launched == [wc.modes.MODE, wc.modes.MODE]


def test_start_refused_when_live_and_never_bypasses_permissions(monkeypatch):
    import session
    launched = []
    monkeypatch.setattr(session, "launch", lambda m: launched.append(m) or "시작")
    monkeypatch.setattr(wc, "is_paper", lambda: False)
    with pytest.raises(wc.Refused):
        wc.start_cycle("scalp")
    with pytest.raises(wc.Refused):
        wc.panic_sell(wc.PANIC_PHRASE)
    monkeypatch.setattr(wc, "is_paper", lambda: True)
    with pytest.raises(wc.Refused):
        wc.panic_sell("아니오")
    with pytest.raises(wc.Refused):
        wc.start_cycle("; rm")
    assert wc.start_cycle("2") == "시작" and launched == ["2"]
    cmd = wc.claude_command("/x/claude", "/round 1")
    assert cmd[:3] == ["/x/claude", "-p", "/round 1"] and not any("dangerously" in c or "bypass" in c for c in cmd)
    assert cmd[cmd.index("--allowedTools") + 1] == "Edit(data/proposal.json)" and "Edit(data/live_armed.json)" in cmd
    env = wc.claude_env()
    assert env["PATH"].split(":")[0].endswith(".venv/bin") and not any(k.startswith("CLAUDE") for k in env)


def test_halt_and_resume(tmp_path, monkeypatch):
    for n in wc.STATE_FILES:
        (tmp_path / n).write_text(json.dumps({"emergency_halt": False}))
    monkeypatch.setattr(wc, "is_paper", lambda: True)
    wc.set_halt(True)
    assert all(json.loads((tmp_path / n).read_text())["emergency_halt"] for n in wc.STATE_FILES)
    wc.set_halt(False)
    assert json.loads((tmp_path / wc.STATE_FILES[0]).read_text())["emergency_halt"] is False
    assert json.loads((tmp_path / wc.STATE_FILES[1]).read_text())["emergency_halt"] is True


def test_command_api_requires_login_and_csrf(srv, monkeypatch):  # noqa: F811
    port, *_ = srv
    seen = []
    monkeypatch.setattr(wc, "run", lambda a, body, user: seen.append((a, user)) or "ok")
    assert call(port, "POST", "/api/command", {"action": "pause"})[0] == 401
    _, ck, _ = login(port)
    assert call(port, "POST", "/api/command", {"action": "pause"}, cookie=ck, headers={"Origin": "http://evil.example"})[0] == 403
    assert not seen
    code, _, js = call(port, "POST", "/api/command", {"action": "pause"}, cookie=ck)
    assert code == 200 and js["ok"] and seen[0][0] == "pause"


def test_journal_records_seconds_and_builds_xlsx(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setenv("PAPER_TRADING", "True")
    state = common.default_state()
    buy = {"ticker": "AAPL", "side": "BUY", "qty": 2, "limit_price": 100.0, "stop_loss": 95.0, "reason": "=cmd()"}
    execute_order.record_trade(state, buy, execute_order.paper_fill(state, buy, "scalp"), "scalp")
    sell = {"ticker": "AAPL", "side": "SELL", "qty": 2, "limit_price": 110.0}
    execute_order.record_trade(state, sell, execute_order.paper_fill(state, sell, "scalp"), "scalp")
    date = tj.trade_date()
    rows = tj.load(date)
    assert [r["side"] for r in rows] == ["BUY", "SELL"] and rows[1]["realized_pnl"] == 20.0
    datetime.strptime(rows[0]["time_kst"], "%Y-%m-%d %H:%M:%S")
    z = zipfile.ZipFile(io.BytesIO(tj.build_xlsx(date, state)))
    for n in z.namelist():
        ElementTree.fromstring(z.read(n))                      # 모든 XML 이 문법에 맞는다
    sheet = z.read("xl/worksheets/sheet1.xml").decode()
    assert "AAPL" in sheet and "=cmd()" in sheet and "<f>" not in sheet


def test_trade_date_is_new_york():
    assert tj.trade_date(datetime(2026, 11, 27, 2, 0, tzinfo=timezone.utc)) == "2026-11-26"


def test_send_journal_document(tmp_path):
    f = tmp_path / "a.xlsx"
    f.write_bytes(b"x")
    sent = []

    class S:
        def post(self, url, data=None, files=None, timeout=None):
            sent.append((url, data, files["document"][0]))
            return type("R", (), {"status_code": 200})()
    st.send_document(f, "cap", token="T", chat_id="1", session=S())
    assert sent[0][0].endswith("/sendDocument") and sent[0][2] == "a.xlsx"


def test_trends_and_candidates(tmp_path):
    def fetch(url, timeout=8):
        if "apewisdom" in url:
            return json.dumps({"results": [{"ticker": "ABCD", "mentions": 50, "mentions_24h_ago": 5}, {"ticker": "bad ticker"}]}).encode()
        return json.dumps({"symbols": [{"symbol": "COIN1.X", "instrument_class": "CRYPTO"}, {"symbol": "ABCD", "instrument_class": "STOCK"},
                                       {"symbol": "PENY", "instrument_class": "STOCK"}]}).encode()
    t = nf.collect_trends(fetch)
    assert [r["symbol"] for r in t["trending"]] == ["ABCD", "PENY"] and "ABCD(50건)" in nf.trends_line(t)
    table = {"ABCD": {"price": 50, "dollar_vol": 1e9}, "PENY": {"price": 0.5, "dollar_vol": 1e9}}
    assert screener.pick_trending("scalp", ["ABCD", "PENY"], table, []) == ["ABCD"]
    dyn = {"symbols": {}, "trending": {"scalp": ["ABCD"], "long": ["ABCD"]}}
    assert "ABCD" in modes.universe_for(dynamic=dyn)


def test_journal_endpoints(srv):  # noqa: F811
    port, *_ = srv
    assert call(port, "GET", "/api/journal")[0] == 401 and call(port, "GET", "/api/journal.xlsx")[0] == 401
    _, ck, _ = login(port)
    assert call(port, "GET", "/api/journal", cookie=ck)[2]["rows"] == []


def test_legacy_mode_change_keeps_single_playbook(monkeypatch):
    spawned = []
    monkeypatch.setattr(wc, "_spawn", lambda kind, *a, **k: spawned.append(kind))
    texts = set()
    for m in ("beast", "scalp", "long"):
        wc.change_mode(m)
        assert modes.get_mode() == modes.MODE
        text = modes.PLAYBOOK_FILE.read_text(encoding="utf-8")
        texts.add(text)
        assert all(f"- {i}: " in text for i in mode_playbook.AGENT_IDS)
        assert len(dashboard.build_status()["stances"]) == 20
    assert len(texts) == 1 and spawned == ["refresh"] * 3


def test_every_agent_reads_mode_playbook():
    root = Path(__file__).resolve().parent.parent
    for base in (".claude/agents", "setup/claude/agents"):
        files = list((root / base).glob("*.md"))
        assert len(files) == 26 and all("data/mode_playbook.md" in f.read_text(encoding="utf-8") for f in files if f.name[:2] < "21")
