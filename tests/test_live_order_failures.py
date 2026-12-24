from datetime import datetime

import pytest
import execute_order as eo
import safety

ORDER = {"ticker": "NVDA", "side": "BUY", "qty": 5.0, "limit_price": 100.0}


class Broker:
    def __init__(self, ask=100.0, fail=False):
        self.ask, self.fail, self.calls = ask, fail, []

    def place_order(self, *a, **k):
        return {"orderId": "a"}

    def get_order(self, oid):
        if self.fail:
            self.fail = False
            raise TimeoutError
        return {"status": "CANCELED" if "cancel" in self.calls else "PENDING", "execution": {"filledQuantity": "2", "averageFilledPrice": "100"}}

    def get_best_quotes(self, sym):
        return self.ask - 0.1, self.ask

    def modify_order(self, oid, px):
        self.calls.append("modify")
        return {"orderId": "b"}

    def cancel_order(self, oid):
        self.calls.append("cancel")
        return {"orderId": "c"}


def test_buy_is_not_repriced_above_approved_limit():
    b = Broker(ask=108.0)
    r = eo.execute_with_reconciliation(b, ORDER, sleep=lambda s: None)
    assert b.calls == ["cancel"] and r["status"] == "PARTIAL_CANCELED"


def test_error_after_send_cancels_and_reports_unknown():
    b = Broker(fail=True)
    r = eo.execute_with_reconciliation(b, ORDER, sleep=lambda s: None)
    assert b.calls == ["cancel"] and r["status"] == "UNKNOWN" and r["filled_qty"] == 2


def test_live_fill_is_booked_even_without_cash():
    state = {"cash_usd": 0.0, "positions": {}, "last_prices": {}}
    r = eo.paper_fill(state, ORDER, check_cash=False)
    assert r["status"] != "REJECTED" and state["positions"]["NVDA"]["qty"] == 5


def test_sync_restores_stop_and_expires_old_sell_flag():
    class C:
        def get_usd_buying_power(self):
            return 1000.0

        def get_holdings(self):
            return [{"symbol": "NVDA", "quantity": "5", "avg_price": "100", "last_price": "99"}]

    state = {"positions": {"NVDA": {"qty": 5, "stop_sell_submitted": True, "stop_sell_date": "2000-01-03"}},
             "pending_stops": {"NVDA": 90.0}, "live_initialized": True}
    p = eo.sync_live_state(C(), state, capital_cap=10000)["positions"]["NVDA"]
    assert p["stop_loss"] == 90.0 and "stop_sell_submitted" not in p


def test_order_id_uses_us_date(monkeypatch):
    class D(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 23, 10, 5, tzinfo=tz)

    monkeypatch.setattr(safety, "datetime", D)
    assert safety.make_client_order_id(ORDER).startswith("20261223-")


def test_unknown_result_notice_is_flagged():
    out = {"executed": True, "results": [{"ticker": "NVDA", "side": "BUY", "filled_qty": 0.0, "avg_price": 0.0, "status": "UNKNOWN"}]}
    assert "[주의]" in eo.live_result_notice(out)


def test_send_error_is_unknown_and_modify_error_counts_fill_once():
    class SendFail(Broker):
        def place_order(self, *a, **k):
            raise TimeoutError

    class ModifyFail(Broker):
        def modify_order(self, oid, px):
            raise TimeoutError

    assert eo.execute_with_reconciliation(SendFail(), ORDER, sleep=lambda s: None)["status"] == "UNKNOWN"
    r = eo.execute_with_reconciliation(ModifyFail(), ORDER, sleep=lambda s: None)
    assert r["status"] == "UNKNOWN" and r["filled_qty"] == 2


def test_finished_stop_sell_is_watched_again_but_open_one_is_not():
    import telegram_bot_listener as tl

    class C:
        def __init__(self, status):
            self.status = status

        def get_order(self, oid):
            return {"status": self.status}

    def flagged():
        return {"positions": {"NVDA": {"qty": 3, "stop_sell_submitted": True, "stop_sell_date": "2026-12-23", "stop_sell_oid": "s"}}}

    open_, done = flagged(), flagged()
    tl._release_finished_stop_sells(C("PENDING"), open_)
    tl._release_finished_stop_sells(C("REJECTED"), done)
    assert open_["positions"]["NVDA"]["stop_sell_submitted"]
    assert "stop_sell_submitted" not in done["positions"]["NVDA"] and done["positions"]["NVDA"]["stop_sell_tries"] == 1


