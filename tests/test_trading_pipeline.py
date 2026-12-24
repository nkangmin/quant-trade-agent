import io
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import common  # noqa: E402
import execute_order  # noqa: E402
import fetch_market_data as fmd  # noqa: E402
import guard_hook  # noqa: E402
import risk_calculator as rc  # noqa: E402
import safety  # noqa: E402
import send_telegram as st  # noqa: E402
import telegram_bot_listener as tbl  # noqa: E402
from toss_api_client import TossApiError, TossClient, parse_decimal  # noqa: E402


# ---------- 가짜 HTTP ----------
class Resp:
    def __init__(self, status=200, payload=None):
        self.status_code, self._p = status, payload if payload is not None else {}
        self.content = b"x"
        self.text = str(payload)

    def json(self):
        return self._p


class FakeSession:
    def __init__(self, token_status=200, routes=None):
        self.calls, self.token_status, self.routes = [], token_status, routes or {}

    def post(self, url, data=None, timeout=None):
        self.calls.append(("POST", url, data, None))
        if self.token_status != 200:
            return Resp(self.token_status, {"error": "x"})
        return Resp(200, {"access_token": "TOK", "token_type": "Bearer", "expires_in": 86400})

    def request(self, method, url, params=None, json=None, headers=None, timeout=None):
        self.calls.append((method, url, params, headers))
        for suffix, payload in self.routes.items():
            if url.endswith(suffix):
                return Resp(200, payload)
        return Resp(404, {})


def make_client(tmp_path, routes=None, token_status=200):
    sess = FakeSession(token_status, routes)
    c = TossClient("cid", "sec", "https://x.test", session=sess, cache_path=tmp_path / "tok.json",
                   sleep=lambda s: None)
    return c, sess


# ① 토스 API 문자열 파싱 & accountSeq 헤더 주입
def test_string_parsing_and_account_header(tmp_path):
    routes = {
        "/api/v1/accounts": {"result": [{"accountNo": "123-45", "accountSeq": 777, "accountType": "BROKERAGE"}]},
        "/api/v1/buying-power": {"result": {"currency": "USD", "cashBuyingPower": "1,234.50"}},
        "/api/v1/holdings": {"result": {"items": [
            {"symbol": "NVDA", "name": "NVIDIA", "marketCountry": "US", "quantity": "10",
             "averagePurchasePrice": "142.50", "lastPrice": "150.25", "currency": "USD",
             "marketValue": {"amount": "1502.50"}, "profitLoss": {"amount": "77.50", "rate": "0.0544"}},
            {"symbol": "005930", "marketCountry": "KR", "quantity": "1"}]}},
    }
    c, sess = make_client(tmp_path, routes)
    assert c.get_usd_buying_power() == Decimal("1234.50")
    acct_call = [x for x in sess.calls if x[1].endswith("/accounts")][0]
    bp_call = [x for x in sess.calls if x[1].endswith("/buying-power")][0]
    assert "X-Tossinvest-Account" not in acct_call[3]
    assert bp_call[3]["X-Tossinvest-Account"] == "777"          # 정수 accountSeq 문자열화 주입
    assert bp_call[3]["Authorization"] == "Bearer TOK"
    assert bp_call[2] == {"currency": "USD"}
    h = c.get_holdings()
    assert len(h) == 1 and h[0]["symbol"] == "NVDA"             # 국내 종목 제외
    assert h[0]["avg_price"] == Decimal("142.50") and h[0]["pnl_rate"] == Decimal("0.0544")
    assert parse_decimal("1,000.5") == Decimal("1000.5") and parse_decimal(None) == Decimal("0")


def test_token_cached_and_403_message(tmp_path):
    c, sess = make_client(tmp_path)
    c.get_token()
    c2 = TossClient("cid", "sec", "https://x.test", session=sess, cache_path=tmp_path / "tok.json", sleep=lambda s: None)
    assert c2.get_token() == "TOK"
    assert sum(1 for x in sess.calls if x[1].endswith("/oauth2/token")) == 1  # 재발급 없이 캐시 사용
    bad, _ = make_client(tmp_path / "other", token_status=403)
    with pytest.raises(TossApiError) as e:
        bad.get_token()
    assert "허용 IP" in str(e.value)


# ② BEAR_CRASH 국면 강제 비중 제한 VETO
def _state(cash=10_000.0, positions=None):
    s = common.default_state(cash)
    s["positions"] = positions or {}
    return s


def test_regime_classification():
    assert fmd.classify_regime(400, 410, 450, 50, 20) == "BEAR_CRASH"      # QQQ < 200일선
    assert fmd.classify_regime(500, 490, 450, 50, 29) == "BEAR_CRASH"      # VIX >= 28
    assert fmd.classify_regime(500, 490, 450, 75, 15) == "OVERHEATED"
    assert fmd.classify_regime(500, 490, 450, 55, 15) == "BULL_TREND"
    assert fmd.classify_regime(500, 490, 450, 55, 22) == "SIDEWAYS"


