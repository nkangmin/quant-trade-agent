import sys; sys.path.insert(0, "scripts")
from datetime import date
import futures_risk as f

TODAY = date(2026, 12, 15)
EQ = 100000.0

def order(**kw):
    o = {"symbol": "MNQ", "side": "BUY", "qty": 1, "limit_price": 26400.0, "stop_loss": 26300.0,
         "target": 26600.0, "expiry": "2027-03-19"}
    o.update(kw); return o

def st(**kw):
    s = {"emergency_halt": False, "futures": [], "prev_equity": EQ, "peak_equity": EQ}
    s.update(kw); return s

def test_small_order_approved():
    r = f.validate_futures(order(), st(), EQ, TODAY)
    assert r["verdict"] == "APPROVED", r["violations"]

def test_leverage_is_reported_not_capped_but_loss_budget_caps_size():
    # MNQ 1계약 손절 100pt*$2*1.5=$300. 예산 2.8% of 100k = $2,800 → 최대 9계약
    assert f.max_contracts(EQ, 26400, 26300, "MNQ") == 9
    ok = f.validate_futures(order(qty=9), st(), EQ, TODAY)
    assert ok["verdict"] == "APPROVED" and ok["leverage_after"] > 4        # 3배 넘는 레버리지도 손실 예산 안이면 가능
    bad = f.validate_futures(order(qty=10), st(), EQ, TODAY)
    assert bad["verdict"] == "VETO" and bad["suggested_max_qty"] == 9

def test_requires_stop_target_and_direction():
    assert "손절 없는" in " ".join(f.validate_futures(order(stop_loss=0), st(), EQ, TODAY)["violations"])
    assert f.validate_futures(order(stop_loss=26500), st(), EQ, TODAY)["verdict"] == "VETO"      # 매수인데 손절이 위
    assert f.validate_futures(order(target=26450), st(), EQ, TODAY)["verdict"] == "VETO"         # 손익비 0.5
    assert f.validate_futures(order(target=0), st(), EQ, TODAY)["verdict"] == "VETO"

def test_margin_block_boundary():
    # MNQ 증거금 2,100. 자산 10,000 → 2계약 42% 통과, 3계약 63% 차단(손실 예산은 충분히 큰 손절폭 아님: 손절 20pt)
    eq = 10000.0
    o2 = order(qty=2, stop_loss=26390, target=26420)
    o3 = order(qty=3, stop_loss=26390, target=26420)
    assert f.validate_futures(o2, st(prev_equity=eq, peak_equity=eq), eq, TODAY)["verdict"] == "APPROVED"
    r = f.validate_futures(o3, st(prev_equity=eq, peak_equity=eq), eq, TODAY)
    assert r["verdict"] == "VETO" and any("증거금" in x for x in r["violations"])

def test_expiry_halt_mdd_and_existing_risk():
    assert f.validate_futures(order(expiry="2026-12-19"), st(), EQ, TODAY)["verdict"] == "VETO"
    assert f.validate_futures(order(expiry=None), st(), EQ, TODAY)["verdict"] == "VETO"
    assert f.validate_futures(order(), st(emergency_halt=True), EQ, TODAY)["verdict"] == "VETO"
    assert f.validate_futures(order(), st(peak_equity=EQ * 1.2), EQ, TODAY)["verdict"] == "VETO"   # MDD 16.7%
    held = [{"symbol": "MNQ", "qty": 8, "entry": 26400, "stop": 26300}]       # 이미 $2,400 위험 사용
    r = f.validate_futures(order(qty=2), st(futures=held), EQ, TODAY)
    assert r["verdict"] == "VETO" and r["suggested_max_qty"] == 1
    assert f.validate_futures(order(), st(prev_equity=EQ * 0.97), EQ, TODAY)["suggested_max_qty"] == 9   # 오늘 이익은 예산을 늘리지 않음
    r = f.validate_futures(order(), st(prev_equity=EQ * 1.03), EQ, TODAY)                                  # 오늘 이미 -2.9%: 예산 소진
    assert r["verdict"] == "VETO" and r["suggested_max_qty"] == 0

def test_sell_side_and_unknown_symbol_and_flatten():
    s = order(side="SELL", limit_price=26400, stop_loss=26500, target=26200)
    assert f.validate_futures(s, st(), EQ, TODAY)["verdict"] == "APPROVED"
    assert f.validate_futures(order(symbol="ES"), st(), EQ, TODAY)["verdict"] == "VETO"
    assert f.validate_futures(order(qty=1.5), st(), EQ, TODAY)["verdict"] == "VETO"
    assert f.flatten_needed([{"symbol": "MNQ", "qty": 40, "entry": 1, "stop": 1}], EQ)      # 84,000/100,000
