import sys; sys.path.insert(0, "scripts")
from datetime import date
import pytest
import common
import futures_risk as fr
import futures_book as fb
import futures_report as frep
import broker_router as br

_REAL_LOAD_MARKET = fb.load_market      # conftest 가 테스트마다 바꾸기 전의 진짜 함수

TODAY = date(2026, 12, 15)
EQ = 100000.0


@pytest.fixture(autouse=True)
def paper(monkeypatch):
    monkeypatch.setenv("PAPER_TRADING", "True")


def st(**kw):
    s = {"emergency_halt": False, "futures": [], "prev_equity": EQ, "peak_equity": EQ}
    s.update(kw); return s


def order(**kw):
    o = {"symbol": "ES", "side": "BUY", "qty": 1, "limit_price": 6000.0, "stop_loss": 5999.0,
         "target": 6002.0, "expiry": "2027-03-19"}
    o.update(kw); return o


# ---------- 카탈로그 ----------
def test_catalog_14_contracts_specs():
    want = {"ES": 50, "MES": 5, "NQ": 20, "MNQ": 2, "YM": 5, "MYM": 0.5, "RTY": 50, "M2K": 5,
            "GC": 100, "MGC": 10, "CL": 1000, "MCL": 100, "ZB": 1000, "ZN": 1000}
    assert set(fr.CONTRACTS) == set(want)
    for s, m in want.items():
        c = fr.CONTRACTS[s]
        assert c["mult"] == m and c["margin_is_estimate"] and c["yahoo"] == f"{s}=F"
        assert c["tick"] > 0 and c["exchange"] and c["margin_init"] >= c["margin_maint"] > 0
        assert c["class"] in fr.CLASSES
    proxy = {s: c["etf_proxy"] for s, c in fr.CONTRACTS.items()}
    assert proxy["ES"] == "SPY" and proxy["MNQ"] == "QQQ" and proxy["MYM"] == "DIA" and proxy["M2K"] == "IWM"
    assert proxy["GC"] == "GLD" and proxy["MCL"] == "USO" and proxy["ZB"] == "TLT" and proxy["ZN"] == "IEF"
    assert fr.CONTRACTS["MNQ"]["margin_init"] == 2100.0                 # 기존 값 유지
    assert fb.FEE_PER_CONTRACT["MNQ"] == 0.5 and fb.FEE_PER_CONTRACT["NQ"] == 2.5
    assert fb.SLIPPAGE_PTS["MNQ"] == 1.0 and fb.YAHOO["CL"] == "CL=F"


# ---------- 만기 주기 ----------
def test_last_safe_day_per_product():
    assert fr.last_safe_day("ES", 2027, 3) == date(2027, 3, 18)          # 셋째 금요일 3/19 - 휴장 여유 1
    assert fr.last_safe_day("CL", 2027, 2) == date(2027, 1, 19)          # 1/25(월) 3영업일 전 1/20 - 1
    assert fr.last_safe_day("MCL", 2027, 2) == date(2027, 1, 18)
    assert fr.last_safe_day("GC", 2027, 2) == date(2027, 1, 26)          # 최초 통지일 1/29 2영업일 전 - 1
    assert fr.last_safe_day("ZN", 2027, 3) == date(2027, 2, 23)


def test_cycle_mismatch_and_conservative_expiry():
    assert fr.validate_futures(order(expiry="2027-01-15"), st(), EQ, TODAY)["verdict"] == "VETO"     # 주가지수 1월물 없음
    g = order(symbol="MGC", limit_price=4000.0, stop_loss=3999.0, target=4002.0, expiry="2027-03-29")
    assert any("주기" in x for x in fr.validate_futures(g, st(), EQ, TODAY)["violations"])          # 금 3월물 없음
    assert fr.validate_futures({**g, "expiry": "2027-04-28"}, st(), EQ, TODAY)["verdict"] == "APPROVED"
    # 국채: 최종거래일이 멀어도 인도월 직전(최초 통지일 전)에 막힌다
    zn = order(symbol="ZN", limit_price=110.0, stop_loss=109.9, target=110.2, expiry="2027-03-19")
    assert fr.validate_futures(zn, st(), EQ, date(2027, 2, 18))["verdict"] == "VETO"
    assert fr.validate_futures(order(), st(), EQ, date(2027, 2, 18))["verdict"] == "APPROVED"
    # 원유: 계약월이 없으면 더 이른 해석을 쓴다
    cl = order(symbol="MCL", limit_price=70.0, stop_loss=69.5, target=71.0, expiry="2027-01-20")
    assert fr.validate_futures(cl, st(), EQ, TODAY)["verdict"] == "VETO"
    assert fr.validate_futures({**cl, "contract_month": "2027-02"}, st(), EQ, TODAY)["verdict"] == "APPROVED"
    assert fr.validate_futures({**cl, "contract_month": "2027-13"}, st(), EQ, TODAY)["verdict"] == "VETO"


