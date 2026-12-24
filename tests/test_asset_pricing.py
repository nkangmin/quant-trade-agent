import numpy as np
import pytest

from scripts.quant_core import asset_pricing as ap

rng = np.random.default_rng(7)
F = rng.normal([0.01, 0.005], [0.04, 0.02], (600, 2))


def test_sdf_prices_its_own_factors():
    _, m = ap.sdf_weights(F)
    assert ap.hj_distance(m, F) < 1e-12
    assert ap.hj_distance(np.ones(len(F)), F) > 0.1  # 위험중립 SDF 는 프리미엄을 못 맞춘다


def test_sdf_alpha_equals_spanning_intercept():
    r = 0.003 + F @ [0.5, -0.2] + rng.normal(0, 0.01, len(F))
    icpt = np.linalg.lstsq(np.column_stack([np.ones(len(F)), F]), r, rcond=None)[0][0]
    out = ap.sdf_alpha(r, F)
    assert out["alpha"] == pytest.approx(icpt, abs=1e-12) and out["t_iid"] > 3
    assert abs(ap.sdf_alpha(F @ [1.0, 1.0], F)["alpha"]) < 1e-12


def test_ipca_recovers_loading_space():
    true = np.linalg.qr(rng.normal(size=(4, 2)))[0]
    Z = rng.normal(size=(120, 50, 4))
    f = rng.normal(0, 0.05, (120, 2))
    R = np.einsum("tia,ak,tk->ti", Z, true, f) + rng.normal(0, 0.005, (120, 50))
    out = ap.ipca(R, Z, 2)
    g = out["gamma"]
    assert out["converged"] and np.linalg.norm(g @ g.T - true @ true.T) < 0.02
    assert out["r2"] > 0.95


def test_nss_recovers_curve_and_skips_gaps():
    tau = np.array([0.25, 0.5, 1, 2, 3, 5, 7, 10, 20, 30])
    grid = [0.5, 1.5, 4.0]
    y = ap.nss_loadings(tau, 0.5, 4.0) @ [4.0, -1.0, 0.5, 0.8]
    y[3] = np.nan
    out = ap.fit_nss(tau, y, grid)
    assert (out["lambda1"], out["lambda2"]) == (0.5, 4.0) and out["rmse"] < 1e-10
    assert out["level"] == pytest.approx(4.0) and out["slope"] == pytest.approx(-1.0)


def test_carry_sign_and_bad_input():
    assert ap.futures_carry(101, 100, 365) == pytest.approx(0.01)
    with pytest.raises(ValueError):
        ap.futures_carry(0, 100, 30)
    with pytest.raises(ValueError):
        ap.sdf_weights(np.array([[np.nan], [1.0], [2.0]]))


def test_guards_ridge_and_grid_order():
    b, _ = ap.sdf_weights(F, ridge=0.1)
    assert b == pytest.approx(np.linalg.solve(np.cov(F.T, ddof=0) + 0.1 * np.eye(2), F.mean(0)))
    tau = np.array([0.25, 0.5, 1, 2, 5, 10, 30])
    y = ap.nss_loadings(tau, 0.5, 4.0) @ [4.0, -1.0, 0.5, 0.8]
    out = ap.fit_nss(tau, y, [4.0, 1.5, 0.5])
    assert out["lambda1"] < out["lambda2"]
    for bad in (lambda: ap.sdf_weights(F, ridge=-1), lambda: ap.futures_carry(np.inf, 100, 30),
                lambda: ap.fit_nss(np.r_[np.nan, tau[1:]], y), lambda: ap.sdf_alpha(F[1:, 0], F),
                lambda: ap.ipca(np.zeros((10, 5)), np.ones((10, 5, 2)), 1)):
        with pytest.raises(ValueError):
            bad()
