import http.client
import json
import sys
import threading
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import dashboard  # noqa: E402

TRADE_STEPS = {
    "01": {"scores": {"AAPL": 6, "NVDA": 5, "META": 5, "TSLA": 3}, "reason": "실적 양호"},
    "03": {"regime": "BEAR_CRASH", "risk_appetite": 2, "reason": "VIX 28"},
    "05": {"top_picks": ["AAPL"], "bull_case": "상대강도", "key_risk_acknowledged": "약세장"},
    "06": {"avoid": ["NVDA"], "bear_case": "후행 급락", "worst_case_loss_pct": -18},
    "07": {"votes": {"AAPL": "BUY", "NVDA": "HOLD", "TSLA": "SELL"}, "score": 3},
    "11": {"agent": "11", "target_weights": {"AAPL": 0.07, "CASH": 0.9},
           "orders": [{"ticker": "AAPL", "side": "BUY", "qty": 2, "limit_price": 355.58, "stop_loss": 334.25, "reason": "추천"}],
           "rationale": {"AAPL": {"analyst": "6/10", "debate": "05 추천"}}},
    "18": {"verdict": "VETO", "violations": ["AAPL 21% > 20%"], "mdd": 0.0, "attempt": 2, "reason": "한도 초과"},
}


def sample_debate(extra_steps=None, day=None):
    date_ = day or date.today().isoformat()
    steps = dict(TRADE_STEPS)
    steps.update(extra_steps or {})
    return {
        "dev_mode": {"date": date_, "steps": {
            "13_backtest_engineer": {"agent": "13", "metrics": {"cagr": 0.0, "mdd": 0.0, "sharpe": 0.0}, "reason": "데이터 없음"},
            "14_overfitting_critic": {"agent": "14", "overfit_risk": "HIGH", "issues": ["표본 부족"], "reason": "검증 공백"},
            "17_harness_optimizer": {"agent": "17", "suggestions": ["중복 제거"], "est_token_saving_pct": 18},
        }},
        "trade_mode": {"date": date_, "data_source": "YFINANCE", "steps": steps},
    }


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "DATA", tmp_path)
    (tmp_path / "debate_log.json").write_text(json.dumps(sample_debate()), encoding="utf-8")
    (tmp_path / "market_meta.json").write_text(json.dumps({
        "date": "2026-11-26", "regime": "BEAR_CRASH", "regime_cap": 0.2, "vix": 28.3,
        "qqq": {"close": 633.9, "sma20": 666.7, "sma200": 682.5, "rsi": 38.6}, "earnings": {}, "data_source": "YFINANCE"}), encoding="utf-8")
    (tmp_path / "portfolio_state.json").write_text(json.dumps({
        "cash_usd": 8000.0, "initial_capital": 10000.0, "peak_equity": 10000.0, "prev_equity": 10000.0,
        "positions": {"AAPL": {"qty": 5, "avg_price": 300.0, "stop_loss": 280.0}, "SGOV": {"qty": 10, "avg_price": 100.0, "stop_loss": None}},
        "last_prices": {"AAPL": 400.0, "SGOV": 100.0}, "emergency_halt": False, "history": [{"date": "2026-11-26", "equity": 11000.0}]}), encoding="utf-8")
    return tmp_path


# ---------------- 대화 생성 ----------------
def test_chat_follows_pipeline_order_and_marks_veto(data_dir):
    snap = dashboard.build_snapshot()
    trade = [m for m in snap["messages"] if m["channel"] == "trade"]
    assert [m["agent"] for m in trade] == ["SYSTEM", "01", "03", "05", "06", "07", "11", "18"]
    veto = trade[-1]
    assert veto["kind"] == "veto" and veto["reply_to"] == "11" and veto["items"] == ["AAPL 21% > 20%"]
    assert "2번째 심사" in veto["text"]


def test_debate_replies_and_vote_chips(data_dir):
    msgs = {m["agent"]: m for m in dashboard.build_snapshot()["messages"] if m["channel"] == "trade"}
    assert msgs["06"]["reply_to"] == "05"
    assert [c["t"] for c in msgs["06"]["chips"]] == ["NVDA"]
    tones = {c["t"]: c["tone"] for c in msgs["07"]["chips"]}
    assert tones == {"AAPL": "up", "TSLA": "down"}  # HOLD 는 칩으로 나오지 않는다
    assert msgs["11"]["orders"][0]["ticker"] == "AAPL"
    assert msgs["11"]["items"] and "AAPL" in msgs["11"]["items"][0]


