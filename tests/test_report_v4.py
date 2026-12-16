import sys
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import common  # noqa: E402
import cross_asset_data  # noqa: E402
import doctor_v3 as dv  # noqa: E402
import futures_risk as fr  # noqa: E402
import institutional_report as ir  # noqa: E402
import modes  # noqa: E402
import news_feed  # noqa: E402
import telemetry  # noqa: E402
import winddown  # noqa: E402


def test_preop_and_missing_are_distinct():
    d = ir.build_daily("2026-03-10", {}, [], None, None)
    md = ir.render_markdown(d)
    assert ir.NA_PREOP in md and ir.NA_MISSING in md
    assert dict(dv.missing_items(md))["VIX"] == ir.NA_MISSING       # 시장 자료는 '운영 전'으로 바꾸지 않는다
    assert "SPY 대비" in ir.render_telegram(d)
    assert dv.NA == ir.NA_MISSING and dv.NA_PREOP == ir.NA_PREOP


def test_uniform_posterior_is_not_reported_as_data():
    uniform = {k: 0.25 for k in ("BULL", "OVERHEATED", "SIDEWAYS", "BEAR_CRASH")}
    assert ir._known_posterior(uniform) == {}
    assert ir._known_posterior({"BULL": 0.7, "SIDEWAYS": 0.3})


def test_cme_exposure_and_both_benchmarks_in_report():
    state = {"cash_usd": 1000.0, "positions": {}, "futures": [{"symbol": "MES", "side": "BUY", "qty": 1, "entry": 5000.0}]}
    d = ir.build_daily("2026-03-10", state, [1000, 1010, 1005], [], {"QQQ": [0.01, 0.0], "SPY": [0.005, 0.0]})
    assert d["cme_exposure"]["equity_index"] == 5000.0 * fr.CONTRACTS["MES"]["mult"]
    md = ir.render_markdown(d)
    assert "CME 선물 자산군" in md and "QQQ 대비 초과수익" in md and "SPY 대비 초과수익" in md


def test_liquid_chart_fallback(tmp_path):
    for sym, vol in (("AAA", 10), ("BBB", 1000), ("QQQ", 9999), ("NOV", 0)):
        common.save_json(tmp_path / "charts" / f"{sym}.json", {"daily": [[1, 10, 10, 10, 10, vol]]})
    assert telemetry._liquid(tmp_path) == ["BBB", "AAA"]


def test_vix_term_ratio_rejects_stale_or_absent(monkeypatch):
    s = pd.Series([1.1], index=pd.to_datetime(["2026-12-15"]))
    monkeypatch.setattr(cross_asset_data, "vix_ratio", lambda index=None: s)
    assert telemetry._vix_term_ratio("2026-12-16") == 1.1
    assert telemetry._vix_term_ratio("2027-01-30") is None

    def missing(index=None):
        raise FileNotFoundError("VIX")

    monkeypatch.setattr(cross_asset_data, "vix_ratio", missing)
    assert telemetry._vix_term_ratio("2026-12-16") is None


def test_shield_pod_limits_new_futures_entries(monkeypatch):
    monkeypatch.setenv("PAPER_TRADING", "True")
    modes.set_pod("shield")
    state = {"cash_usd": 100000.0, "positions": {"SPY": {"qty": 100, "avg_price": 500.0}}, "futures": [], "last_prices": {}}
    order = lambda sym, side, qty=1: {"symbol": sym, "side": side, "qty": qty, "limit_price": 5000.0,  # noqa: E731
                                      "stop_loss": 5050.0 if side == "SELL" else 4950.0,
                                      "target": 4900.0 if side == "SELL" else 5100.0}
    assert fr._shield_allows(order("MGC", "BUY"), state)
    assert not fr._shield_allows(order("MGC", "SELL"), state)
    assert not fr._shield_allows(order("MES", "BUY"), state)
    assert not fr._shield_allows(order("MCL", "BUY"), state)
    assert fr._shield_allows(order("MES", "SELL"), state)
    assert not fr._shield_allows(order("MES", "SELL", 3), state)                 # 보유 롱보다 큰 매도는 헤지가 아니다
    assert not fr._shield_allows(order("MES", "SELL"), {**state, "positions": {}})
    res = fr.validate_futures(order("MES", "BUY"), state, 100000.0, date(2026, 3, 10))
    assert any("shield" in v for v in res["violations"])


def test_class_share_ticker():
    assert news_feed.TICKER_OK.match("BRK-B") and news_feed.TICKER_OK.match("AAPL")
    assert not news_feed.TICKER_OK.match("BRK-") and not news_feed.TICKER_OK.match("^VIX")


def test_winddown_sells_carried_over_beast():
    pos = {"mode": "beast", "qty": 1, "avg_price": 100, "stop_loss": 90, "opened": "2026-12-15"}
    assert "이월" in winddown.reason(pos, 98, date(2026, 12, 16))
    assert winddown.reason({**pos, "opened": "2026-12-16"}, 98, date(2026, 12, 16)) is None
    assert winddown.reason({**pos, "mode": "long"}, 98, date(2026, 12, 16)) is None
