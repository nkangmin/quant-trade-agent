"""장애 주입: 깨진 장부·비정상 숫자·갭·동시 저장에서 닫힌 쪽(fail closed)으로 동작해야 한다. 임시 폴더만 쓴다."""
import json
import math
import sys
import threading
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import common  # noqa: E402
import execute_order as eo  # noqa: E402
import fetch_market_data as fmd  # noqa: E402
import futures_book as fb  # noqa: E402
import quant_alpha_lab_v3 as v3  # noqa: E402
from quant_core import portfolio_opt as po  # noqa: E402
from quant_core import validation_lab as vl  # noqa: E402
import risk_calculator as rc  # noqa: E402
import run_state  # noqa: E402
import safety  # noqa: E402
import session  # noqa: E402
import web_control  # noqa: E402

NAN, INF = float("nan"), float("inf")
ORDER = {"ticker": "QQQ", "side": "BUY", "qty": 1, "limit_price": 100, "stop_loss": 95, "target": 115}
MARKET = {"regime": "BULL_TREND", "prices": {"QQQ": 100}}


@pytest.fixture(autouse=True)
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(web_control, "DATA", tmp_path)
    monkeypatch.setattr(session, "DATA", tmp_path)
    monkeypatch.setattr(session, "FILE", tmp_path / "session.json")
    monkeypatch.setenv("PAPER_TRADING", "True")
    return tmp_path


def verdict(order=None, state=None, market=MARKET):
    return rc.validate_orders({"orders": [{**ORDER, **(order or {})}]}, {**common.default_state(), **(state or {})},
                              market, mode="scalp")["verdict"]


@pytest.mark.parametrize("text", ['{"cash_usd": 5', "", "[]", "null", "{}", '{"cash_usd": NaN, "positions": {}}',
                                  '{"cash_usd": 1, "positions": {"QQQ": {"qty": 1}}}'])
def test_corrupt_ledger_is_never_replaced_by_default(tmp_data, text):
    p = tmp_data / "s.json"
    p.write_text(text)
    with pytest.raises(common.LedgerCorrupt):
        eo.run({"orders": [ORDER]}, state_path=p, market=MARKET, mode="scalp")
    assert p.read_text() == text


def test_missing_ledger_still_starts_fresh_and_nan_is_not_saved(tmp_data):
    p = tmp_data / "s.json"
    st = common.load_state(p)
    common.save_state(st, p)
    before = p.read_text()
    with pytest.raises(common.LedgerCorrupt):
        common.save_state({**st, "cash_usd": NAN}, p)
    assert p.read_text() == before


def test_sane_order_still_approved():
    assert verdict() == "APPROVED"


@pytest.mark.parametrize("field,value", [("qty", NAN), ("qty", INF), ("limit_price", 0), ("limit_price", NAN),
                                         ("stop_loss", NAN), ("target", INF), ("target", NAN)])
def test_bad_order_number_vetoed(field, value):
    assert verdict({field: value}) == "VETO"


@pytest.mark.parametrize("state,prices", [
    ({"cash_usd": NAN}, {}), ({"peak_equity": NAN}, {}), ({}, {"QQQ": NAN}), ({}, {"QQQ": 0}),
    ({"positions": {"GLD": {"qty": 1, "avg_price": 10}}}, {"GLD": NAN}),
])
def test_bad_account_or_market_number_blocks_buy(state, prices):
    assert verdict(state=state, market={**MARKET, "prices": {"QQQ": 100, **prices}}) == "VETO"


def test_gap_down_below_stop_blocks_buy_but_exit_still_fires(tmp_data):
    out = eo.run({"orders": [ORDER]}, state_path=tmp_data / "s.json",
                 market={**MARKET, "prices": {"QQQ": 85}}, mode="scalp")
    assert not out["executed"]
    pos = {"qty": 1, "avg_price": 100, "stop_loss": 95}
    assert session.exit_reason(pos, 85, 100, 100, date(2026, 12, 22)) == "손절"


@pytest.mark.parametrize("key", ["qty", "limit_price"])
@pytest.mark.parametrize("value", [NAN, INF, 0, -1])
def test_paper_fill_rejects_bad_numbers(key, value):
    st = common.default_state()
    assert eo.paper_fill(st, {**ORDER, key: value})["status"] == "REJECTED"
    assert st["cash_usd"] == common.DEFAULT_CAPITAL and not st["positions"]


def test_nan_market_price_is_not_persisted_on_sell(tmp_data):
    p = tmp_data / "s.json"
    common.save_state({**common.default_state(), "positions": {"QQQ": {"qty": 1, "avg_price": 100}}}, p)
    eo.run({"orders": [{"ticker": "QQQ", "side": "SELL", "qty": 1, "limit_price": 100}]}, state_path=p,
           market={"regime": "BULL_TREND", "prices": {"GLD": NAN}}, mode="scalp")
    assert not common.load_state(p)["positions"]


