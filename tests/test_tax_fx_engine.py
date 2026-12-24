import sys
from decimal import Decimal as D
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import tax_fx_engine as tax  # noqa: E402

NO_FEES = {"commission_rate": 0, "sec_fee_rate": 0, "taf_per_share": 0, "slippage_rate": 0}


def t(side, qty, price, fx, day, symbol="AAA", **kw):
    return {"symbol": symbol, "side": side, "qty": qty, "price": price, "fx": fx, "settle_date": day, **kw}


def run(trades, method="fifo", **kw):
    return tax.process_trades(trades, method, fee_rates=NO_FEES, **kw)


TWO_LOTS = [t("BUY", 10, 100, 1300, "2026-01-05"), t("BUY", 10, 200, 1400, "2026-02-05"),
            t("SELL", 10, 250, 1500, "2026-03-05")]


@pytest.mark.parametrize("method,cost,gain,price", [("fifo", 1300000, 2450000, 2250000),
                                                    ("average", 2050000, 1700000, 1500000)])
def test_fifo_vs_average_and_split(method, cost, gain, price):
    r = run(TWO_LOTS, method)["realized"][0]
    assert (r["cost_krw"], r["gain_krw"], r["price_effect_krw"], r["fx_effect_krw"]) == (cost, gain, price, 200000)


def test_fees_deducted_and_split_sums():
    r = run([t("BUY", 1, 100, 1000, "2026-01-05", fee_usd=1),
             t("SELL", 1, 200, 1100, "2026-01-06", fee_usd=2)])["realized"][0]
    assert (r["gain_krw"], r["price_effect_krw"], r["fx_effect_krw"]) == (116800, 106700, 10100)


def test_default_fee_uses_rates():
    r = tax.process_trades([t("BUY", 1, 100, 1000, "2026-01-05"), t("SELL", 1, 100, 1000, "2026-01-06")],
                           fee_rates={**NO_FEES, "commission_rate": 0.001})["realized"][0]
    assert r["gain_krw"] == -200


def test_uneven_partial_sales_conserve_cost():
    res = run([t("BUY", 3, "33.33", "1333.33", "2026-01-05"), t("BUY", 4, "10.01", "1401.7", "2026-01-06")]
              + [t("SELL", 1, 50, "1399.9", "2026-02-01")] * 7, "average")
    assert sum(r["cost_krw"] for r in res["realized"]) == 3 * D("33.33") * D("1333.33") + 4 * D("10.01") * D("1401.7")
    assert all(r["price_effect_krw"] + r["fx_effect_krw"] == r["gain_krw"] for r in res["realized"])
    assert res["open_lots"] == {}


@pytest.mark.parametrize("gain,expected", [(-1, 0), (2500000, 0), (2500004, 0), (2500005, 1),
                                           (2500010, 2), (3500000, 220000)])
def test_deduction_boundary(gain, expected):
    assert tax.capital_gains_tax(gain) == expected


@pytest.mark.parametrize("method", tax.METHODS)
def test_oversell_raises(method):
    with pytest.raises(ValueError):
        run([t("BUY", 1, 10, 1000, "2026-01-05"), t("SELL", 2, 10, 1000, "2026-01-06")], method)


def test_year_by_settlement_date_no_carry_forward():
    res = run([t("BUY", 2, 5000, 1000, "2025-01-05"), t("SELL", 1, 1000, 1000, "2025-12-31"),
               t("SELL", 1, 8500, 1000, "2026-01-02")])
    assert tax.annual_summary(res, 2025)["gain_krw"] == -4000000
    s = tax.annual_summary(res, 2026)
    assert (s["gain_krw"], s["taxable_krw"], s["tax_krw"]) == (3500000, 1000000, 220000)
    assert "ESTIMATE" in s["label"]


def test_spread_reported_not_taxed():
    s = tax.annual_summary(run(TWO_LOTS, fx_spread="0.01"), 2026)
    assert (s["gain_krw"], s["fx_spread_cost_krw"]) == (2450000, 50500)  # (매수 1,300,000 + 매도 3,750,000) * 1%


def test_dividend_withholding():
    d = tax.dividend_estimate([{"gross_usd": 100, "fx": 1350, "settle_date": "2026-05-01"}], 2026)
    assert (d["withholding_usd"], d["net_usd"], d["withholding_krw"]) == (15, 85, 20250)


def test_harvest_saving():
    res = run([t("BUY", 1, 1000, 1000, "2026-01-05"), t("SELL", 1, 5500, 1000, "2026-02-05"),
               t("BUY", 10, 100, 1000, "2026-03-05", "BBB")])
    h = tax.harvest_suggestions(res, 2026, {"BBB": 50}, 1000, fee_rates=NO_FEES)
    assert (h["tax_before_krw"], h["tax_after_krw"]) == (440000, 330000)
    assert [(p["symbol"], p["qty"], p["saving_krw"]) for p in h["suggestions"]] == [("BBB", 10, 110000)]


def test_harvest_respects_fifo_order():
    res = run([t("BUY", 1, 5000, 1000, "2026-01-01", "WIN"), t("SELL", 1, 10000, 1000, "2026-01-02", "WIN"),
               t("BUY", 1, 10, 1000, "2026-01-05"), t("BUY", 1, 100, 1000, "2026-01-06")])
    pick = tax.harvest_suggestions(res, 2026, {"AAA": 50}, 1000, fee_rates=NO_FEES)["suggestions"][0]
    assert (pick["qty"], pick["loss_krw"], pick["saving_krw"]) == (2, -10000, 2200)


def test_mixed_date_types_sort_and_empty_rates_rejected():
    from datetime import datetime
    buy = {"symbol": "A", "side": "BUY", "qty": 1, "price": 10, "fx": 1000, "settle_date": "2026-01-02"}
    sell = {**buy, "side": "SELL", "price": 20, "settle_date": datetime(2026, 3, 2, 9, 0)}
    r = tax.process_trades([sell, buy], fee_rates=NO_FEES, fx_spread="0.01")["realized"][0]
    assert r["gain_krw"] == 10000
    assert r["fx_spread_cost_krw"] == 300  # (10,000 + 20,000) * 1%
    with pytest.raises(ValueError):
        tax.process_trades([buy], fee_rates={})