def test_bear_crash_veto(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)   # 실제 ANIP 버스·시세 기록에 결과가 좌우되지 않게
    order = {"ticker": "NVDA", "side": "BUY", "qty": 15, "limit_price": 180.0, "stop_loss": 165.0, "target": 210.0}
    market = {"regime": "BEAR_CRASH", "prices": {"NVDA": 180.0}, "earnings": {}}
    v = rc.validate_orders({"orders": [order]}, _state(), market, today=date(2026, 11, 25))
    assert v["verdict"] == "VETO" and v["regime_cap"] == 0.20
    assert any("상한" in x for x in v["violations"])
    # 한도 내(15%·20% 이하) 소량은 승인
    ok = {**order, "qty": 8}  # $1,440 = 14.4%
    assert rc.validate_orders({"orders": [ok]}, _state(), market, today=date(2026, 11, 25))["verdict"] == "APPROVED"
    # 같은 큰 주문이 BULL_TREND 에서도 단일종목 20% 규칙으로 막힘 / 12주(21.6%)
    bull = {"regime": "BULL_TREND", "prices": {"NVDA": 180.0}, "earnings": {}}
    big = {**order, "qty": 12}
    assert rc.validate_orders({"orders": [big]}, _state(), bull, today=date(2026, 11, 25))["verdict"] == "VETO"


def test_caps_table_and_deleverage():
    assert common.REGIME_CAPS == {"BULL_TREND": 0.8, "OVERHEATED": 0.5, "SIDEWAYS": 0.6, "BEAR_CRASH": 0.2}
    s = _state(2000.0, {"NVDA": {"qty": 20, "avg_price": 180.0}, "QQQ": {"qty": 10, "avg_price": 500.0}})
    plan = rc.deleverage_plan(s, {"regime": "BEAR_CRASH", "prices": {"NVDA": 180.0, "QQQ": 500.0}})
    assert plan and plan[0]["side"] == "SELL"


def test_halt_and_stoploss_and_mdd():
    market = {"regime": "BULL_TREND", "prices": {"NVDA": 180.0}, "earnings": {}}
    s = _state()
    s["emergency_halt"] = True
    o = {"ticker": "NVDA", "side": "BUY", "qty": 5, "limit_price": 180.0, "stop_loss": 165.0}
    assert rc.validate_orders({"orders": [o]}, s, market)["verdict"] == "VETO"
    s2 = _state()
    nostop = {**o, "stop_loss": None}
    assert any("손절" in x for x in rc.validate_orders({"orders": [nostop]}, s2, market)["violations"])
    s3 = _state(8000.0)
    s3["peak_equity"] = 10_000.0
    assert any("MDD" in x for x in rc.validate_orders({"orders": [o]}, s3, market)["violations"])


def test_position_size():
    q = rc.position_size(10_000, 180, 0.07)   # 위험 1% = $100, 손절폭 $12.6 → 7주 (비중 한도 11주)
    assert q == 7
    assert rc.position_size(10_000, 0, 0.07) == 0


# ③ 실적 D-2 매수 차단
def test_earnings_blackout_d2():
    today = date(2026, 11, 25)  # 수
    assert rc.business_days_until(date(2026, 11, 27), today) == 1   # 11-26 추수감사절 휴장
    assert rc.business_days_until(date(2026, 12, 1), today) == 3
    assert rc.is_earnings_blackout("2026-11-27", today) is True     # D-2
    assert rc.is_earnings_blackout("2026-11-25", today) is True     # D-Day
    assert rc.is_earnings_blackout("2026-12-01", today) is False    # D-3
    market = {"regime": "BULL_TREND", "prices": {"AAPL": 200.0}, "earnings": {"AAPL": "2026-11-27"}}
    o = {"ticker": "AAPL", "side": "BUY", "qty": 3, "limit_price": 200.0, "stop_loss": 185.0}
    v = rc.validate_orders({"orders": [o]}, _state(), market, today=today)
    assert v["verdict"] == "VETO" and any("블랙아웃" in x for x in v["violations"])
    # 매도는 블랙아웃과 무관
    s = _state(0.0, {"AAPL": {"qty": 5, "avg_price": 190.0}})
    sell = {"ticker": "AAPL", "side": "SELL", "qty": 5, "limit_price": 200.0}
    assert rc.validate_orders({"orders": [sell]}, s, market, today=today)["verdict"] == "APPROVED"


# ④ 텔레그램 PB 리포트 포맷 & 분할
def test_report_sections_and_split():
    state, market, verdict, rationale, lesson = st.demo_scenario()
    text = st.build_report(state, market, verdict, rationale, lesson)
    for sec in ("■ 위험 통제", "■ 계좌 총괄", "■ 시장 국면", "■ 금일 체결", "■ 보유 현황", "■ 다음 조치"):
        assert sec in text
    assert "[체결] 매수 NVDA" in text and "[체결] 매도 TSLA" in text and "AAPL" in text
    assert "주인님" in text and "페르소나" not in text and "Opus" not in text
    assert "QQQ 대비 초과수익" in text and "APPROVED" in text and lesson in text

    paras = [f"문단{i} " + "가" * 900 for i in range(12)]
    long = "\n\n".join(paras)
    parts = st.split_message(long)
    assert len(parts) > 1 and all(len(p) <= st.TG_LIMIT for p in parts)
    assert "\n\n".join(parts) == long                                # 문단이 깨지지 않음
    giant = "x" * 9000                                                # 한 줄이 한도 초과여도 분할
    gp = st.split_message(giant)
    assert all(len(p) <= st.TG_LIMIT for p in gp) and "".join(gp) == giant


def test_send_telegram_chunks():
    sent = []

    class S:
        def post(self, url, data=None, timeout=None):
            sent.append(data["text"])
            return Resp(200, {})

    n = st.send_telegram("\n\n".join(["가" * 3000] * 3), "t", "c", session=S())
    assert n == 3 and all(len(m) <= st.TG_LIMIT for m in sent) and sent[0].startswith("(1/3)")


