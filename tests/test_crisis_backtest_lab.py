import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import crisis_backtest_lab as lab  # noqa: E402


def test_no_data_partial_and_values():
    idx = pd.bdate_range("2018-09-20", "2018-12-24")
    r = pd.Series(0.0, index=idx)
    r.iloc[1], r.iloc[2] = 0.10, -0.20
    out = lab.crisis_report(r)
    v = out["2018"]
    assert v["status"] == "OK" and v["worst_date"] == str(idx[2].date())
    assert v["total_return"] == pytest.approx(-0.12) and v["mdd"] == pytest.approx(0.2)
    assert v["ann_vol"] == pytest.approx(r.std() * np.sqrt(252))
    assert all(out[k] == {"status": "NO_DATA", "n": 0} for k in ("2000", "2008", "2011", "2015-16", "2020"))
    assert lab.crisis_report(r.iloc[10:])["2018"]["status"] == "PARTIAL"
    assert lab.crisis_report(r.drop(idx[20:40]))["2018"]["status"] == "PARTIAL"


def test_rejects_nan():
    with pytest.raises(ValueError):
        lab.crisis_report(pd.Series([np.nan], index=pd.bdate_range("2020-03-02", periods=1)))


@pytest.mark.parametrize("t", [1, 199, 200, 350])
def test_sma_target_causal(t):
    c = pd.Series(100 * np.cumprod(1 + np.random.default_rng(0).normal(0, 0.02, 400)))
    pd.testing.assert_series_equal(lab.sma_target(c.iloc[:t]), lab.sma_target(c).iloc[:t])


def test_evaluate_drops_warmup():
    idx = pd.bdate_range("2019-06-03", "2020-06-30")
    c = np.linspace(100, 150, len(idx))
    bars = pd.DataFrame({k: c for k in ("open", "high", "low", "close")}, index=idx)
    res = lab.evaluate(bars)
    assert res["buy_hold"]["2020"]["status"] == "OK"
    # 200봉 준비 기간은 0 수익으로 채우지 않는다
    assert res["sma200"]["2020"]["status"] == "PARTIAL" and res["sma200"]["2020"]["from"] == str(idx[200].date())
    assert res["sma200"]["2018"]["status"] == "NO_DATA"
    assert set(res["flags"]) == {"EXPLORATORY", "SURVIVORSHIP_BIAS"}


def test_french_is_causal_and_charges_cash_rate():
    import numpy as np
    import pandas as pd
    import crisis_backtest_lab as lab
    idx = pd.bdate_range("2007-01-01", "2009-12-31")
    ex = pd.Series(np.random.default_rng(0).normal(0, 0.01, len(idx)), index=idx)
    rf = pd.Series(0.0001, index=idx)
    base = lab.evaluate_french(ex, rf, window=50)
    changed = ex.copy()
    changed.iloc[-1] = -0.5   # 미래 값을 바꿔도 앞 구간 결과는 같다
    assert lab.evaluate_french(changed, rf, window=50)["sma50"]["2008"] == base["sma50"]["2008"]
    down = lab.evaluate_french(pd.Series(-0.002, index=idx), rf, window=50)
    assert down["sma50"]["2008"]["total_return"] > 0 > down["buy_hold"]["2008"]["total_return"]