# ---------- 불변 규칙 ----------
def test_sizing_by_loss_budget_per_class():
    assert fr.max_contracts(EQ, 4000, 3990, "GC") == 1                    # 10*100*1.5=1500, 예산 2800
    assert fr.max_contracts(EQ, 4000, 3990, "MGC") == 18
    assert fr.max_contracts(EQ, 70, 69, "CL") == 1
    r = fr.validate_futures(order(symbol="GC", limit_price=4000.0, stop_loss=3990.0, target=4020.0,
                                  expiry="2027-02-24", qty=2), st(), EQ, TODAY)
    assert r["verdict"] == "VETO" and r["suggested_max_qty"] == 1


def test_paper_false_halt_mdd_margin_block_and_flatten(monkeypatch):
    eq = 40000.0
    r = fr.validate_futures(order(), st(prev_equity=eq, peak_equity=eq), eq, TODAY)          # ES 27,500/40,000
    assert r["verdict"] == "VETO" and any("증거금" in x for x in r["violations"])
    assert fr.validate_futures(order(), st(emergency_halt=True), EQ, TODAY)["verdict"] == "VETO"
    assert fr.validate_futures(order(), st(peak_equity=EQ * 1.2), EQ, TODAY)["verdict"] == "VETO"
    assert fr.flatten_needed([{"symbol": "GC", "qty": 4, "entry": 1, "stop": 1}], EQ)        # 88%
    assert not fr.flatten_needed([{"symbol": "GC", "qty": 3, "entry": 1, "stop": 1}], EQ)    # 66%
    monkeypatch.setenv("PAPER_TRADING", "False")
    assert fr.validate_futures(order(), st(), EQ, TODAY)["verdict"] == "VETO"
    s = common.default_state(EQ)
    assert fb.open_position(s, order(), TODAY)["status"] == "REJECTED" and not s.get("futures")


def test_guard_cycle_flattens_rates_before_delivery():
    s = common.default_state(EQ)
    assert fb.open_position(s, order(symbol="ZN", limit_price=110.0, stop_loss=109.9, target=110.2,
                                     expiry="2027-03-19"), TODAY)["status"] == "FILLED"
    assert fb.guard_cycle(s, {"ZN": 110.0}, None, 0.025, date(2027, 2, 19)) == []           # 실효 2/23 까지 2영업일
    r = fb.guard_cycle(s, {"ZN": 110.0}, None, 0.025, date(2027, 2, 22))
    assert r and "만기" in r[0]["reason"] and not s["futures"]


# ---------- 노출·보고 ----------
def test_exposure_by_class_and_report():
    s = common.default_state(EQ)
    assert fb.open_position(s, order(symbol="MES"), TODAY)["status"] == "FILLED"
    held = s["futures"][0]
    wider = order(symbol="MES", stop_loss=held["stop"] - 10)
    assert any("넓음" in x for x in fr.validate_futures(wider, s, EQ, TODAY)["violations"])
    assert fb.open_position(s, order(symbol="MGC", limit_price=4000.0, stop_loss=3999.0, target=4002.0,
                                     expiry="2027-04-28"), TODAY)["status"] == "FILLED"
    ex = fb.status(s)["exposure_by_class"]
    assert set(ex) == {"equity_index", "metals", "energy", "rates"}
    assert ex["equity_index"] == pytest.approx(6000 * 5) and ex["metals"] == pytest.approx(40000)
    assert ex["energy"] == 0 and ex["rates"] == 0
    m = frep.message(s)
    assert "자산군별" in m and "주가지수 $30,000" in m and "금속 $40,000" in m


