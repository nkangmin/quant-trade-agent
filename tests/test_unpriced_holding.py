"""시세가 한 번도 없는 보유 종목은 매입가 평가로 손실이 가려지므로 신규 매수를 막는다."""
from datetime import date

import risk_calculator


def _run(last_prices, side="BUY"):
    state = {"cash_usd": 50000.0, "positions": {"NVDA": {"qty": 10, "avg_price": 100.0, "stop_loss": 95.0}},
             "last_prices": last_prices}
    order = {"ticker": "MSFT" if side == "BUY" else "NVDA", "side": side, "qty": 1,
             "limit_price": 100.0, "stop_loss": 97.0, "target": 106.0}
    out = risk_calculator.validate_orders({"orders": [order]}, state, {"regime": "BULL", "prices": {"MSFT": 100.0}})
    return "시세 없음(NVDA)" in str(out)


def test_unpriced_holding_blocks_buy_only():
    assert _run({})
    assert not _run({"NVDA": 90.0})
    assert not _run({}, side="SELL")


def test_stale_holding_price_blocks_buy():
    state = {"cash_usd": 50000.0, "positions": {"NVDA": {"qty": 10, "avg_price": 100.0, "stop_loss": 95.0}},
             "last_prices": {"NVDA": 90.0}, "last_prices_at": {"NVDA": "2026-12-01"}}
    order = {"ticker": "MSFT", "side": "BUY", "qty": 1, "limit_price": 100.0, "stop_loss": 97.0, "target": 106.0}

    def run(day, prices):
        return str(risk_calculator.validate_orders({"orders": [order]}, state, {"regime": "BULL", "prices": prices},
                                                   today=date(2026, 12, day)))

    assert "시세 오래됨(NVDA)" in run(6, {"MSFT": 100.0})
    assert "시세 오래됨" not in run(5, {"MSFT": 100.0})                  # 4일까지는 허용
    assert "시세 오래됨" not in run(6, {"MSFT": 100.0, "NVDA": 91.0})    # 새 시세가 있으면 통과
    old_file = risk_calculator.validate_orders({"orders": [order]}, state, {"regime": "BULL", "date": "2026-12-01",
                                               "prices": {"MSFT": 100.0, "NVDA": 91.0}}, today=date(2026, 12, 6))
    assert "시세 오래됨(NVDA)" in str(old_file)                            # 낡은 시장 자료는 새 시세가 아니다
    state["last_prices_at"]["NVDA"] = "bad"
    assert "시세 오래됨(NVDA)" in run(2, {"MSFT": 100.0})                   # 깨진 날짜는 예외 없이 거부


def test_stale_market_blocks_buy_without_holdings():
    state = {"cash_usd": 50000.0, "positions": {}}
    order = {"ticker": "MSFT", "side": "BUY", "qty": 1, "limit_price": 100.0, "stop_loss": 97.0, "target": 106.0}

    def run(asof):
        return str(risk_calculator.validate_orders(
            {"orders": [order]}, state, {"regime": "BULL", "date": asof, "prices": {"MSFT": 100.0}},
            today=date(2026, 12, 6)))

    assert "시장 자료 오래됨" in run("2026-12-01")
    assert "시장 자료 오래됨" not in run("2026-12-02")


def test_default_today_is_new_york_date(monkeypatch):
    from datetime import datetime, timezone

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):      # KST 01-20 01:00 = 뉴욕 01-19 11:00
            t = datetime(2027, 1, 19, 16, 0, tzinfo=timezone.utc)
            return t.astimezone(tz) if tz else datetime(2027, 1, 20, 1, 0)

    class Today(date):
        @classmethod
        def today(cls):
            return date(2027, 1, 20)

    monkeypatch.setattr(risk_calculator, "datetime", Clock)
    monkeypatch.setattr(risk_calculator, "date", Today)
    order = {"ticker": "MSFT", "side": "BUY", "qty": 1, "limit_price": 100.0, "stop_loss": 97.0, "target": 106.0}
    out = risk_calculator.validate_orders({"orders": [order]}, {"cash_usd": 50000.0, "positions": {}},
                                          {"regime": "BULL", "date": "2027-01-15", "prices": {"MSFT": 100.0}})
    assert "시장 자료 오래됨" not in str(out)


def test_future_dated_market_data_blocks_buy():
    order = {"ticker": "MSFT", "side": "BUY", "qty": 1, "limit_price": 100.0, "stop_loss": 97.0, "target": 106.0}

    def run(asof):
        return str(risk_calculator.validate_orders(
            {"orders": [order]}, {"cash_usd": 50000.0, "positions": {}},
            {"regime": "BULL", "date": asof, "prices": {"MSFT": 100.0}}, today=date(2026, 12, 6)))

    assert "시장 자료 오래됨" not in run("2026-12-07")     # 한국 날짜 하루 앞섬은 허용
    assert "시장 자료 오래됨" in run("2026-12-08")


def test_future_date_blocks_even_with_fresh_price_asof():
    order = {"ticker": "MSFT", "side": "BUY", "qty": 1, "limit_price": 100.0, "stop_loss": 97.0, "target": 106.0}
    out = risk_calculator.validate_orders(
        {"orders": [order]}, {"cash_usd": 50000.0, "positions": {}},
        {"regime": "BULL", "price_asof": "2026-12-06", "date": "2099-01-01", "prices": {"MSFT": 100.0}},
        today=date(2026, 12, 6))
    assert "날짜가 미래" in str(out)
