import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import common  # noqa: E402
import letter  # noqa: E402
import mode_playbook  # noqa: E402
import modes  # noqa: E402
import positions_review  # noqa: E402
import risk_calculator as rc  # noqa: E402
import risk_policy as rp  # noqa: E402
import session  # noqa: E402
from safety import NY  # noqa: E402

MARKET = {"regime": "BULL_TREND", "prices": {"AAPL": 100.0, "MSFT": 100.0}, "earnings": {}}


def state(**kw):
    return {**common.default_state(10_000), **kw}


def buy(t, qty, stop=95.0, target=110.0):
    return {"ticker": t, "side": "BUY", "qty": qty, "limit_price": 100.0, "stop_loss": stop, "target": target}


def test_numbers_match_the_goal():
    assert rp.DAILY_LOSS_LIMIT == 0.03 and rp.DAILY_TARGET == 0.05
    assert rp.CIRCUIT_BREAKER < rp.DAILY_LOSS_LIMIT and rp.RISK_BUDGET < rp.DAILY_LOSS_LIMIT
    for m in modes.MODES.values():
        assert m["daily_loss_pct"] <= 3.0 and m["min_rr"] >= 5 / 3


def test_buy_rejected_when_all_stops_would_exceed_budget():
    ok = rc.validate_orders({"orders": [buy("AAPL", 14, stop=96)]}, state(), MARKET, mode="long")
    assert ok["verdict"] == "APPROVED", ok["violations"]
    # 이미 오늘 2.5% 를 잃었으면 작은 매수도 거부
    lost = state(cash_usd=9750, prev_equity=10_000)
    bad = rc.validate_orders({"orders": [buy("AAPL", 10)]}, lost, MARKET, mode="long")
    assert bad["verdict"] == "VETO" and any("손실 예산" in v for v in bad["violations"])
    # 이미 보유한 종목의 위험도 더한다
    held = state(cash_usd=5000, positions={"MSFT": {"qty": 50, "avg_price": 100, "stop_loss": 95, "mode": "long"}})
    bad = rc.validate_orders({"orders": [buy("AAPL", 8)]}, held, MARKET, mode="long")
    assert any("손실 예산" in v for v in bad["violations"])
    # 매도는 막지 않는다
    sell = {"orders": [{"ticker": "MSFT", "side": "SELL", "qty": 50, "limit_price": 100}]}
    assert rc.validate_orders(sell, held, MARKET, mode="long")["verdict"] == "APPROVED"


def test_budget_numbers_and_agent_hint():
    b = rp.budget(state())
    assert b["left"] == pytest.approx(280) and b["day_return"] == 0
    line = positions_review.budget_line(state(), {})
    assert "목표 +5%" in line and "손실 한도 -3%" in line and "$280.00" in line


def test_circuit_breaker_and_profit_floor(tmp_path, monkeypatch):
    pos = {"mode": "scalp"}
    assert rp.CIRCUIT_BREAKER == 0.025
    assert session.portfolio_exit(pos, -0.026, False).startswith("손실 차단기")
    assert session.portfolio_exit(pos, -0.01, False) is None
    assert session.portfolio_exit({"mode": "beast"}, 0.035, True) == "목표 수익 보전"
    assert session.portfolio_exit(pos, 0.035, True) is None and session.portfolio_exit(pos, None, True) is None

    box = {"cash_usd": 0, "positions": {"A": {"qty": 10, "avg_price": 100, "stop_loss": 80, "mode": "scalp"}}, "last_prices": {}, "trades_today": []}
    monkeypatch.setenv("PAPER_TRADING", "True")
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(common, "load_state", lambda path=None: box)
    monkeypatch.setattr(common, "save_state", lambda s, path=None: None)
    session.write(active=True, mode="scalp", start_equity=1000)
    out = session.run_exits({"A": 97.0}, {}, datetime(2026, 11, 25, 11, 0, tzinfo=NY), protect_only=True)
    assert out[0]["why"].startswith("손실 차단기") and session.read()["breaker"]
    assert "차단기" in session.guard([buy("AAPL", 1)], box)[0]


def test_playbook_states_the_goal_first():
    for m in modes.MODES:
        text = mode_playbook.render(m, modes.MODES[m]["ko"], "")
        assert "손실 3% 미만" in text and "이익 5%" in text and text.index("지향점") < text.index("## 공통")


def test_report_addresses_master_and_checks_goal():
    text = letter.build(state(), {}, {"mode": "scalp", "start_equity": 10_000}, [], "")
    assert "주인님" in text and "고객" not in text and "보고드립니다" in text and "손실 한도 -3%      준수" in text
    lost = letter.build(state(cash_usd=9600), {}, {"mode": "scalp", "start_equity": 10_000}, [], "")
    assert "초과" in lost


def test_log_step_accepts_argument(tmp_path, monkeypatch):
    import log_step
    assert log_step.main(["step", "--agent", "03", "--text", '{"agent":"03","reason":"x"}']) == 0
    assert json.loads(log_step.DEBATE.read_text())["trade_mode"]["steps"]["03"]["reason"] == "x"


# ── CLI VETO 감사 기록 → telemetry._vetoes_today ──────────────────────────────
def _veto_run(tmp_path, monkeypatch, argv_extra=()):
    import json as _j
    import risk_calculator as rc
    import telemetry
    prop = tmp_path / "p.json"
    prop.write_text(_j.dumps({"orders": [{"symbol": "ZZZ", "side": "BUY", "qty": 1, "price": 10.0}]}))
    monkeypatch.setattr(rc, "validate_orders", lambda *a, **k: {"verdict": "VETO", "violations": ["손절 없음"]})
    monkeypatch.setattr(rc, "load_state", lambda: {"cash_usd": 1000.0, "positions": {}, "peak_equity": 1000.0, "last_prices": {}})
    monkeypatch.setattr(rc, "load_market_meta", lambda: {})
    import loss_guard
    import engine
    monkeypatch.setattr(loss_guard, "violations", lambda *a, **k: [])
    monkeypatch.setattr(loss_guard, "day_trade_violations", lambda *a, **k: [])
    monkeypatch.setattr(engine, "violations", lambda *a, **k: [])
    code = rc.main(["validate", str(prop), "--mode", "long", *argv_extra])
    import trade_journal
    return code, telemetry._vetoes_today(trade_journal.trade_date())


def test_cli_veto_is_journaled_and_counted_by_telemetry(tmp_path, monkeypatch):
    code, vetoes = _veto_run(tmp_path, monkeypatch)
    assert code == 3 and any("손절 없음" in v for v in vetoes)


def test_cli_veto_no_log_skips_journal(tmp_path, monkeypatch):
    code, vetoes = _veto_run(tmp_path, monkeypatch, ("--no-log",))
    assert code == 3 and not any("손절 없음" in v for v in vetoes)