# ---------- 미체결 정정/취소 ----------
class FakeBroker:
    def __init__(self, statuses):
        self.statuses, self.log = list(statuses), []

    def place_order(self, *a, **k):
        self.log.append("place")
        return {"orderId": "O1"}

    def get_order(self, oid):
        s = self.statuses.pop(0)
        px = s[2] if len(s) > 2 else "100"
        return {"orderId": oid, "status": s[0], "execution": {"filledQuantity": s[1], "averageFilledPrice": px}}

    def get_best_quotes(self, sym):
        return Decimal("99.9"), Decimal("100.1")

    def modify_order(self, oid, price):
        self.log.append(f"modify@{price}")
        return {"orderId": "O2"}

    def cancel_order(self, oid):
        self.log.append(f"cancel:{oid}")
        return {"orderId": "C1"}


ORDER = {"ticker": "NVDA", "side": "BUY", "qty": 10, "limit_price": 100.0}


def test_reconcile_filled_first():
    b, waits = FakeBroker([("FILLED", "10")]), []
    r = execute_order.execute_with_reconciliation(b, ORDER, sleep=waits.append)
    assert r["status"] == "FILLED" and waits == [180] and b.log == ["place"]


def test_reconcile_modify_then_cancel():
    b, waits = FakeBroker([("PENDING", "0"), ("REPLACED", "0"), ("PENDING", "0"), ("CANCELED", "0")]), []
    r = execute_order.execute_with_reconciliation(b, ORDER, sleep=waits.append)
    assert waits == [180, 120]
    assert b.log == ["place", "modify@100.1", "cancel:O2"] and r["status"] == "CANCELED"


def test_reconcile_modify_fills():
    b = FakeBroker([("PARTIAL_FILLED", "3"), ("REPLACED", "3"), ("FILLED", "7")])
    r = execute_order.execute_with_reconciliation(b, ORDER, sleep=lambda s: None)
    assert r["status"] == "FILLED" and "cancel" not in " ".join(b.log)


def test_reconcile_keeps_fill_that_lands_before_cancel():
    b = FakeBroker([("PENDING", "0"), ("REPLACED", "0"), ("PENDING", "0"), ("CANCELED", "2")])
    r = execute_order.execute_with_reconciliation(b, ORDER, sleep=lambda s: None)
    assert r["status"] == "PARTIAL_CANCELED" and r["filled_qty"] == 2


def test_reconcile_keeps_original_fill_that_lands_before_modify():
    b = FakeBroker([("PARTIAL_FILLED", "1"), ("REPLACED", "2"), ("FILLED", "8")])
    r = execute_order.execute_with_reconciliation(b, ORDER, sleep=lambda s: None)
    assert r["filled_qty"] == 10


def test_reconcile_malformed_place_response_is_unknown():
    b = FakeBroker([])
    b.place_order = lambda *a, **k: {}
    r = execute_order.execute_with_reconciliation(b, ORDER, sleep=lambda s: None)
    assert r["status"] == "UNKNOWN"


def test_reconcile_unconfirmed_cancel_is_unknown():
    b = FakeBroker([("PENDING", "0"), ("REPLACED", "0"), ("PENDING", "0"), ("PENDING_CANCEL", "0")])
    assert execute_order.execute_with_reconciliation(b, ORDER, sleep=lambda s: None)["status"] == "UNKNOWN"


# ---------- 모의 집행 / 킬스위치 ----------
@pytest.fixture
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(execute_order.session, "DATA", tmp_path)
    monkeypatch.setenv("PAPER_TRADING", "True")
    monkeypatch.setattr(execute_order.engine, "violations", lambda *a, **k: [])   # 신호 필터는 test_engines 에서
    return tmp_path


def test_paper_run_and_veto_blocks(tmp_data):
    market = {"regime": "BULL_TREND", "prices": {"NVDA": 180.0}, "earnings": {}}
    good = {"orders": [{"ticker": "NVDA", "side": "BUY", "qty": 5, "limit_price": 180.0, "stop_loss": 175.0, "target": 195.0}]}
    out = execute_order.run(good, market=market)
    assert out["executed"] and out["mode"] == "PAPER"
    s = common.load_state()
    assert s["positions"]["NVDA"]["qty"] == 5 and abs(s["cash_usd"] - 9100.0) < 1e-6
    bad = {"orders": [{"ticker": "NVDA", "side": "BUY", "qty": 5, "limit_price": 180.0}]}  # 손절 없음
    assert execute_order.run(bad, market=market)["executed"] is False
    # --live 인데 PAPER_TRADING=True 면 거부
    assert "error" in execute_order.run(good, live=True, market=market)


def test_buy_vetoed_after_breaker_day(tmp_data, monkeypatch):
    monkeypatch.setattr(execute_order.session, "halted_today", lambda now=None: True)
    market = {"regime": "BULL_TREND", "prices": {"NVDA": 180.0}, "earnings": {}}
    order = {"orders": [{"ticker": "NVDA", "side": "BUY", "qty": 5, "limit_price": 180.0, "stop_loss": 175.0, "target": 195.0}]}
    out = execute_order.run(order, market=market)
    assert not out["executed"] and any("차단기" in v for v in out["verdict"]["violations"])