def test_dev_channel_order_and_generic_agent(data_dir):
    dev = [m for m in dashboard.build_snapshot()["messages"] if m["channel"] == "dev"]
    assert [m["agent"] for m in dev] == ["13", "14", "17"]
    assert dev[1]["reply_to"] == "13" and "HIGH" in dev[1]["text"]
    assert "18%" in dev[2]["text"] and dev[2]["items"] == ["중복 제거"]


def test_cycle_running_picks_next_agent(data_dir):
    snap = dashboard.build_snapshot()
    cyc = snap["cycle"]
    assert cyc["running"] is True and cyc["complete"] is False
    assert cyc["next_agent"] == "02"  # 01 다음, 아직 없는 02


def test_cycle_complete_and_stale(data_dir):
    done = sample_debate({"20": {"sent": True, "outcome": "SUCCESS", "lesson": "교훈"}})
    (data_dir / "debate_log.json").write_text(json.dumps(done), encoding="utf-8")
    cyc = dashboard.build_snapshot()["cycle"]
    assert cyc["complete"] and cyc["running"] is False and cyc["next_agent"] is None
    old = sample_debate(day="2020-01-01")
    (data_dir / "debate_log.json").write_text(json.dumps(old), encoding="utf-8")
    cyc = dashboard.build_snapshot()["cycle"]
    assert cyc["is_today"] is False and cyc["running"] is False and cyc["next_agent"] is None


def test_missing_and_broken_files_do_not_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "DATA", tmp_path)
    (tmp_path / "debate_log.json").write_text("{깨진 json", encoding="utf-8")
    snap = dashboard.build_snapshot()
    assert snap["messages"] == [] and snap["portfolio"] is None
    assert snap["cycle"]["running"] is False
    assert len(snap["agents"]) == 32
    assert snap["deployment"]["total_roster"] == 32 and snap["agents"][20]["id"] == "20" and snap["agents"][-1]["node"] and snap["agents"][25]["id"] == "25"


def test_agents_table_is_complete():
    ids = [a["id"] for a in dashboard.AGENTS]
    assert sorted(ids) == [f"{i:02d}" for i in range(0, 21)]
    assert set(dashboard.PIPELINE) | set(dashboard.DEV_ORDER) | {"00"} == set(ids)
    assert {a["model"] for a in dashboard.AGENTS} == {"haiku", "sonnet", "opus"}
    assert sum(a["model"] == "opus" for a in dashboard.AGENTS) == 3
    assert sum(a["model"] == "sonnet" for a in dashboard.AGENTS) == 6


# ---------------- 포트폴리오 ----------------
def test_portfolio_summary_numbers(data_dir):
    p = dashboard.build_snapshot()["portfolio"]
    assert p["equity"] == pytest.approx(8000 + 5 * 400 + 10 * 100)
    assert p["day_pnl"] == pytest.approx(p["equity"] - 10000)
    top = p["holdings"][0]
    assert top["ticker"] == "AAPL" and top["pnl_pct"] == pytest.approx(400 / 300 - 1)
    assert top["stop_gap"] == pytest.approx(400 / 280 - 1)
    assert p["equity_weight"] == pytest.approx(2000 / 11000)  # SGOV 는 주식 비중에 포함되지 않는다
    assert p["regime_cap"] == 0.2
    sgov = next(h for h in p["holdings"] if h["ticker"] == "SGOV")
    assert sgov["stop"] is None and sgov["stop_gap"] is None


def test_live_view_reads_live_ledger_only(data_dir):
    assert dashboard.build_snapshot("live")["portfolio"] is None  # 모의 장부가 실전으로 새지 않는다
    (data_dir / "portfolio_state_live.json").write_text(json.dumps({"cash_usd": 123.0, "initial_capital": 123.0}), encoding="utf-8")
    assert dashboard.build_snapshot("live")["portfolio"]["equity"] == pytest.approx(123.0)


