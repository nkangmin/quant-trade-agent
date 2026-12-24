"""quant_core 리뷰 결함 회귀 테스트(fail-closed)."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from quant_core import alpha_ml_core as ml, conformal_drift as cd, cost_models as cm  # noqa: E402
from quant_core import dependence_copula as dc, portfolio_opt as po  # noqa: E402

RNG = np.random.default_rng(0)


def test_mst_identical_assets_keep_edges():
    x = np.tile([1.0, -1.0, 1.0, -1.0], 10)          # rho 가 정확히 1 → 거리 0
    res = dc.mst_fragility(np.column_stack([x, x, x]))
    assert len(res["edges"]) == 2 and res["fragility"] == pytest.approx(1, abs=1e-6)
    assert np.isnan(dc.mst_fragility(np.column_stack([x, np.ones(40)]))["fragility"])


def test_tail_dependence_small_n_is_nan():
    x = RNG.normal(size=20)
    assert np.isnan(dc.empirical_lower_tail(x, x))
    assert np.isnan(dc.student_t_lower_tail(x, x)["lambda_L"])
    assert np.isnan(dc.clayton_lower_tail(x, x)["lambda_L"])
    assert np.isnan(dc.rolling_lower_tail(x, x, window=10)).all()


def test_cvar_infeasible_never_silently_overweights():
    R = RNG.normal(0, 0.02, size=(200, 4))
    with pytest.raises(ValueError):                  # 상한 합 < 1: 전액 투자 불가
        po.cvar_optimize(R, max_weight=0.2)
    out = po.cvar_optimize(R, target_cvar=0.005)
    assert out["mode"] == "target_infeasible_min_cvar" and out["cvar"] <= 0.005 + 1e-9
    assert not po.cvar_optimize(R, target_cvar=-1.0)["weights"].any()


def test_nan_inputs_fail_closed():
    bad = np.zeros((50, 2))
    bad[3, 0] = np.nan
    with pytest.raises(ValueError):
        po.cvar_optimize(bad)
    with pytest.raises(ValueError):
        dc.hawkes_contagion(bad, [0.1, 0.1], np.eye(2) * 0.1, 1.0)
    with pytest.raises(ValueError):
        ml.EnsembleRanker().fit(bad, np.zeros(50), np.arange(50), 1)
    assert np.isnan(cd.rbf_mmd2(bad, bad))


def test_label_and_regression_window_edges():
    c = 100 * np.cumprod(1 + RNG.normal(0, 0.01, 60))
    c[40] = np.nan
    r = ml.triple_barrier(c, 5, up=50, dn=50)
    assert np.isnan(r["label"][35:40]).all() and r["t1"][37] == -1
    with pytest.raises(ValueError):
        ml.residual_momentum(np.zeros((50, 2)), np.zeros(50), reg_window=20, lookback=30, skip=5)
    with pytest.raises(ValueError):
        ml.uniqueness_weights([np.nan], [2])


def test_drift_and_cost_edges():
    with pytest.raises(ValueError):
        cd.aci_intervals(np.zeros(10), min_obs=0)
    with pytest.raises(ValueError):                  # 음수 gap 은 미래를 본다
        cd.drift_detector(np.zeros(100), gap=-1)
    for call in (lambda: cm.futures_one_way_bps(np.nan, 50, 0.25, 2.5),
                 lambda: cm.sqrt_impact_bps(np.nan, 100, 0.02),
                 lambda: cm.borrow_cost(np.nan, "mid_cap"),
                 lambda: cm.dual_cost_table([np.nan], 0.0, "mid_cap")):
        with pytest.raises(ValueError):
            call()


def test_review_index_mismatch_rejected():
    import pandas as pd
    import pytest
    from quant_core.microstructure_daily import corwin_schultz

    a, b = pd.Series([2.0] * 30), pd.Series([1.0] * 30, index=range(1, 31))
    with pytest.raises(ValueError):
        corwin_schultz(a, b, b)