def test_panic_sell_and_resume(tmp_data):
    s = common.default_state(1000.0)
    s["positions"] = {"NVDA": {"qty": 5, "avg_price": 100.0}}
    s["last_prices"] = {"NVDA": 110.0}
    common.save_state(s)
    msg = tbl.handle_command("/panic_sell")
    assert "EMERGENCY_HALT" in msg
    s2 = common.load_state()
    assert s2["emergency_halt"] and not s2["positions"] and abs(s2["cash_usd"] - 1550.0) < 1e-6
    # 정지 중에는 어떤 주문도 VETO
    market = {"regime": "BULL_TREND", "prices": {"NVDA": 110.0}, "earnings": {}}
    o = {"orders": [{"ticker": "NVDA", "side": "BUY", "qty": 1, "limit_price": 110.0, "stop_loss": 100.0}]}
    assert rc.validate_orders(o, s2, market)["verdict"] == "VETO"
    assert "해제" in tbl.handle_command("/resume") and not common.load_state()["emergency_halt"]
    status = tbl.handle_command("/status")
    assert "NAV" in status and "주인님" in status and "활성 편성" in status


def test_lessons_keep_20(tmp_path):
    p = tmp_path / "l.json"
    for i in range(25):
        common.add_lesson(f"교훈{i}", "FAIL", path=p)
    items = common.load_json(p, [])
    assert len(items) == 20 and items[-1]["lesson"] == "교훈24"


def test_market_md_under_3000():
    data = fmd._synthetic()
    md, meta = fmd.build(data, today=date.today())
    assert len(md) <= 3000 and md.startswith("REGIME:") and meta["regime"] in common.REGIME_CAPS


# =====================  업그레이드 기능 테스트  =====================
# ① 실전 계좌 동기화
class LiveBroker(FakeBroker):
    def __init__(self, cash, holdings, statuses=()):
        super().__init__(statuses)
        self.cash, self.holdings = cash, holdings

    def get_usd_buying_power(self):
        return Decimal(str(self.cash))

    def get_holdings(self):
        return self.holdings


def _holding(sym, q, avg, last):
    return {"symbol": sym, "name": sym, "quantity": Decimal(q), "avg_price": Decimal(avg),
            "last_price": Decimal(last), "market_value": Decimal("0"), "pnl": Decimal("0"), "pnl_rate": Decimal("0")}


def test_sync_live_state_overwrites_and_keeps_stop():
    st_ = _state(10_000.0, {"NVDA": {"qty": 99, "avg_price": 1.0, "stop_loss": 170.0}, "GHOST": {"qty": 1, "avg_price": 1.0}})
    b = LiveBroker("1234.50", [_holding("NVDA", "5", "180.00", "185.5"), _holding("AAPL", "2", "200", "201")])
    execute_order.sync_live_state(b, st_, 0)
    assert st_["cash_usd"] == 1234.5
    assert set(st_["positions"]) == {"NVDA", "AAPL"}                      # 유령 종목 제거
    assert st_["positions"]["NVDA"]["qty"] == 5 and st_["positions"]["NVDA"]["stop_loss"] == 170.0
    assert st_["last_prices"]["NVDA"] == 185.5


NY = ZoneInfo("America/New_York")
OPEN_NOW = datetime(2026, 12, 2, 11, 0, tzinfo=NY)      # 수요일 정규장
CLOSED_NOW = datetime(2026, 11, 26, 11, 0, tzinfo=NY)   # 추수감사절


def live_env(monkeypatch, cap="5000"):
    monkeypatch.setenv("PAPER_TRADING", "False")
    monkeypatch.setenv("LIVE_MAX_CAPITAL_USD", cap)
    for k in ("LIVE_MAX_ORDER_USD", "LIVE_MAX_ORDERS_PER_DAY", "LIVE_DAILY_LOSS_LIMIT_PCT"):
        monkeypatch.delenv(k, raising=False)


def test_live_run_syncs_before_validation(tmp_data, monkeypatch):
    live_env(monkeypatch)
    common.save_state(common.default_state(10_000.0))                    # 장부엔 $10,000 이 있다고 가정
    market = {"date": "2026-12-02", "regime": "BULL_TREND", "prices": {"NVDA": 180.0}, "earnings": {}}
    prop = {"orders": [{"ticker": "NVDA", "side": "BUY", "qty": 4, "limit_price": 180.0, "stop_loss": 175.0, "target": 195.0}]}
    poor = LiveBroker("100.00", [])                                       # 실계좌는 $100 → 현금 부족 VETO
    out = execute_order.run(prop, live=True, client=poor, sleep=lambda s: None, market=market, now=OPEN_NOW)
    assert out["executed"] is False and any("현금 부족" in v for v in out["verdict"]["violations"])
    assert poor.log == []                                                 # 주문 전송 없음
    assert common.load_state()["cash_usd"] == 100.0                       # 장부가 실계좌로 덮어써짐
    common.save_state(common.default_state(5_000.0))                      # (peak_equity 도 실계좌 기준으로 초기화)
    rich = LiveBroker("5000.00", [], statuses=[("FILLED", "4", "180")])
    out2 = execute_order.run(prop, live=True, client=rich, sleep=lambda s: None, market=market, now=OPEN_NOW)
    assert out2["executed"] and out2["mode"] == "LIVE" and rich.log == ["place"]
    assert common.load_state()["positions"]["NVDA"]["stop_loss"] == 175.0  # ③ 손절가 저장


def test_live_sync_failure_blocks_orders(tmp_data, monkeypatch):
    live_env(monkeypatch)

    class Down(LiveBroker):
        def get_usd_buying_power(self):
            raise TossApiError(403, "허용 IP")

    prop = {"orders": [{"ticker": "NVDA", "side": "BUY", "qty": 1, "limit_price": 180.0, "stop_loss": 165.0}]}
    out = execute_order.run(prop, live=True, client=Down(0, []), sleep=lambda s: None,
                            market={"regime": "BULL_TREND", "prices": {"NVDA": 180.0}, "earnings": {}})
    assert out["executed"] is False and "동기화 실패" in out["error"]


