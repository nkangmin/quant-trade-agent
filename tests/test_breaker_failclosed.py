"""차단기 fail-closed: 계산 불가·선물 경로에서도 당일 신규 매수를 막는다."""
from datetime import datetime

import common
import safety
import session

NAN = float("nan")
BUY = {"ticker": "QQQ", "side": "BUY", "qty": 1, "limit_price": 100}


def test_nan_day_return_blocks_paper_buy(monkeypatch):
    monkeypatch.setattr(session, "day_return", lambda *_: NAN)
    assert session.guard([BUY], {}, {"active": True})


def test_bad_prev_equity_blocks_live_buy():
    limits = safety.LiveLimits(capital=10000, max_order_usd=1000, max_orders_per_day=5, daily_loss_pct=3.0)
    for prev in (None, 0, NAN):
        state = {**common.default_state(), "prev_equity": prev}
        assert any("계산할 수 없음" in m for m in safety.check_live_guard([BUY], state, limits)), prev


def test_futures_breaker_is_persisted_and_nan_quote_dropped(monkeypatch):
    import futures_book
    state = {**common.default_state(), "futures": [{"symbol": "ES", "side": "BUY", "qty": 1, "entry": 100}]}
    seen = {}
    monkeypatch.setattr(common, "is_paper", lambda: True)
    monkeypatch.setattr(common, "load_state", lambda *a: state)
    monkeypatch.setattr(common, "save_state", lambda *a: None)
    monkeypatch.setattr(session, "read", lambda: {"active": True, "start_equity": 100})
    monkeypatch.setattr(session, "day_return", lambda *_: -0.03)
    monkeypatch.setattr(session, "write", lambda **k: seen.update(k))
    monkeypatch.setattr(session, "save_json", lambda path, data: seen.update(file=path.name))
    monkeypatch.setattr(session, "yahoo_prices", lambda syms: {s: NAN for s in syms})
    monkeypatch.setattr(session, "falsified", lambda *a: {})
    monkeypatch.setattr(futures_book, "guard_cycle", lambda st, prices, *a: seen.update(prices=prices) or [])
    session.run_futures(datetime.now(session.NY))
    assert seen["breaker"] is True and seen["file"] == "breaker_day.json" and seen["prices"] == {}


def test_tripped_breaker_with_nan_return_still_passes_breaker_level(monkeypatch):
    import futures_book
    state = {**common.default_state(), "futures": [{"symbol": "ES", "side": "BUY", "qty": 1, "entry": 100}]}
    seen = {}
    monkeypatch.setattr(common, "is_paper", lambda: True)
    monkeypatch.setattr(common, "load_state", lambda *a: state)
    monkeypatch.setattr(common, "save_state", lambda *a: None)
    monkeypatch.setattr(session, "read", lambda: {"active": True, "start_equity": 100, "breaker": True})
    monkeypatch.setattr(session, "day_return", lambda *_: NAN)
    monkeypatch.setattr(session, "yahoo_prices", lambda syms: {})
    monkeypatch.setattr(session, "falsified", lambda *a: {})
    monkeypatch.setattr(futures_book, "guard_cycle", lambda st, p, day_ret, br, d: seen.update(r=day_ret) or [])
    session.run_futures(datetime.now(session.NY))
    assert seen["r"] <= -session.risk_policy.CIRCUIT_BREAKER


def test_nan_stored_price_does_not_disable_day_return():
    state = {**common.default_state(1000.0), "last_prices": {"QQQ": NAN}, "futures_prices": {"MNQ": NAN}}
    state["positions"] = {"QQQ": {"qty": 1, "avg_price": 100}}
    r = session.day_return(state, {"start_equity": 1000})
    assert r == r


def test_breaker_flatten_ignores_stale_stored_price():
    import futures_book
    state = {**common.default_state(100000.0), "futures_prices": {"MNQ": 26400.0},
             "futures": [{"symbol": "MNQ", "side": "BUY", "qty": 1, "entry": 26400, "stop": 0, "target": 1e9,
                          "expiry": "2027-03-19"}]}
    assert futures_book.guard_cycle(state, {}, -0.03, 0.025) == [] and state["futures"]


def test_nan_start_equity_trips_breaker_level():
    state = common.default_state(1000.0)
    assert session.breaker_return(state, {"start_equity": NAN}) == -session.risk_policy.CIRCUIT_BREAKER
    assert session.breaker_return(state, {"start_equity": None}) == 0.0
    assert session.breaker_return(state, {"start_equity": 1000.0}) == 0.0


def test_inf_start_equity_trips_breaker_level():
    state = {"cash_usd": 50000.0, "positions": {}, "last_prices": {}}
    for start in (float("inf"), float("-inf")):
        assert session.breaker_return(state, {"start_equity": start}) <= -session.risk_policy.CIRCUIT_BREAKER


def test_bad_held_quote_trips_breaker_level():
    for bad in (NAN, 0, -1.0, float("inf")):
        state = {**common.default_state(1000.0), "positions": {"QQQ": {"qty": 1, "avg_price": 100}},
                 "last_prices": {"QQQ": bad}}
        assert session.breaker_return(state, {"start_equity": 1000.0}) == -session.risk_policy.CIRCUIT_BREAKER
        state = {**common.default_state(1000.0), "futures_prices": {"MNQ": bad},
                 "futures": [{"symbol": "MNQ", "side": "BUY", "qty": 1, "entry": 26400}]}
        assert session.breaker_return(state, {"start_equity": 1000.0}) == -session.risk_policy.CIRCUIT_BREAKER
    assert session.breaker_return({**common.default_state(1000.0), "last_prices": {"SPY": NAN}},
                                  {"start_equity": 1000.0}) == 0.0


def test_finalize_halts_when_breaker_left_holdings(monkeypatch):
    saved, said = [], []
    state = {**common.default_state(1000.0), "futures": [{"symbol": "MNQ", "side": "BUY", "qty": 1, "entry": 26400}]}
    monkeypatch.setattr(session.common, "load_state", lambda *a, **k: state)
    monkeypatch.setattr(session.common, "save_state", lambda s, *a, **k: saved.append(s["emergency_halt"]))
    monkeypatch.setattr(session, "read", lambda: {"breaker": True, "report_date": None})
    monkeypatch.setattr(session, "write", lambda **k: k)
    monkeypatch.setattr(session, "notify", said.append)
    monkeypatch.setattr(session.log_step, "stage", lambda *a, **k: None)
    monkeypatch.setattr(session, "_calibrate_step", lambda: None)
    session.finalize("정규장 마감", send=False)
    assert saved == [True] and said