def test_real_path_reads_regime_from_market_meta_and_closing_never_blocked(monkeypatch):
    import risk_calculator
    monkeypatch.setattr(risk_calculator, "load_market_meta", lambda: {"regime": "BULL_TREND", "prices": {}})
    monkeypatch.setattr(fb, "load_market", _REAL_LOAD_MARKET)
    assert fb.load_market() == {"regime": "BULL_TREND", "prices": {}}           # 주식 커널과 같은 파일 경로
    mes = order(symbol="MES")                                                     # 명목 $30k > BEAR 상한 $20k
    s = common.default_state(EQ)
    r = fb.open_position(s, mes, TODAY, market={"regime": "BEAR_CRASH"})
    assert r["status"] == "REJECTED" and any("BEAR_CRASH" in x for x in r["log"])
    assert fb.open_position(s, mes, TODAY, market={})["status"] == "REJECTED"     # 국면을 못 읽으면 BEAR_CRASH
    assert fb.open_position(s, mes, TODAY, market={"regime": "BULL_TREND"})["status"] == "FILLED"
    assert fb.close_position(s, "MES", 6000.0)["status"] == "FILLED" and not s["futures"]   # 청산은 검증 없이 허용
    # CLI 는 market_meta 를 읽어 넘긴다
    saved = []
    monkeypatch.setattr(common, "load_state", lambda *a, **k: common.default_state(EQ))
    monkeypatch.setattr(common, "save_state", lambda st, *a, **k: saved.append(st))
    argv = ["open", "MES", "BUY", "1", "--price", "6000", "--stop", "5999", "--target", "6002", "--expiry", "2028-03-17"]
    monkeypatch.setattr(fb, "load_market", lambda: {"regime": "BEAR_CRASH"})
    assert fb.main(argv) == 1 and saved == []
    monkeypatch.setattr(fb, "load_market", lambda: {"regime": "BULL_TREND"})
    assert fb.main(argv) == 0 and saved and saved[0]["futures"][0]["symbol"] == "MES"


# ---------- 브로커 라우터 ----------
@pytest.fixture
def no_toss(monkeypatch):
    import toss_api_client

    class Boom:
        def __init__(self, *a, **k):
            raise AssertionError("TossClient 가 만들어지면 안 됨")
    monkeypatch.setattr(toss_api_client, "TossClient", Boom)


def test_asset_class_detection():
    assert br.future_root("MNQH27") == "MNQ" and br.future_root("ES=F") == "ES" and br.future_root("M2KZ26") == "M2K"
    assert br.future_root("AAPL") is None
    assert br.asset_class_of({"symbol": "CL"}) == br.ASSET_FUTURE                     # 모호하면 선물로(보수적)
    assert br.asset_class_of({"ticker": "CL", "asset_class": "US_EQUITY"}) == br.ASSET_EQUITY
    assert br.asset_class_of({"ticker": "AAPL"}) == br.ASSET_EQUITY
    with pytest.raises(br.BrokerUnsupportedAssetError):
        br.asset_class_of({"ticker": "CL", "asset_class": "US_EQUITY", "expiry": "2027-01-20"})
    for bad in ("ES=F", "NG=F", "MNQH27"):
        with pytest.raises(br.BrokerUnsupportedAssetError):
            br.asset_class_of({"ticker": bad, "asset_class": "US_EQUITY"})
    with pytest.raises(br.BrokerUnsupportedAssetError):
        br.asset_class_of({"ticker": "BTC", "asset_class": "CRYPTO"})


def test_cme_future_never_reaches_toss(no_toss):
    fut = order(symbol="MNQ", limit_price=26400.0, stop_loss=26300.0, target=26600.0)
    ad = br.route(fut)
    assert isinstance(ad, br.FuturesBrokerAdapter) and ad.backend == "paper"
    with pytest.raises(br.BrokerUnsupportedAssetError):
        br.route({**fut, "broker": "toss"})
    with pytest.raises(br.BrokerUnsupportedAssetError):
        br.EquityBrokerAdapter().accept(fut)
    with pytest.raises(br.BrokerUnsupportedAssetError):
        br.EquityBrokerAdapter().accept({"ticker": "ESH27", "asset_class": "FUTURE"})
    eq = br.route({"ticker": "AAPL", "side": "BUY", "qty": 1})
    assert isinstance(eq, br.EquityBrokerAdapter) and eq.accept({"ticker": "AAPL"})["sent"] is False
    with pytest.raises(br.BrokerUnsupportedAssetError):
        br.route({"ticker": "AAPL", "broker": "kis"})
    s = br.status()
    assert set(s) == {"equities", "futures"} and s["equities"]["futures_supported"] is False
    assert s["futures"]["paper_only"] is True