# ② 정정 후 부분체결 합산
def test_partial_fill_weighted_sum_after_modify():
    b = FakeBroker([("PARTIAL_FILLED", "3", "100"), ("REPLACED", "3", "100"), ("FILLED", "7", "101")])
    r = execute_order.execute_with_reconciliation(b, ORDER, sleep=lambda s: None)
    assert r["status"] == "FILLED" and r["filled_qty"] == 10
    assert r["avg_price"] == pytest.approx((3 * 100 + 7 * 101) / 10)      # 100.7


def test_partial_fill_kept_when_cancelled():
    b = FakeBroker([("PARTIAL_FILLED", "3", "100"), ("REPLACED", "3", "100"), ("PARTIAL_FILLED", "2", "102"), ("CANCELED", "2", "102")])
    r = execute_order.execute_with_reconciliation(b, ORDER, sleep=lambda s: None)
    assert r["status"] == "PARTIAL_CANCELED" and "cancel:O2" in b.log
    assert r["filled_qty"] == 5 and r["avg_price"] == pytest.approx((300 + 204) / 5)
    b2 = FakeBroker([("PARTIAL_FILLED", "3", "100"), ("REPLACED", "3", "100"), ("PENDING", "0", "0"), ("CANCELED", "0", "0")])  # 정정분 0 → 원주문 체결분만 남음
    r2 = execute_order.execute_with_reconciliation(b2, ORDER, sleep=lambda s: None)
    assert r2["filled_qty"] == 3 and r2["avg_price"] == pytest.approx(100.0)


# ③ 손절 워치독
def _state_with_stop(stop=170.0):
    s = common.default_state(1000.0)
    s["positions"] = {"NVDA": {"qty": 5, "avg_price": 180.0, "stop_loss": stop}, "MSFT": {"qty": 2, "avg_price": 500.0}}
    common.save_state(s)


def test_paper_buy_saves_stop_loss(tmp_data):
    market = {"regime": "BULL_TREND", "prices": {"NVDA": 180.0}, "earnings": {}}
    o = {"orders": [{"ticker": "NVDA", "side": "BUY", "qty": 5, "limit_price": 180.0, "stop_loss": 175.0, "target": 195.0}]}
    execute_order.run(o, market=market)
    assert common.load_state()["positions"]["NVDA"]["stop_loss"] == 175.0


def test_live_notices_are_lp_style():
    done = execute_order.live_result_notice({"executed": True, "results": [
        {"side": "BUY", "ticker": "NVDA", "filled_qty": 2.0, "avg_price": 100.0, "status": "FILLED"}]})
    refused = execute_order.live_result_notice({"executed": False, "verdict": {"violations": ["손절 없음"]}})
    error = execute_order.live_error_notice(RuntimeError("x"))
    assert "[체결] BUY NVDA 2주 @ $100.00" in done and "[거부]" in refused and "손절 없음" in refused and "[비상]" in error
    assert all("주인님" in t and "QUANT TRADE AGENT" in t for t in (done, refused, error))


def test_stop_loss_watchdog_triggers_paper(tmp_data):
    _state_with_stop()
    assert tbl.check_stop_losses(paper=True, price_fn=lambda syms: {"NVDA": 175.0}) == []   # 손절가 위: 유지
    assert "NVDA" in common.load_state()["positions"]
    alerts = tbl.check_stop_losses(paper=True, price_fn=lambda syms: {"NVDA": 169.0})
    assert len(alerts) == 1 and "자동 손절 집행" in alerts[0] and "주인님" in alerts[0] and "손절가 $170.00" in alerts[0] and "NVDA" in alerts[0]
    s = common.load_state()
    assert "NVDA" not in s["positions"] and "MSFT" in s["positions"]                         # 손절 미설정 종목은 유지
    assert abs(s["cash_usd"] - (1000 + 5 * 169.0)) < 1e-6
    assert s["trades_today"][-1]["side"] == "SELL" and "자동 손절" in s["trades_today"][-1]["reason"]
    assert tbl.check_stop_losses(paper=True, price_fn=lambda syms: {}) == []                 # 감시 대상 없음


def test_stop_loss_watchdog_live_market_sell_once(tmp_data, monkeypatch):
    monkeypatch.setenv("PAPER_TRADING", "False")
    _state_with_stop(170.0)

    class B(LiveBroker):
        def __init__(self):
            super().__init__("500", [_holding("NVDA", "5", "180", "168"), _holding("MSFT", "2", "500", "505")])
            self.orders = []

        def place_order(self, sym, side, qty, otype="LIMIT", price=None, client_order_id=None):
            self.orders.append((sym, side, qty, otype))
            return {"orderId": "S1"}

        def get_prices(self, syms):
            return {"NVDA": Decimal("168.00")}

    b = B()
    alerts = tbl.check_stop_losses(client=b, paper=False)
    assert b.orders == [("NVDA", "SELL", "5", "MARKET")] and "자동 손절 집행" in alerts[0]
    assert tbl.check_stop_losses(client=b, paper=False) == [] and len(b.orders) == 1        # 중복 주문 없음


