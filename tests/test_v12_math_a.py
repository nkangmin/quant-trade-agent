import numpy as np
import pytest

from quant_core import dependence_copula as dc
from quant_core import fracdiff as fd
from quant_core import jump_and_vol as jv


def _rng():
    return np.random.default_rng(7)


def _prefix(fn, *arrs, cuts=(90, 200, 299)):
    full = fn(*arrs)
    for c in cuts:
        np.testing.assert_allclose(fn(*[a[:c] for a in arrs]), full[:c], rtol=1e-10, atol=1e-12, equal_nan=True)


def test_fracdiff():
    x = np.cumsum(_rng().normal(size=1500))
    np.testing.assert_allclose(fd.fracdiff_ffd(x, 1.0)[1:], np.diff(x))
    np.testing.assert_allclose(fd.fracdiff_ffd(x, 0.0), x)
    _prefix(lambda a: fd.fracdiff_ffd(a, 0.4, thresh=1e-3), x[:300])
    res = fd.find_min_d_stationary(x, thresh=1e-3)
    assert res["passed"] and 0 < res["d"] <= 1
    assert fd.find_min_d_stationary(_rng().normal(size=500))["d"] == 0.0


def test_jumps_and_semivariance():
    r = _rng().normal(0, 0.001, (200, 390))
    r[5, 100] += 0.03
    res = jv.bns_jump_ratio(r)
    assert res["jump"][5] and res["J"][5] == pytest.approx(9e-4, rel=0.3)
    assert res["jump"].sum() <= 3
    assert np.mean(jv.bipower_var(r[6:]) / jv.realized_var(r[6:])) == pytest.approx(1, abs=0.03)
    np.testing.assert_allclose(jv.rs_up(r) + jv.rs_down(r), jv.realized_var(r))
    assert jv.bns_jump_ratio(np.zeros(50))["z"] == 0


def test_vrp_units_and_prefix():
    rv = np.full(300, 0.2 ** 2 / 252)
    np.testing.assert_allclose(jv.vrp(np.full(300, 25.0), rv)[21:], 0.25 ** 2 - 0.2 ** 2)
    g = _rng()
    x = g.normal(size=300)
    v = np.exp(g.normal(-9, 0.5, 300))
    _prefix(lambda a, b: jv.vrp(a, b), 20 + x, v)
    _prefix(jv.vol_of_vol, v)
    _prefix(jv.rolling_skew, x)
    _prefix(jv.rolling_kurtosis, x)


def test_har_rvj():
    g = _rng()
    j = np.where(g.random(300) < 0.1, 1e-4, 0.0)
    rv = np.full(300, 1e-4)
    for t in range(22, 299):
        rv[t + 1] = 2e-5 + 0.3 * rv[t] + 0.2 * rv[t - 4:t + 1].mean() + 0.2 * rv[t - 21:t + 1].mean() + 0.5 * j[t]
    np.testing.assert_allclose(jv.har_rvj_fit(rv, j)["coef"][[1, 4]], [0.3, 0.5], rtol=0.05)
    noisy = rv * np.exp(g.normal(0, 0.3, 300))
    _prefix(jv.har_rvj_walk_forward, noisy, j)
    wf = jv.har_rvj_walk_forward(noisy, j)
    m = jv.har_rvj_fit(noisy[:200], j[:200])
    assert wf[199] == pytest.approx(jv.har_rvj_forecast(m, noisy[:200], j[:200]), rel=1e-6)


def test_tail_dependence():
    g = _rng()
    z = g.multivariate_normal([0, 0], [[1, .7], [.7, 1]], 3000) / np.sqrt(g.chisquare(3, 3000) / 3)[:, None]
    x, y = z.T
    t = dc.student_t_lower_tail(x, y)
    assert t["nu"] <= 6 and 0.3 < t["lambda_L"] < 0.6
    assert 0.3 < dc.empirical_lower_tail(x, y) < 0.7
    assert dc.clayton_lower_tail(x, y)["lambda_L"] > 0.4
    assert dc.clayton_lower_tail(x, -y)["lambda_L"] == 0
    assert dc.empirical_lower_tail(x, x) == pytest.approx(1, abs=0.02)
    _prefix(lambda a, b: dc.rolling_lower_tail(a, b, 80), x[:300], y[:300])


def test_mst():
    g = _rng()
    iid = g.normal(size=(300, 6))
    tight = iid[:, :1] + 0.1 * iid
    assert dc.mst_fragility(tight)["fragility"] > 0.8 > 0.3 > dc.mst_fragility(iid)["fragility"]
    res = dc.mst_fragility(tight)
    assert len(res["edges"]) == 5 and res["avg_path_length"] > 0
    assert dc.mst_fragility(np.column_stack([iid[:, 0]] * 3))["fragility"] == pytest.approx(1, abs=1e-6)
    _prefix(dc.rolling_mst_fragility, iid)


def test_hawkes_contagion():
    g = _rng()
    mu, a, beta = np.array([0.05, 0.05]), np.array([[0.1, 0.0], [0.5, 0.1]]), 1.0
    n = np.zeros((6000, 2))
    S = np.zeros(2)
    for t in range(6000):
        n[t] = g.poisson(mu + a @ S)
        S = np.exp(-beta) * (S + n[t])
    fit = dc.hawkes_contagion_fit(n, beta)
    assert fit["alpha"][1, 0] == pytest.approx(0.5, abs=0.12) and fit["alpha"][0, 1] < 0.08
    out = dc.hawkes_contagion(n, mu, a, beta)
    assert out["spectral_radius"] < 1 and out["cross"][:, 0].max() == 0 and out["cross"][:, 1].max() > 0
    _prefix(lambda e: dc.hawkes_contagion(e, mu, a, beta)["intensity"], n[:300])
