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

def test_loss_budget_caps_size_and_leverage_capped_at_3x():
    # MNQ 1계약 손절 100pt*$2*1.5=$300. 예산 2.8% of 100k = $2,800 → 최대 9계약
    assert f.max_contracts(EQ, 26400, 26300, "MNQ") == 9
    # 바뀐 기대: 예전엔 9계약(4.75배)도 APPROVED. 이제 총 명목 3배 상한 → 5계약(2.64배) 통과, 6계약(3.17배) VETO
    ok = f.validate_futures(order(qty=5), st(), EQ, TODAY)
    assert ok["verdict"] == "APPROVED" and ok["leverage_after"] == 2.64
    lev = f.validate_futures(order(qty=6), st(), EQ, TODAY)
    assert lev["verdict"] == "VETO" and lev["violations"] == [x for x in lev["violations"] if "레버리지" in x]
    assert lev["suggested_max_qty"] == 9                                    # 손실 예산은 아니고 레버리지로 막힘
    bad = f.validate_futures(order(qty=10), st(), EQ, TODAY)
    assert bad["verdict"] == "VETO" and bad["suggested_max_qty"] == 9


def test_leverage_counts_held_all_classes_and_any_side():
    # 보유 MGC 롱 5계약(4,000*10*5=$200k) + 신규 MNQ 매도 2계약($105.6k) = 3.06배 → VETO
    held = [{"symbol": "MGC", "side": "BUY", "qty": 5, "entry": 4000.0, "stop": 3990.0}]
    s = order(side="SELL", qty=2, stop_loss=26500, target=26200)
    r = f.validate_futures(s, st(futures=held), EQ, TODAY)
    assert r["verdict"] == "VETO" and any("레버리지" in x for x in r["violations"])
    assert f.validate_futures({**s, "qty": 1}, st(futures=held), EQ, TODAY)["verdict"] == "APPROVED"   # 2.53배
    assert f.MAX_FUTURES_LEVERAGE == 3.0


def test_bear_crash_caps_stock_plus_index_futures_buys():
    pos = {"SPY": {"qty": 30, "avg_price": 500.0}, "SGOV": {"qty": 500, "avg_price": 100.0}}   # 위험노출 $15k(SGOV 제외)
    base = st(positions=pos, last_prices={})
    # 상한 20% of 100k = $20k. $15k + MNQ 1계약 $52.8k → VETO
    r = f.validate_futures(order(), {**base, "regime": "BEAR_CRASH"}, EQ, TODAY)
    assert r["verdict"] == "VETO" and any("BEAR_CRASH" in x for x in r["violations"])
    assert f.validate_futures(order(), {**base, "regime": "BULL_TREND"}, EQ, TODAY)["verdict"] == "APPROVED"
    assert f.validate_futures(order(), base, EQ, TODAY)["verdict"] == "APPROVED"            # 키가 없는 단위 상태: 국면 검사 생략
    # 보유 지수선물 숏이 순명목을 줄이면 허용: 15k - 52.8k(MNQ 숏) + 30k(MES 매수) = -7.8k ≤ 20k
    short = [{"symbol": "MNQ", "side": "SELL", "qty": 1, "entry": 26400.0, "stop": 26500.0}]
    assert f.validate_futures(order(symbol="MES", limit_price=6000.0, stop_loss=5990.0, target=6020.0, qty=1),
                              {**base, "regime": "BEAR_CRASH", "futures": short}, EQ, TODAY)["verdict"] == "APPROVED"
    # 지수선물 매도(헤지)·금 매수는 이 검사 대상이 아님
    sell = order(side="SELL", stop_loss=26500, target=26200)
    assert f.validate_futures(sell, {**base, "regime": "BEAR_CRASH"}, EQ, TODAY)["verdict"] == "APPROVED"
    # market 을 넘기는 실제 경로: 국면을 읽을 수 없으면 BEAR_CRASH 로 본다
    for m in ({}, {"regime": None}, {"regime": "???"}, {"regime": "BEAR_CRASH"}):
        assert f.validate_futures(order(), base, EQ, TODAY, market=m)["verdict"] == "VETO", m
    assert f.validate_futures(order(), base, EQ, TODAY, market={"regime": "BULL_TREND"})["verdict"] == "APPROVED"

def test_requires_stop_target_and_direction():
    assert "손절 없는" in " ".join(f.validate_futures(order(stop_loss=0), st(), EQ, TODAY)["violations"])
    assert f.validate_futures(order(stop_loss=26500), st(), EQ, TODAY)["verdict"] == "VETO"      # 매수인데 손절이 위
    assert f.validate_futures(order(target=26450), st(), EQ, TODAY)["verdict"] == "VETO"         # 손익비 0.5
    assert f.validate_futures(order(target=0), st(), EQ, TODAY)["verdict"] == "VETO"

def test_margin_block_boundary():
    # MNQ 증거금 2,100. 자산 10,000 → 2계약 42% 통과, 3계약 63% 차단(손실 예산은 충분히 큰 손절폭 아님: 손절 20pt)
    # 바뀐 기대: 2계약은 예전 APPROVED 였으나 명목 $52.8k/자산 $10k = 5.28배 > 3배라 이제 레버리지로만 VETO(증거금 42% 는 통과)
    eq = 10000.0
    o2 = order(qty=2, stop_loss=26390, target=26420)
    o3 = order(qty=3, stop_loss=26390, target=26420)
    r2 = f.validate_futures(o2, st(prev_equity=eq, peak_equity=eq), eq, TODAY)
    assert r2["verdict"] == "VETO" and not any("증거금" in x for x in r2["violations"])
    assert all("레버리지" in x for x in r2["violations"]) and r2["margin_used_after_pct"] == 0.42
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
