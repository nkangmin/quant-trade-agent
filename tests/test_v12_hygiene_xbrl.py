import io
import json

import numpy as np
import pandas as pd
import pytest

import sec_xbrl_pit as sec
from quant_core import futures_hygiene as fh


def _series(n=400, jump_dates=("2024-03-11", "2024-05-06")):
    idx = pd.bdate_range("2023-06-01", periods=n)
    rng = np.random.default_rng(7)
    base = rng.normal(0, 0.01, n)
    fut = base + rng.normal(0, 0.0005, n)
    for d in jump_dates:
        fut[idx.get_loc(pd.Timestamp(d))] += 0.02
    return pd.Series(100 * np.cumprod(1 + fut), idx), pd.Series(50 * np.cumprod(1 + base), idx)


def test_flags_only_jump_inside_roll_window():
    fut, etf = _series()
    v = fh.clean_returns("ES", fut, etf)
    assert list(v.index[v["flagged"]]) == [pd.Timestamp("2024-03-11")]
    assert v.loc["2024-03-11", "clean"] == v.loc["2024-03-11", "proxy"]
    assert v.loc["2024-05-06", "clean"] == v.loc["2024-05-06", "raw"]      # 구간 밖은 보고만
    rep = fh.discrepancy_report(v)
    assert rep["flagged"] == 1 and rep["outliers_outside_window"] >= 1
    assert rep["cum_return_raw"] > rep["cum_return_clean"]


def test_market_move_shared_with_proxy_is_not_flagged():
    fut, etf = _series(jump_dates=())
    k = fut.index.get_loc(pd.Timestamp("2024-03-11"))
    fut.iloc[k:] *= 0.93
    etf.iloc[k:] *= 0.93
    assert not fh.clean_returns("ES", fut, etf)["flagged"].any()


def test_missing_proxy_is_left_raw():
    fut, etf = _series()
    v = fh.clean_returns("ES", fut, etf.drop(pd.Timestamp("2024-03-11")))
    assert not v.loc["2024-03-11", "flagged"] and v.loc["2024-03-11", "clean"] == v.loc["2024-03-11", "raw"]


def test_strictly_causal():
    fut, etf = _series()
    full = fh.clean_returns("ES", fut, etf)
    k = fut.index.get_loc(pd.Timestamp("2024-03-11"))
    for t in (1, 41, k, k + 1, 300):
        pd.testing.assert_frame_equal(fh.clean_returns("ES", fut.iloc[:t], etf.iloc[:t]), full.iloc[:t])


def test_roll_windows():
    assert list(fh.roll_window("ES", ["2024-03-04", "2024-03-15", "2024-04-15"])) == [True, True, False]
    with pytest.raises(ValueError):
        fh.roll_window("XX", ["2024-01-02"])


def _flow(year, val, filed, form="10-K"):
    return {"start": f"{year}-01-01", "end": f"{year}-12-31", "val": val, "filed": filed, "form": form}


def _inst(year, val, filed, form="10-K"):
    return {"end": f"{year}-12-31", "val": val, "filed": filed, "form": form}


def _facts():
    usd = lambda *x: {"units": {"USD": list(x)}}                                  # noqa: E731
    return {"facts": {"us-gaap": {
        "Assets": usd(_inst(2022, 800, "2023-02-01"), _inst(2023, 1200, "2024-02-01"),
                      _inst(2023, 2000, "2025-02-01")),                           # 뒤 정정
        "NetIncomeLoss": usd(_flow(2022, 50, "2023-02-01"), _flow(2023, 100, "2024-02-01"),
                             _flow(2023, 10, "2025-02-01"),
                             {**_flow(2024, 999, "2024-05-01", "10-Q"), "end": "2024-03-31"}),
        "Revenues": usd(_flow(2023, 900, "2024-02-01")),
        "CostOfRevenue": usd(_flow(2023, 600, "2024-02-01")),
        "StockholdersEquity": usd(_inst(2023, 480, "2024-02-01")),
        "NetCashProvidedByUsedInOperatingActivities": usd(_flow(2023, 150, "2024-02-01")),
        "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [
            _flow(2022, 100, "2023-02-01"), _flow(2023, 110, "2024-02-01")]}},
    }}}


def test_point_in_time_ignores_later_filings():
    r = sec.fundamentals(_facts(), "2024-06-30")
    assert r["period_end"] == "2023-12-31"
    assert r["gross_profitability"] == pytest.approx(300 / 1200)
    assert r["roa"] == pytest.approx(100 / 1000)
    assert r["leverage"] == pytest.approx(720 / 1200)
    assert r["share_dilution"] == pytest.approx(0.10)
    assert r["accruals"] == pytest.approx(-50 / 1000)
    assert sec.fundamentals(_facts(), "2025-03-01")["roa"] == pytest.approx(10 / 1400)   # 정정 반영
    before = sec.fundamentals(_facts(), "2024-01-31")
    assert before["period_end"] == "2022-12-31" and before["gross_profitability"] is None
    assert sec.fundamentals(_facts(), "2020-01-01")["period_end"] is None


def test_fetch_needs_env_and_caches(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network")

    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    assert sec.fetch_company_facts(320193, tmp_path, opener=boom) is None

    seen = []

    def fake(req, timeout):
        seen.append((req.full_url, req.get_header("User-agent")))
        return io.BytesIO(json.dumps({"cik": 320193}).encode())

    monkeypatch.setenv("SEC_USER_AGENT", "test-client")
    assert sec.fetch_company_facts(320193, tmp_path, opener=fake) == {"cik": 320193}
    assert seen == [("https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json", "test-client")]
    assert sec.fetch_company_facts(320193, tmp_path, opener=boom) == {"cik": 320193}
    monkeypatch.delenv("SEC_USER_AGENT")
    assert sec.fetch_company_facts(320193, tmp_path, max_age_s=0, opener=boom) == {"cik": 320193}