# ④ /pause
def test_pause_command_and_help(tmp_data):
    common.save_state(common.default_state(1000.0))
    s = common.load_state()
    s["positions"] = {"NVDA": {"qty": 5, "avg_price": 100.0}}
    common.save_state(s)
    msg = tbl.handle_command("/pause")
    s2 = common.load_state()
    assert s2["emergency_halt"] is True and s2["positions"]["NVDA"]["qty"] == 5               # 보유 유지
    market = {"regime": "BULL_TREND", "prices": {"NVDA": 100.0}, "earnings": {}}
    buy = {"orders": [{"ticker": "NVDA", "side": "BUY", "qty": 1, "limit_price": 100.0, "stop_loss": 90.0}]}
    assert rc.validate_orders(buy, s2, market)["verdict"] == "VETO"                           # 신규 주문 차단
    help_text = tbl.handle_command("/help")
    assert "/pause" in help_text and "신규 주문" in msg and "손절 보호는 유지" in msg and "주인님" in msg
    assert tbl.handle_command("/codev_approve").split("\n\n", 1)[1] == help_text.split("\n\n", 1)[1] and "codev" not in help_text
    tbl.handle_command("/resume")
    assert common.load_state()["emergency_halt"] is False


# ---------- 보안 훅 fail-closed ----------
def _run_guard(monkeypatch, raw):
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    return guard_hook.main()


@pytest.mark.parametrize("raw", [
    "",                                          # 빈 입력
    "{not json",                                 # 파싱 실패
    "null",                                      # 객체가 아닌 JSON
    "[1, 2]",
    '{"tool_input": "ls"}',                      # tool_input 타입 오류
    '{"tool_input": {"command": null}}',         # command 타입 오류
    '{"tool_input": {"command": 123}}',
])
def test_guard_hook_fails_closed(monkeypatch, capsys, raw):
    assert _run_guard(monkeypatch, raw) == 2
    assert "BLOCKED" in capsys.readouterr().err


