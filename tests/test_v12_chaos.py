"""V12 속성 테스트(M7-R2): 특이 공분산·NaN/Inf·상수열·표본 0~5개·-20% 급락.

원칙: 자료 부족은 값 없음(NaN)/현금, 비중은 [0, 상한]·합 <= 1, 거부는 ValueError.
"""
import math

import numpy as np
import pandas as pd
import pytest

from quant_core import alpha_ml_core as ml
from quant_core import conformal_drift as cd
from quant_core import cost_models as cm
from quant_core import dependence_copula as dc
from quant_core import fracdiff as fd
from quant_core import futures_hygiene as fh
from quant_core import jump_and_vol as jv
from quant_core import portfolio_opt as po

BASE = np.random.default_rng(7).normal(0, 0.01, 120)
CRASH = np.r_[BASE[:60], -0.20, BASE[60:]]
SHORT = [BASE[:n] for n in range(6)]


@pytest.mark.parametrize("x", SHORT)
def test_short_samples_give_no_value(x):
    n = len(x)
    assert math.isnan(dc.empirical_lower_tail(x, x))
    assert math.isnan(dc.student_t_lower_tail(x, x)["lambda_L"])
    assert math.isnan(dc.clayton_lower_tail(x, x)["lambda_L"])
    res = jv.bns_jump_ratio(x)
    assert not res["jump"]
    if n < 3:
        assert math.isnan(res["J"]) and math.isnan(res["z"])
    if n < 2:
        assert math.isnan(jv.bipower_var(x))
        assert np.isnan(dc.hawkes_contagion_fit(np.zeros((n, 2)))["alpha"]).all()
    model = jv.har_rvj_fit(x ** 2, x * 0)
    assert math.isnan(model["r2"]) and np.isnan(model["coef"]).all()
    assert math.isnan(jv.har_rvj_forecast(model, BASE ** 2, BASE * 0))
    assert math.isnan(jv.har_rvj_forecast(model, x ** 2, x * 0))
    assert fd.find_min_d_stationary(x)["d"] is None
    assert np.isnan(cd.aci_intervals(x)["hi"]).all()
    assert len(ml.sequential_bootstrap(np.arange(n), np.arange(n) + 1)) == n
    if n == 0:
        assert math.isnan(cd.rbf_mmd2(x, x))


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf])
def test_nonfinite_is_not_read_as_calm(bad):
    r = np.r_[BASE[:40], bad]
    res = jv.bns_jump_ratio(r)
    assert not res["jump"] and math.isnan(res["J"]) and math.isnan(res["z"])
    day = jv.bns_jump_ratio(np.vstack([BASE[:41], r]))          # 다른 날은 영향 없음
    assert math.isfinite(day["J"][0]) and math.isnan(day["J"][1])
    with pytest.raises(ValueError):
        po.garleanu_pedersen_step([0, 0], [1, 1], trade_rate=0.5, max_weight=bad)
    with pytest.raises(ValueError):
        po.garleanu_pedersen_step([0, 0], [1, 1], trade_rate=0.5, no_trade_band=bad)
    with pytest.raises(ValueError):
        cm.dual_cost_table([0.0, bad], 0.1, "etf_liquid")
    assert po.grossman_zhou_scale([1.0, bad]) == 0.0
    assert po.fractional_kelly_uncertainty(0.1, bad, 0.1) == 0.0


def test_crash_is_flagged_and_never_raises_exposure():
    assert jv.bns_jump_ratio(CRASH[40:80])["jump"]
    assert po.grossman_zhou_scale(np.cumprod(1 + CRASH[:61])) == 0.0
    R = np.tile(CRASH, (3, 1)).T                                 # 완전 동조 = 특이 공분산
    out = po.cdar_optimize(R, target_cdar=0.01, max_weight=0.2)
    assert out["weights"].sum() < 0.2 and out["cdar"] <= 0.01 + 1e-9


@pytest.mark.parametrize("fn", [po.herc_weights, po.erc_weights, po.max_diversification_weights])
def test_allocators_on_degenerate_cov(fn):
    w = fn(np.ones((4, 4)) * 1e-4, max_weight=0.2)
    assert np.isfinite(w).all() and (w >= 0).all() and (w <= 0.2 + 1e-12).all() and w.sum() <= 1
    for cov in (np.zeros((3, 3)), np.full((3, 3), np.nan), np.diag([1.0, np.inf])):
        with pytest.raises(ValueError):
            fn(cov)


def test_constant_series():
    c = np.zeros(120)
    assert math.isnan(dc.empirical_lower_tail(c, BASE))
    assert math.isnan(dc.mst_fragility(np.c_[c, BASE])["fragility"])
    assert not jv.bns_jump_ratio(c)["jump"]
    assert fd.find_min_d_stationary(c)["d"] is None


def test_zero_price_does_not_make_inf():
    idx = pd.date_range("2024-01-01", periods=120)
    px = pd.Series(100 * np.cumprod(1 + BASE), index=idx)
    broken = px.copy()
    broken.iloc[50] = 0.0
    for fut, proxy in ((broken, px), (px, broken)):
        view = fh.clean_returns("ES", fut, proxy)
        assert not np.isinf(view[["raw", "proxy", "clean"]].to_numpy(float)).any()
    out = ml.overnight_intraday(broken.to_numpy(), broken.to_numpy())
    assert not np.isinf(out["overnight"]).any() and not np.isinf(out["intraday"]).any()