def test_execute_order_rejects_cme_futures_at_entry(no_toss, monkeypatch, tmp_path):
    import execute_order as eo
    monkeypatch.setattr(eo, "load_env", lambda: None)                              # 실제 .env 를 읽지 않는다

    def no_state(*a, **k):
        raise AssertionError("선물 주문은 장부를 열기 전에 거부돼야 함")
    base = {"side": "BUY", "qty": 1, "limit_price": 100.0, "stop_loss": 95.0, "target": 110.0}
    futs = [{**base, "symbol": "MNQ", "expiry": "2027-03-19"},                     # 선물 장부 모양(symbol)
            {**base, "ticker": "ES=F"}, {**base, "ticker": "MNQH27"},
            {**base, "ticker": "ES", "asset_class": "CME_FUTURE"},
            {**base, "ticker": "CL", "expiry": "2027-01-20"},
            {**base, "ticker": "CL", "asset_class": "US_EQUITY", "contract_month": "2027-02"}]
    real_load_state = eo.load_state
    monkeypatch.setattr(eo, "load_state", no_state)
    for f in futs:
        out = eo.run({"orders": [{**base, "ticker": "AAPL"}, f]}, market={"regime": "BULL_TREND", "prices": {}})
        assert out["executed"] is False and out["results"] == [] and out["verdict"]["guard"] == "broker", f
        assert len(out["verdict"]["violations"]) == 1
    # 주식·ETF(선물 상품 기호와 같은 실제 종목 포함)는 막지 않는다
    eqs = [{**base, "ticker": t} for t in ("CL", "ES", "GC", "ZN", "AAPL", "BRK-B")]
    eqs += [{**base, "ticker": "GLD", "asset_class": "US_ETF"}, {**base, "ticker": "CL", "asset_class": "US_EQUITY"}]
    assert eo.broker_violations(eqs) == []
    monkeypatch.setattr(eo, "load_state", real_load_state)
    out = eo.run({"orders": [{**base, "ticker": "CL", "limit_price": 80.0, "stop_loss": 76.0, "target": 88.0}]},
                 state_path=tmp_path / "st.json", market={"regime": "BULL_TREND", "prices": {"CL": 80.0}, "earnings": {}})
    assert out["verdict"].get("guard") != "broker"
    assert not any("선물" in v for v in out["verdict"]["violations"])


def test_kis_ibkr_stubs_refuse_and_paper_fills(no_toss, monkeypatch):
    fut = order(symbol="MNQ", limit_price=26400.0, stop_loss=26300.0, target=26600.0)
    for b in ("kis", "ibkr"):
        s = common.default_state(EQ)
        r = br.route({**fut, "broker": b}).submit(s, fut, TODAY)
        assert r["status"] == "REJECTED" and not s.get("futures") and s["cash_usd"] == EQ
        assert br.FuturesBrokerAdapter(b).status()["can_send"] is False
    with pytest.raises(br.BrokerUnsupportedAssetError):
        br.FuturesBrokerAdapter("schwab")
    s = common.default_state(EQ)
    assert br.route(fut).submit(s, {**fut, "symbol": "MNQH27"}, TODAY)["status"] == "FILLED"
    assert s["futures"][0]["symbol"] == "MNQ"
    monkeypatch.setenv("PAPER_TRADING", "False")
    s = common.default_state(EQ)
    assert br.route(fut).submit(s, fut, TODAY)["status"] == "REJECTED" and not s.get("futures")


def test_etf_proxy_is_unsent_proposal_that_risk_calculator_judges(no_toss):
    fut = order(symbol="MNQ", limit_price=26400.0, stop_loss=26300.0, target=26600.0)
    p = br.translate_future_to_toss_etf_proxy(fut, 600.0)
    o = p["orders"][0]
    assert p["sent"] is False and p["requires_validation"] and not p["validated"]
    assert o["ticker"] == "QQQ" and o["side"] == "BUY" and o["qty"] == 88                 # 52,800 / 600
    assert o["stop_loss"] == pytest.approx(600 * 26300 / 26400, abs=0.01) and o["target"] > 600
    with pytest.raises(br.BrokerUnsupportedAssetError):
        br.translate_future_to_toss_etf_proxy({**fut, "side": "SELL"}, 600.0)
    with pytest.raises(br.BrokerUnsupportedAssetError):
        br.translate_future_to_toss_etf_proxy({"ticker": "AAPL", "side": "BUY", "qty": 1, "limit_price": 1}, 1.0)
    with pytest.raises(ValueError):
        br.translate_future_to_toss_etf_proxy(fut, 0)
    import risk_calculator
    r = risk_calculator.validate_orders(p, common.default_state(10000.0), {"regime": "BULL", "prices": {"QQQ": 600.0}}, TODAY)
    assert r["verdict"] == "VETO" and any("현금 부족" in x for x in r["violations"])
