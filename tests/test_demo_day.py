"""시연 재현: 수량·한도·시간 배분."""
import common
import demo_day as dd


def test_pacing_stays_inside_trade_window():
    times = [dd.bar_at(i, 78) for i in range(3, 78)]
    assert times == sorted(times) and times[0] > 120 and times[-1] == 720


def test_buy_is_sized_with_stop_and_weight_cap():
    state = common.default_state(1000.0)
    order, why = dd.plan_buy(state, "AAPL", 200.0, 198.0, "BULL_TREND", "2026-12-18")
    assert why == "APPROVED", why
    assert order["qty"] * order["limit_price"] <= 1000 * 0.15 + 0.01
    assert order["stop_loss"] < order["limit_price"] < order["target"]
    assert order["qty"] * (order["limit_price"] - order["stop_loss"]) <= 5.01


def test_buy_rejected_below_stop_or_over_regime_cap():
    state = common.default_state(1000.0)
    assert dd.plan_buy(state, "AAPL", 100.0, 101.0, "BULL_TREND", "2026-12-18")[0] is None
    state["cash_usd"] = 800.0
    state["positions"] = {"MSFT": {"qty": 2.0, "avg_price": 100.0}}
    state["last_prices"] = {"MSFT": 100.0}
    assert dd.plan_buy(state, "AAPL", 200.0, 198.0, "BEAR_CRASH", "2026-12-18")[0] is None


def test_bear_regime_shrinks_position_so_five_fit():
    state = common.default_state(1000.0)
    order, why = dd.plan_buy(state, "KO", 93.31, 92.9, "BEAR_CRASH", "2026-12-18")
    assert why == "APPROVED", why
    assert order["qty"] * order["limit_price"] <= 1000 * 0.20 * 0.95 / 5 + 0.01


def test_telegram_text_says_demo():
    s = {"day": "2026-12-18", "line": "x", "note": ""}
    assert dd.telegram_text(s).startswith("[시연 재현 — 실제 투자 아님]")


def test_external_agents_are_labelled_and_only_in_demo(tmp_path):
    import log_step
    import pytest
    p = tmp_path / "chat.json"
    assert log_step.say("GM-P", "x", max_id=25, path=p)["agent"] == "GM-P"
    with pytest.raises(ValueError):
        log_step.say("GM-P", "x", path=p)
    assert len(dd.ALL_IDS) == 32

    d = dd.Demo.__new__(dd.Demo)
    d.rehearse, d.queue = False, []
    ok, bad = dd.Job(lambda o: o.update(r={"comment": "c", "_by": "Codex 실패 · Claude 대체"})), dd.Job(lambda o: o.update(r={}))
    ok.done.wait(1), bad.done.wait(1)
    d.external_jobs = {"CX-1": ok, "AG-C": bad}
    d.external(False)
    (_, t1, f1), (_, t2, f2) = d.queue
    assert "Claude 대체" in t1 and f1
    assert t2.startswith("[실패]") and f2