@pytest.mark.parametrize("bad", ["nan", "inf"])
def test_live_limits_ignore_non_finite_env(monkeypatch, bad):
    monkeypatch.setenv("LIVE_MAX_CAPITAL_USD", bad)
    monkeypatch.setenv("LIVE_MAX_ORDER_USD", bad)
    lim = safety.LiveLimits.from_env("scalp")
    assert lim.capital == 0 and math.isfinite(lim.max_order_usd)


@pytest.mark.parametrize("field", ["limit_price", "stop_loss", "target"])
def test_futures_nan_vetoed(field):
    order = {"symbol": "MNQ", "side": "BUY", "qty": 1, "limit_price": 26400, "stop_loss": 26350, "target": 26500,
             "expiry": "2027-03-19", field: NAN}
    st = common.default_state(100000)
    r = fb.open_position(st, order, today=date(2026, 12, 22), market={"regime": "BULL_TREND", "prices": {}})
    assert r["status"] == "REJECTED" and not st.get("futures")


def test_corrupt_breaker_and_session_files_fail_closed(tmp_data):
    (tmp_data / "breaker_day.json").write_text("{bro")
    (tmp_data / "session.json").write_text("{bro")
    assert session.halted_today()
    assert session.guard([ORDER], common.default_state())


def test_run_state_concurrent_updates_are_not_lost(tmp_data):
    p = tmp_data / "r.json"
    ids = [str(i) for i in range(20)]
    run_state.start("paper", "x", None, ids, path=p)
    th = [threading.Thread(target=run_state.agent, args=(i, "COMPLETED", p)) for i in ids]
    [t.start() for t in th]
    [t.join() for t in th]
    assert all(v["state"] == "COMPLETED" for v in run_state.load(p)["agents"].values())


def test_web_halt_waits_for_ledger_lock(tmp_data):
    common.save_state(common.default_state(), tmp_data / "portfolio_state.json")
    t = threading.Thread(target=web_control.set_halt, args=(True,))
    with common.ledger_lock():
        st = common.load_state()
        t.start()
        t.join(0.3)
        common.save_state(st)          # 집행 쪽의 늦은 저장
    t.join(5)
    assert json.loads((tmp_data / "portfolio_state.json").read_text())["emergency_halt"] is True


@pytest.mark.parametrize("utc,open_", [("2026-03-06T14:29", False), ("2026-03-06T14:30", True),
                                       ("2026-03-09T13:30", True), ("2026-10-30T13:30", True),
                                       ("2026-11-02T13:30", False), ("2026-11-02T14:30", True)])
def test_ny_open_across_dst(utc, open_):
    assert safety.market_open_local(datetime.fromisoformat(utc).replace(tzinfo=timezone.utc))[0] is open_


def test_live_buy_on_synthetic_market_data_is_blocked(tmp_data, monkeypatch):
    class Client:                       # 가짜: 주문 메서드가 없어 전송을 시도하면 시험이 깨진다
        def get_usd_buying_power(self):
            return 1000

        def get_holdings(self):
            return []

    monkeypatch.setenv("PAPER_TRADING", "False")
    monkeypatch.setenv("LIVE_MAX_CAPITAL_USD", "1000")
    monkeypatch.setattr(eo, "load_env", lambda: None)
    monkeypatch.setattr(eo.trade_journal, "record", lambda *a, **k: None)
    out = eo.run({"orders": [ORDER]}, live=True, client=Client(), state_path=tmp_data / "live.json",
                 market={**MARKET, "data_source": "SYNTHETIC"}, mode="scalp")
    assert not out["executed"] and any("SYNTHETIC" in v for v in out["verdict"]["violations"])


@pytest.mark.parametrize("fn", [po.ledoit_wolf, po.rmt_clean_cov])
@pytest.mark.parametrize("X", [np.ones((1, 3)), np.zeros((50, 3)), np.array([[0.01, NAN], [0.02, 0.01], [0.0, 0.02]])])
def test_degenerate_covariance_input_raises(fn, X):
    with pytest.raises(ValueError):
        fn(X)


def test_one_flat_asset_raises_where_it_would_give_nan():
    X = np.column_stack([np.random.default_rng(0).normal(0, 0.01, 50), np.zeros(50)])
    with pytest.raises(ValueError):
        po.rmt_clean_cov(X)
    with pytest.raises(ValueError):
        po.ledoit_wolf(X, "constant_corr")