def test_sync_keeps_stop_sell_order_id():
    class C:
        def get_usd_buying_power(self):
            return 1000.0

        def get_holdings(self):
            return [{"symbol": "NVDA", "quantity": "3", "avg_price": "100", "last_price": "99"}]

    state = {"positions": {"NVDA": {"qty": 3, "stop_sell_oid": "s", "stop_sell_tries": 1}}, "live_initialized": True}
    p = eo.sync_live_state(C(), state, capital_cap=10000)["positions"]["NVDA"]
    assert p["stop_sell_oid"] == "s" and p["stop_sell_tries"] == 1


def test_stale_pending_stop_of_unheld_ticker_is_dropped():
    class C:
        def get_usd_buying_power(self):
            return 1000.0

        def get_holdings(self):
            return []

    state = {"positions": {}, "live_initialized": True, "pending_stops": {"NVDA": 90.0, "AAPL": 80.0},
             "pending_stop_dates": {"NVDA": "2000-01-03", "AAPL": "2999-01-01"}}
    assert eo.sync_live_state(C(), state, capital_cap=10000)["pending_stops"] == {"AAPL": 80.0}


def test_run_stops_sending_after_unknown_result(tmp_path, monkeypatch):
    sent = []

    def unknown(client, order, **k):
        sent.append(order["ticker"])
        return {"status": "UNKNOWN", "filled_qty": 0.0, "avg_price": 0.0, "method": "x", "log": []}

    stubs = {"is_paper": lambda: False, "load_env": lambda: None, "sync_live_state": lambda *a, **k: None,
             "validate_orders": lambda *a, **k: {"verdict": "APPROVED", "violations": [], "mdd": 0.0},
             "check_live_guard": lambda *a, **k: [], "market_open": lambda *a, **k: (True, ""),
             "market_staleness": lambda *a, **k: None, "record_trade": lambda *a, **k: None,
             "execute_with_reconciliation": unknown}
    for name, fn in stubs.items():
        monkeypatch.setattr(eo, name, fn)
    monkeypatch.setattr(eo.trade_journal, "provenance", lambda *a: {})
    monkeypatch.setattr(eo.LiveLimits, "from_env", classmethod(lambda cls, mode: type("L", (), {"capital": 1000.0})()))
    orders = [{**ORDER, "stop_loss": 90.0}, {**ORDER, "ticker": "AAPL", "stop_loss": 90.0}]

    out = eo.run({"orders": orders}, live=True, client=object(), state_path=tmp_path / "s.json",
                 market={"prices": {}, "data_source": "TEST"})

    assert sent == ["NVDA"] and [r["status"] for r in out["results"]] == ["UNKNOWN"]
    assert eo.load_state(tmp_path / "s.json")["pending_stops"] == {"NVDA": 90.0}


def test_closed_order_is_not_modified():
    class Rejected(Broker):
        def get_order(self, oid):
            return {"status": "REJECTED", "execution": {"filledQuantity": "0", "averageFilledPrice": "0"}}

    b = Rejected()
    r = eo.execute_with_reconciliation(b, ORDER, sleep=lambda s: None)
    assert b.calls == [] and r["status"] == "CANCELED"


@pytest.mark.parametrize("seq,sends", [
    (["CANCELED", "PARTIAL_CANCELED"], 2), (["UNKNOWN"], 1), (["FILLED"], 1),
    (["CANCELED", "REJECTED", "FILLED"], 3)])