# ---------------- HTTP 서버 ----------------
@pytest.fixture
def server(data_dir):
    srv = dashboard.make_server(0, auth_required=False)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def req(port, method, path, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request(method, path, headers=headers or {})
    r = c.getresponse()
    body = r.read()
    out = (r.status, dict(r.getheaders()), body)
    c.close()
    return out


def test_server_serves_page_and_api_with_security_headers(server):
    st, hd, body = req(server, "GET", "/")
    assert st == 200 and b"<title>" in body
    csp = hd["Content-Security-Policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp.split("script-src")[1].split(";")[0]
    assert hd["X-Frame-Options"] == "DENY" and hd["X-Content-Type-Options"] == "nosniff"
    st, hd, body = req(server, "GET", "/api/snapshot")
    snap = json.loads(body)
    assert st == 200 and snap["view"] == "paper" and len(snap["agents"]) == 32
    assert req(server, "GET", "/app.js")[0] == 200 and req(server, "GET", "/style.css")[0] == 200


def test_server_etag_returns_304_until_data_changes(server, data_dir):
    _, hd, _ = req(server, "GET", "/api/snapshot")
    etag = hd["ETag"]
    assert req(server, "GET", "/api/snapshot", {"If-None-Match": etag})[0] == 304
    (data_dir / "proposal.json").write_text(json.dumps({"orders": []}), encoding="utf-8")
    st, hd2, _ = req(server, "GET", "/api/snapshot", {"If-None-Match": etag})
    assert st == 200 and hd2["ETag"] != etag


@pytest.mark.parametrize("path", [
    "/.env", "/data/portfolio_state.json", "/../.env", "/%2e%2e/.env", "/..%2f.env",
    "/scripts/common.py", "/data/.token_cache.json", "/static/../.env", "//etc/passwd",
])
def test_server_never_exposes_files_outside_whitelist(server, path):
    st, _, body = req(server, "GET", path)
    assert st == 404 and b"TOSS" not in body and b"TOKEN" not in body


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
def test_server_has_no_write_api_except_whitelisted(server, method):
    st, hd, _ = req(server, method, "/api/snapshot")
    assert st == 405 and "GET" in hd["Allow"]


def test_server_rejects_foreign_host_header(server):
    assert req(server, "GET", "/api/snapshot", {"Host": "evil.example.com"})[0] == 403
    assert req(server, "GET", "/api/snapshot", {"Host": f"attacker.com:{server}"})[0] == 403


def test_server_binds_loopback_only(server):
    srv = dashboard.make_server(0)
    try:
        assert srv.server_address[0] == "127.0.0.1"
    finally:
        srv.server_close()


def test_data_whitelist_has_no_secret_files():
    names = set(dashboard.DATA_FILES.values())
    assert names == {"portfolio_state.json", "portfolio_state_live.json", "market_meta.json", "proposal.json",
                     "executions.json", "lessons_learned.json", "debate_log.json"}
    src = Path(dashboard.__file__).read_text(encoding="utf-8")
    assert "token_cache" not in src.replace("토큰 캐시", "") and "load_env" not in src and "open(ROOT" not in src and "ROOT / \".env\"" not in src


def test_frontend_never_uses_innerhtml_or_eval():
    for name in ("app.js", "trading.js", "avatars.js"):
        js = (dashboard.WEB / name).read_text(encoding="utf-8")
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "cssText", "setAttribute(\"style\""):
            assert banned not in js, (name, banned)
    html = (dashboard.WEB / "index.html").read_text(encoding="utf-8")
    assert "<script>" not in html and "onclick" not in html and "style=" not in html
    assert "http://" not in html.replace("http://www.w3.org", "")
    assert html.count("https://") == 1 and "https://www.tradingview.com/" in html      # 차트 라이브러리 출처 표기(라이선스)
    assert "attributionLogo: false" in (dashboard.WEB / "trading.js").read_text(encoding="utf-8")


def test_frontend_has_no_trading_controls():
    html = (dashboard.WEB / "index.html").read_text(encoding="utf-8")
    js = "".join((dashboard.WEB / n).read_text(encoding="utf-8") for n in ("app.js", "trading.js"))
    for word in ("주문하기", "매수하기", "매도하기", "/api/order", "execute_order"):
        assert word not in html and word not in js


def test_all_20_avatars_defined():
    js = (dashboard.WEB / "avatars.js").read_text(encoding="utf-8")
    for a in dashboard.AGENTS:
        assert f'"{a["id"]}": [' in js, a["id"]


def test_external_state_claims_no_completion_without_success_record():
    """호출·시도 시각만 있는 것은 완료로 보이지 않는다."""
    health = {"now": 1_800_000_000.0, "gemini_key": True, "gemini_cool": False, "ag_resting": False, "codex_blocked": False,
              "gemini_ts": 1_799_999_000.0, "codex_ts": 1_799_999_000.0, "digest_ts": None, "news_ko_ts": 1_799_999_000.0}
    for agent in ("GM-P", "GM-F", "CX-1", "CX-2", "AG-T"):
        state, text = dashboard.external_state(agent, health, False)
        assert state == "idle" and "✓" not in text, agent
