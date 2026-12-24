import sys; sys.path.insert(0, "scripts")
from datetime import date
import pytest
import common
import futures_book as b

TODAY = date(2026, 12, 15)

def order(**kw):
    o = {"symbol": "MNQ", "side": "BUY", "qty": 2, "limit_price": 26400.0, "stop_loss": 26300.0,
         "target": 26600.0, "expiry": "2027-03-19"}
    o.update(kw); return o

@pytest.fixture(autouse=True)
def paper(monkeypatch):
    monkeypatch.setenv("PAPER_TRADING", "True")

def test_open_then_close_pnl_and_cash():
    st = common.default_state(100000.0)
    r = b.open_position(st, order(), TODAY)
    assert r["status"] == "FILLED" and st["futures"][0]["qty"] == 2
    assert st["cash_usd"] == pytest.approx(100000 - 1.0)                 # 수수료 0.5*2
    c = b.close_position(st, "MNQ", 26450.0)
    assert c["status"] == "FILLED" and not st["futures"]
    assert c["realized_pnl"] == pytest.approx(50 * 2 * 2 - 1.0 - 1.0)     # (50pt*$2*2계약) - 청산수수료 - 진입수수료
    assert st["cash_usd"] == pytest.approx(100000 - 1.0 + 200 - 1.0)

def test_vetoed_order_is_not_filled():
    st = common.default_state(100000.0)
    r = b.open_position(st, order(qty=50), TODAY)                         # 손실 예산 초과
    assert r["status"] == "REJECTED" and r["verdict"] == "VETO" and not st["futures"] and st["cash_usd"] == 100000.0

def test_short_pnl_and_opposite_side_blocked():
    st = common.default_state(100000.0)
    assert b.open_position(st, order(side="SELL", limit_price=26400, stop_loss=26500, target=26200, qty=1), TODAY)["status"] == "FILLED"
    assert b.open_position(st, order(), TODAY)["status"] == "REJECTED"    # 반대 방향
    assert b.close_position(st, "MNQ", 26350.0)["realized_pnl"] == pytest.approx(100 - 0.5 - 0.5)

def test_stop_gap_fills_worse_than_stop():
    st = common.default_state(100000.0)
    b.open_position(st, order(qty=1), TODAY)
    r = b.check_stops(st, {"MNQ": 26200.0})                               # 손절 26300 을 갭으로 하회
    assert r[0]["reason"] == "손절" and r[0]["avg_price"] == 26200.0 and not st["futures"]
    st2 = common.default_state(100000.0)
    b.open_position(st2, order(qty=1), TODAY)
    assert b.check_stops(st2, {"MNQ": 26299.5})[0]["avg_price"] == 26299.0  # 손절가-슬리피지 1pt
    st3 = common.default_state(100000.0)
    b.open_position(st3, order(qty=1), TODAY)
    assert b.check_stops(st3, {"MNQ": 26500.0}) == [] and st3["futures"]

def test_flatten_and_status_margin():
    st = common.default_state(100000.0)
    b.open_position(st, order(qty=3), TODAY)
    s = b.status(st, {"MNQ": 26400.0})
    assert s["positions"] == 1 and s["margin_used_pct"] == pytest.approx(6300 / s["equity"], rel=1e-3)
    assert len(b.flatten_all(st, {"MNQ": 26400.0})) == 1 and not st["futures"]

def test_live_mode_never_fills(monkeypatch):
    monkeypatch.setenv("PAPER_TRADING", "False")
    st = common.default_state(100000.0)
    assert b.open_position(st, order(), TODAY)["status"] == "REJECTED" and not st.get("futures")
    st["futures"] =[{"symbol": "MNQ", "side": "BUY", "qty": 1, "entry": 1, "stop": 0, "target": 2, "expiry": "2027-03-19"}]
    assert b.close_position(st, "MNQ", 1.0)["status"] == "REJECTED"

def test_guard_cycle_breaker_margin_expiry_and_normal():
    def fresh(**kw):
        st = common.default_state(100000.0)
        b.open_position(st, order(qty=3, **kw), TODAY)
        return st
    st = fresh()
    assert b.guard_cycle(st, {"MNQ": 26400.0}, -0.01, 0.025, TODAY) == [] and st["futures"]          # 정상: 유지
    st = fresh()
    r = b.guard_cycle(st, {"MNQ": 26400.0}, -0.026, 0.025, TODAY)                                     # 차단기
    assert r and "차단기" in r[0]["reason"] and not st["futures"]
    st = fresh()
    st["cash_usd"] = 7000.0                                                                             # 증거금 6,300/자산≈7,000 → 90%
    r = b.guard_cycle(st, {"MNQ": 26400.0}, None, 0.025, TODAY)
    assert r and "증거금" in r[0]["reason"] and not st["futures"]
    st = fresh(); st["futures"][0]["expiry"] = "2026-12-16"                                             # 만기 1거래일
    r = b.guard_cycle(st, {"MNQ": 26400.0}, None, 0.025, TODAY)
    assert r and "만기" in r[0]["reason"]
    assert b.guard_cycle(common.default_state(1.0), {}, -0.5, 0.025, TODAY) == []                       # 선물 없음

def test_flatten_without_price_keeps_position():
    st = common.default_state(100000.0)
    b.open_position(st, order(qty=1), TODAY)
    st.pop("futures_prices", None)
    assert b.flatten_all(st, {}) == [] and st["futures"]          # 진입가로 체결을 지어내지 않는다