def test_same_order_resent_only_after_empty_cancel(tmp_path, monkeypatch, seq, sends):
    keys, statuses = [], iter(seq)

    def fake(client, order, client_order_id=None, **k):
        keys.append(client_order_id)
        st = next(statuses)
        q = 2.0 if st in ("PARTIAL_CANCELED", "FILLED") else 0.0
        return {"status": st, "filled_qty": q, "avg_price": 100.0, "method": "x", "log": []}

    booked = []
    stubs = {"is_paper": lambda: False, "load_env": lambda: None, "sync_live_state": lambda *a, **k: None,
             "validate_orders": lambda *a, **k: {"verdict": "APPROVED", "violations": [], "mdd": 0.0},
             "check_live_guard": lambda *a, **k: [], "market_open": lambda *a, **k: (True, ""),
             "market_staleness": lambda *a, **k: None, "record_trade": lambda *a, **k: None,
             "paper_fill": lambda *a, **k: booked.append(1) or {}, "execute_with_reconciliation": fake}
    for name, fn in stubs.items():
        monkeypatch.setattr(eo, name, fn)
    monkeypatch.setattr(eo.trade_journal, "provenance", lambda *a: {})
    monkeypatch.setattr(eo.LiveLimits, "from_env", classmethod(lambda cls, mode: type("L", (), {"capital": 1000.0})()))
    for _ in range(sends + 1):
        out = eo.run({"orders": [{**ORDER, "stop_loss": 90.0}]}, live=True, client=object(),
                     state_path=tmp_path / "s.json", market={"prices": {}, "data_source": "TEST"})

    assert keys == [keys[0]] + [f"{keys[0]}-{n}" for n in range(2, sends + 1)] and len(keys[-1]) <= 36
    assert len(booked) == (seq[-1] != "UNKNOWN")
    if seq[-1] == "UNKNOWN":     # 다음 실행의 매수는 실전 가드가 막는다
        assert out["verdict"]["guard"] == "live" and not out["executed"]
    else:
        assert out["results"][0]["method"] == "중복 차단"


def test_sells_continue_after_unknown_sell_but_buys_stop(tmp_path, monkeypatch):
    sent = []

    def unknown(client, order, **k):
        sent.append(order["ticker"])
        return {"status": "UNKNOWN", "filled_qty": 0.0, "avg_price": 0.0, "method": "x", "log": []}

    stubs = {"is_paper": lambda: False, "load_env": lambda: None, "sync_live_state": lambda *a, **k: None,
             "validate_orders": lambda *a, **k: {"verdict": "APPROVED", "violations": [], "mdd": 0.0},
             "check_live_guard": lambda *a, **k: [], "market_open": lambda *a, **k: (True, ""),
             "market_staleness": lambda *a, **k: None, "record_trade": lambda *a, **k: None,
             "execute_with_reconciliation": unknown}
    for name, fn in stubs.items():
        monkeypatch.setattr(eo, name, fn)
    monkeypatch.setattr(eo.trade_journal, "provenance", lambda *a: {})
    monkeypatch.setattr(eo.LiveLimits, "from_env", classmethod(lambda cls, mode: type("L", (), {"capital": 1000.0})()))
    orders = [{**ORDER, "ticker": "TSLA", "stop_loss": 90.0}, {**ORDER, "side": "SELL"},
              {**ORDER, "ticker": "AAPL", "side": "SELL"}]

    eo.run({"orders": orders}, live=True, client=object(), state_path=tmp_path / "s.json",
           market={"prices": {}, "data_source": "TEST"})

    assert sent == ["NVDA", "AAPL"]


@pytest.mark.parametrize("status,blocked", [("UNKNOWN", True), ("FILLED", False)])
def test_unknown_order_blocks_buys_in_later_runs(tmp_path, monkeypatch, status, blocked):
    sent = []

    def fake(client, o, **k):
        sent.append(o["ticker"])
        return {"status": status, "filled_qty": 0.0, "avg_price": 0.0, "method": "x", "log": []}

    monkeypatch.setattr(eo, "execute_with_reconciliation", fake)
    monkeypatch.setenv("LIVE_MAX_CAPITAL_USD", "10000")
    monkeypatch.setattr(eo, "is_paper", lambda: False)
    monkeypatch.setattr(eo, "sync_live_state", lambda *a: None)
    monkeypatch.setattr(eo, "check_live_guard", lambda *a: [])
    monkeypatch.setattr(eo, "market_open", lambda *a: (True, ""))
    monkeypatch.setattr(eo, "market_staleness", lambda *a: "")
    monkeypatch.setattr(eo, "validate_orders", lambda *a, **k: {"verdict": "APPROVED", "violations": []})
    monkeypatch.setattr(eo, "record_trade", lambda *a, **k: None)
    monkeypatch.setattr(eo, "_record_vetoes", lambda *a, **k: None)
    path = tmp_path / "s.json"
    first = eo.run({"orders": [ORDER]}, live=True, client=object(), state_path=path)
    second = eo.run({"orders": [{**ORDER, "limit_price": 100.1}]}, live=True, client=object(), state_path=path)
    assert first["executed"] and len(sent) == (1 if blocked else 2)
    assert (not second["executed"]) == blocked