def test_guard_hook_unexpected_error_blocks(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(guard_hook.re, "search", boom)
    assert _run_guard(monkeypatch, '{"tool_input": {"command": "ls"}}') == 2


def test_guard_hook_normal_decisions_unchanged(monkeypatch):
    assert _run_guard(monkeypatch, '{"tool_input": {"command": "ls scripts"}}') == 0
    assert _run_guard(monkeypatch, '{"tool_input": {"command": "rm -rf build"}}') == 2
    live = '{"tool_input": {"command": "python scripts/execute_order.py p.json --live"}}'
    assert _run_guard(monkeypatch, live) == 2


# =====================  실전 안전장치 테스트  =====================
def _mk(ticker="NVDA", side="BUY", qty=5, px=180.0, stop=165.0):
    return {"ticker": ticker, "side": side, "qty": qty, "limit_price": px, "stop_loss": stop}


def test_market_hours_local():
    t = lambda *a: datetime(*a, tzinfo=NY)  # noqa: E731
    assert safety.market_open_local(t(2026, 12, 2, 9, 30))[0] is True
    assert safety.market_open_local(t(2026, 12, 2, 9, 29))[0] is False
    assert safety.market_open_local(t(2026, 12, 2, 16, 0))[0] is False
    ok, why = safety.market_open_local(t(2026, 11, 26, 11, 0))
    assert ok is False and "휴장" in why                                   # 추수감사절
    assert safety.market_open_local(t(2026, 12, 5, 11, 0))[0] is False     # 토요일
    assert safety.market_open_local(t(2026, 11, 27, 12, 59))[0] is True    # 조기마감일 13:00 전
    assert safety.market_open_local(t(2026, 11, 27, 13, 0))[0] is False
    ok, why = safety.market_open_local(t(2028, 3, 1, 11, 0))
    assert ok is False and "표가 없" in why                                # 표 없는 해는 차단


def test_market_open_uses_toss_calendar_conservatively():
    class Cal:
        def __init__(self, result=None, boom=False):
            self.result, self.boom = result, boom

        def request(self, *a, **k):
            if self.boom:
                raise RuntimeError("x")
            return self.result

    kst = "+09:00"
    day = {"today": {"date": "2026-12-03", "regularMarket": {"startTime": f"2026-12-02T23:30:00{kst}", "endTime": f"2026-12-03T06:00:00{kst}"}}}
    assert safety.market_open(Cal(day), OPEN_NOW)[0] is True                 # 둘 다 열림
    assert safety.market_open(Cal({"today": {"regularMarket": None}}), OPEN_NOW)[0] is False   # 토스가 휴장이면 차단
    assert safety.market_open(Cal(boom=True), OPEN_NOW)[0] is True           # 응답 실패 → 로컬 표
    assert safety.market_open(Cal(boom=True), CLOSED_NOW)[0] is False


def test_live_guard_limits():
    lim = safety.LiveLimits(capital=1000, max_order_usd=300, max_orders_per_day=2, daily_loss_pct=3)
    st_ = _state(1000.0)
    st_["prev_equity"] = 1000.0
    assert safety.check_live_guard([_mk(qty=1, px=200)], st_, lim) == []
    assert any("주문당 한도" in v for v in safety.check_live_guard([_mk(qty=2, px=200)], st_, lim))
    assert any("일일 주문 수" in v for v in safety.check_live_guard([_mk(), _mk("AAPL"), _mk("MSFT")], st_, lim))
    st_["live_orders_today"] = 2
    assert any("일일 주문 수" in v for v in safety.check_live_guard([_mk(qty=1, px=100)], st_, lim))
    st_["live_orders_today"] = 0
    st_["cash_usd"] = 960.0                       # 전일 대비 -4%
    assert any("일일 손실" in v for v in safety.check_live_guard([_mk(qty=1, px=100)], st_, lim))
    sell = _mk(side="SELL", qty=1, px=100)
    assert safety.check_live_guard([sell], st_, lim) == []   # 매도는 막지 않는다


def test_capital_cap_and_universe_filter_in_sync():
    s = _state(10_000.0)
    execute_order.sync_live_state(LiveBroker("10000", []), s, 500)
    assert s["cash_usd"] == 500                                  # 계좌에 1만 달러가 있어도 봇은 500 까지
    s2 = _state(0.0)
    b = LiveBroker("10000", [_holding("NVDA", "1", "100", "300"), _holding("XYZ", "50", "10", "10")])
    execute_order.sync_live_state(b, s2, 500)
    assert set(s2["positions"]) == {"NVDA"}                      # 유니버스 밖 종목은 장부에서 제외
    assert s2["cash_usd"] == 200                                 # 500 - 보유평가액 300
    s3 = _state(0.0)
    execute_order.sync_live_state(LiveBroker("10000", [_holding("NVDA", "5", "100", "300")]), s3, 500)
    assert s3["cash_usd"] == 0                                   # 이미 상한 초과면 추가 매수 현금 없음


def test_first_live_sync_resets_baseline_once():
    s = _state(10_000.0)
    s["peak_equity"], s["prev_equity"], s["initial_capital"] = 10_000.0, 10_000.0, 10_000.0   # 모의투자 값
    execute_order.sync_live_state(LiveBroker("500", []), s, 500)
    assert s["live_initialized"] and s["peak_equity"] == 500 and s["initial_capital"] == 500 and s["prev_equity"] == 500
    s["peak_equity"] = 700.0
    execute_order.sync_live_state(LiveBroker("500", []), s, 500)
    assert s["peak_equity"] == 700.0                             # 두 번째부터는 덮어쓰지 않는다


def test_state_files_separated(tmp_data, monkeypatch):
    monkeypatch.setenv("PAPER_TRADING", "True")
    assert common.state_file().name == "portfolio_state.json"
    monkeypatch.setenv("PAPER_TRADING", "False")
    assert common.state_file().name == "portfolio_state_live.json"


def test_run_live_requires_capital(tmp_data, monkeypatch):
    live_env(monkeypatch, cap="0")
    out = execute_order.run({"orders": [_mk()]}, live=True, client=LiveBroker("5000", []), now=OPEN_NOW,
                            market={"regime": "BULL_TREND", "prices": {"NVDA": 180.0}, "earnings": {}})
    assert out["executed"] is False and "LIVE_MAX_CAPITAL_USD" in out["error"]


def test_run_live_blocked_when_market_closed_or_too_big(tmp_data, monkeypatch):
    live_env(monkeypatch)
    market = {"regime": "BULL_TREND", "prices": {"NVDA": 180.0}, "earnings": {}}
    b = LiveBroker("5000", [], statuses=[("FILLED", "5", "180")])
    out = execute_order.run({"orders": [_mk()]}, live=True, client=b, sleep=lambda s: None, market=market, now=CLOSED_NOW)
    assert out["executed"] is False and any("장 운영시간" in v for v in out["verdict"]["violations"]) and b.log == []
    big = {"orders": [_mk(qty=8, px=180.0)]}                       # $1,440 > 주문당 한도 $1,250 (투입금 25%)
    out2 = execute_order.run(big, live=True, client=b, sleep=lambda s: None, market=market, now=OPEN_NOW)
    assert out2["executed"] is False and any("주문당 한도" in v for v in out2["verdict"]["violations"]) and b.log == []


def test_client_order_id_and_qty_string():
    a, b = _mk(qty=5), _mk(qty=6)
    cid = safety.make_client_order_id(a, date(2026, 12, 2))
    assert len(cid) <= 36 and cid == safety.make_client_order_id(a, date(2026, 12, 2))
    assert cid != safety.make_client_order_id(b, date(2026, 12, 2))

    class Rec(FakeBroker):
        def place_order(self, *args, **kw):
            self.args, self.kw = args, kw
            return {"orderId": "O1"}

    r = Rec([("FILLED", "5")])
    execute_order.execute_with_reconciliation(r, {"ticker": "NVDA", "side": "BUY", "qty": 5.0, "limit_price": 100.0},
                                              sleep=lambda s: None, client_order_id=cid)
    assert r.args[2] == "5" and r.kw["client_order_id"] == cid       # '5.0' 이 아니라 '5'


def test_panic_sell_live_only_universe_by_default(tmp_data, monkeypatch):
    class B(LiveBroker):
        def __init__(self):
            super().__init__("0", [_holding("NVDA", "2", "100", "110"), _holding("XYZ", "9", "10", "10")])
            self.sent = []

        def place_order(self, sym, side, qty, otype="LIMIT", price=None, client_order_id=None):
            self.sent.append((sym, side, qty, otype))
            return {"orderId": "P"}

    monkeypatch.delenv("PANIC_SCOPE", raising=False)
    b = B()
    tbl.panic_sell(common.default_state(100.0), client=b, paper=False)
    assert b.sent == [("NVDA", "SELL", "2", "MARKET")]               # 봇 밖 종목은 유지
    monkeypatch.setenv("PANIC_SCOPE", "all")
    b2 = B()
    tbl.panic_sell(common.default_state(100.0), client=b2, paper=False)
    assert {x[0] for x in b2.sent} == {"NVDA", "XYZ"}


def test_live_mode_without_live_flag_is_refused(tmp_data, monkeypatch):
    live_env(monkeypatch)
    out = execute_order.run({"orders": [_mk()]}, live=False, now=OPEN_NOW,
                            market={"regime": "BULL_TREND", "prices": {"NVDA": 180.0}, "earnings": {}})
    assert out["executed"] is False and "--live" in out["error"]
    assert not (tmp_data / "portfolio_state_live.json").exists()     # 가상 체결이 실전 장부에 쓰이지 않는다


def test_live_buy_blocked_on_stale_or_undated_market_meta(tmp_data, monkeypatch):
    live_env(monkeypatch)
    monkeypatch.setattr(execute_order, "load_env", lambda: None)
    prop = {"orders": [_mk()]}
    for market in ({"regime": "BULL_TREND", "prices": {"NVDA": 180.0}, "earnings": {}},                       # 수집일 없음
                   {"date": "2026-11-25", "regime": "BULL_TREND", "prices": {"NVDA": 180.0}, "earnings": {}}):  # 7일 전
        b = LiveBroker("5000", [], statuses=[("FILLED", "5", "180")])
        out = execute_order.run(prop, live=True, client=b, sleep=lambda s: None, market=market, now=OPEN_NOW)
        assert out["executed"] is False and any("수집일" in v for v in out["verdict"]["violations"]) and b.log == []
    assert execute_order.market_staleness({"date": "2026-11-27"}, OPEN_NOW) is None                       # 5일: 허용
    assert execute_order.market_staleness({"date": "2026-11-26"}, OPEN_NOW)                               # 6일: 차단


def test_paper_buy_ignores_market_meta_age(tmp_data, monkeypatch):
    monkeypatch.setattr(execute_order, "load_env", lambda: None)
    monkeypatch.setenv("PAPER_TRADING", "True")
    common.save_state(common.default_state(10_000.0))
    market = {"regime": "BULL_TREND", "prices": {"NVDA": 180.0}, "earnings": {}}                         # 날짜 없음
    out = execute_order.run({"orders": [_mk()]}, market=market, state_path=tmp_data / "p.json")
    assert not any("수집일" in v for v in (out.get("verdict") or {}).get("violations", []))


def test_reconcile_filled_without_qty_after_cancel_is_unknown():
    # FILLED 인데 체결 수량이 없으면 CANCELED(재전송 가능)로 낮추지 않는다
    for seq in ([("PENDING", "0"), ("REPLACED", "0"), ("PENDING", "0"), ("FILLED", "0")],):
        r = execute_order.execute_with_reconciliation(FakeBroker(seq), ORDER, sleep=lambda s: None)
        assert r["status"] == "UNKNOWN"
    b = FakeBroker([("PENDING", "0"), ("FILLED", "0")])
    b.get_best_quotes = lambda sym: (None, None)
    r = execute_order.execute_with_reconciliation(b, ORDER, sleep=lambda s: None)
    assert r["status"] == "UNKNOWN" and b.log == ["place", "cancel:O1"]


@pytest.mark.parametrize("seq", [
    [("FILLED", "0")],
    [("PENDING", "0"), ("REPLACED", "0"), ("FILLED", "0")],
])
def test_reconcile_filled_without_qty_is_unknown(seq):
    r = execute_order.execute_with_reconciliation(FakeBroker(seq), ORDER, sleep=lambda s: None)
    assert r["status"] == "UNKNOWN"


def test_reconcile_replaced_filled_without_qty_keeps_earlier_fill():
    b = FakeBroker([("PARTIAL_FILLED", "3", "100"), ("REPLACED", "3", "100"), ("FILLED", "0", "0")])
    r = execute_order.execute_with_reconciliation(b, ORDER, sleep=lambda s: None)
    assert r["status"] == "UNKNOWN" and r["filled_qty"] == 3


def test_corrupt_execution_mark_blocks_buys_but_not_sells(monkeypatch, tmp_path):
    import execute_order
    ran = []
    monkeypatch.setattr(execute_order, "load_env", lambda: None)
    monkeypatch.setattr(execute_order.common, "DATA", tmp_path)
    monkeypatch.setattr(execute_order, "DATA", tmp_path)
    monkeypatch.setattr(execute_order, "run", lambda p, live=False: ran.append(p) or {"executed": True, "results": []})
    (tmp_path / "executed_proposal.json").write_text("{broken")
    f = tmp_path / "p.json"
    f.write_text('{"orders":[{"side":"BUY"}]}')
    assert execute_order.main([str(f)]) == 3 and not ran
    f.write_text('{"orders":[{"side":"BUY"},{"side":"SELL"}]}')
    assert execute_order.main([str(f)]) == 0 and ran[0]["orders"] == [{"side": "SELL"}]
    assert (tmp_path / "executed_proposal.json").read_text() == "{broken"


def test_live_guard_blocks_buy_at_breaker_line():
    lim = safety.LiveLimits(capital=1000, max_order_usd=300, max_orders_per_day=2, daily_loss_pct=3)
    st_ = _state(1000.0)
    st_["prev_equity"] = 1000.0
    st_["cash_usd"] = 974.0                       # -2.6%: 설정 한도 -3% 안쪽이어도 차단기 선 밖
    assert any("일일 손실" in v for v in safety.check_live_guard([_mk(qty=1, px=100)], st_, lim))
    assert safety.check_live_guard([_mk(side="SELL", qty=1, px=100)], st_, lim) == []