def test_price_asof_is_last_bar_date_and_stale_bar_blocks_live():
    data = fmd._synthetic()
    last = data["hist"]["QQQ"].index[-1].date()
    data["hist"]["QQQ"] = data["hist"]["QQQ"].iloc[:-10]      # 한 종목만 낡아도 가장 오래된 봉을 쓴다
    meta = fmd.build(data, today=last)[1]
    assert meta["price_asof"] == data["hist"]["QQQ"].index[-1].date().isoformat() and meta["date"] == last.isoformat()
    now = datetime(2026, 12, 23, 15, tzinfo=timezone.utc)
    assert eo.market_staleness({"date": "2026-12-23", "price_asof": "2026-12-01"}, now)
    assert eo.market_staleness({"date": "2026-12-23", "price_asof": None}, now)
    assert eo.market_staleness({"date": "2026-12-01", "price_asof": "2026-12-22"}, now)
    assert eo.market_staleness({"date": "2026-12-23", "price_asof": "2026-12-22"}, now) is None


def test_gauntlet_cost_conversion_gives_gross_minus_intended_cost():
    rng = np.random.default_rng(0)
    R = rng.normal(0, 0.01, (60, 3))
    W = np.full((60, 3), np.nan)
    W[::5] = rng.uniform(-0.6, 0.9, (12, 3))                  # 매매·공매도·레버리지
    v = v3.simulate(W, R, np.zeros(60), funded=np.ones(3, bool))
    gross, cost = np.asarray(v["gross"]), np.asarray(v["cost"])
    assert (cost >= 0).all() and cost.sum() > 0
    got = vl.cost_stress(gross, cost / 1e-4, 1.0, mults=(1, 2))
    for m in (1, 2):
        assert got[m]["cum_return"] == pytest.approx(np.prod(1 + gross - m * cost) - 1, rel=1e-12)


def test_live_guard_is_closed_for_a_year_without_holiday_table(monkeypatch):
    class Client:                                             # 토스 달력은 열림이라고 답한다
        request = None

    monkeypatch.setattr(safety, "market_open_toss", lambda client, now=None: (True, "정규장"))
    now = datetime(2028, 3, 1, 15, tzinfo=timezone.utc)       # 평일 뉴욕 10:00
    assert 2028 not in safety.NYSE_HOLIDAYS
    for ok, why in (safety.market_open_local(now), safety.market_open(Client(), now)):
        assert not ok and "2028" in why


def test_2027_nyse_calendar():
    ny = lambda m, d, h: datetime(2027, m, d, h, tzinfo=safety.NY)
    assert safety.market_open_local(ny(3, 3, 10))[0]
    assert not safety.market_open_local(ny(3, 26, 10))[0]       # Good Friday
    assert not safety.market_open_local(ny(12, 24, 10))[0]      # 크리스마스 대체 휴장
    assert safety.market_open_local(ny(11, 26, 12))[0] and not safety.market_open_local(ny(11, 26, 14))[0]


def test_telegram_reports_corrupt_ledger(monkeypatch):
    import common
    import telegram_bot_listener as tb

    def broken(*a, **k):
        raise common.LedgerCorrupt("x")

    monkeypatch.setattr(tb, "_handle_command", broken)
    monkeypatch.setattr(tb, "_check_stop_losses", broken)
    assert tb.handle_command("/status") == tb.LEDGER_ALERT
    assert tb.check_stop_losses(paper=True) == [tb.LEDGER_ALERT]


@pytest.mark.parametrize("cmd", ["/panic_sell", "/pause now"])
def test_command_path_waits_for_ledger_lock(tmp_data, cmd):
    """웹은 handle_command 를 바로 부른다. 집행 중인 늦은 저장이 정지를 풀면 안 된다."""
    import telegram_bot_listener as tb
    common.save_state(common.default_state())
    t = threading.Thread(target=tb.handle_command, args=(cmd,))
    with common.ledger_lock():
        st = common.load_state()
        t.start()
        t.join(0.5)
        common.save_state(st)
    t.join(5)
    assert common.load_state()["emergency_halt"] is True


@pytest.mark.parametrize("open_", [True, False])
def test_report_close_keeps_halt_and_skips_close_in_session(tmp_data, monkeypatch, open_):
    import letter
    import send_telegram as st_mod
    st = common.default_state()
    st["live_orders_today"] = 3
    common.save_state(st)

    def slow_send(text):                       # 보내는 동안 다른 프로세스가 정지를 저장
        cur = common.load_state()
        cur["emergency_halt"] = True
        common.save_state(cur)
        return 1

    monkeypatch.setattr(st_mod, "DATA", tmp_data)
    monkeypatch.setattr(st_mod, "send_telegram", slow_send)
    monkeypatch.setattr(st_mod, "send_journal", lambda *a: "ok")
    monkeypatch.setattr(letter, "today", lambda *a: "t")
    monkeypatch.setattr(st_mod, "market_open_local", lambda: (open_, ""))
    assert st_mod.main([]) == 0
    end = common.load_state()
    assert end["emergency_halt"] is True
    assert end["live_orders_today"] == (3 if open_ else 0)
