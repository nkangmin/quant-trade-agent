import numpy as np
import pytest

from quant_core import causal_stats as cs


def test_ccm_detects_direction_on_coupled_logistic_maps():
    n = 600
    x, y = np.empty(n), np.empty(n)
    x[0], y[0] = 0.4, 0.2
    for t in range(n - 1):
        x[t + 1] = x[t] * (3.8 - 3.8 * x[t])
        y[t + 1] = y[t] * (3.5 - 3.5 * y[t] - 0.1 * x[t])
    res = cs.convergent_cross_mapping(x[100:], y[100:], E=2)
    assert res["x_to_y"][-1] > 0.85
    assert res["x_to_y"][-1] - res["y_to_x"][-1] > 0.2
    assert res["x_to_y"][-1] - res["x_to_y"][0] > 0.1  # 수렴


def test_dml_recovers_effect_under_confounding():
    rng = np.random.default_rng(1)
    n = 3000
    X = rng.standard_normal((n, 5))
    d = X @ [1.0, -0.5, 0.3, 0, 0] + rng.standard_normal(n)
    y = 0.7 * d + X @ [2.0, 1.0, -1.0, 0.5, 0] + rng.standard_normal(n)
    naive = np.polyfit(d, y, 1)[0]
    res = cs.dml_partial_linear(y, d, X)
    assert abs(naive - 0.7) > 0.3
    assert abs(res["theta"] - 0.7) < 3 * res["se"]
    assert 0.01 < res["se"] < 0.03


def test_shift_p_still_detects_real_effects():
    rng = np.random.default_rng(3)
    X = rng.standard_normal((600, 2))
    d = X[:, 0] + rng.standard_normal(600)
    y = 0.5 * d + X[:, 0] + rng.standard_normal(600)
    assert cs.dml_partial_linear(y, d, X)["p"] <= 0.01
    x, z = np.empty(400), np.empty(400)
    x[0], z[0] = 0.4, 0.2
    for t in range(399):
        x[t + 1] = x[t] * (3.8 - 3.8 * x[t])
        z[t + 1] = z[t] * (3.5 - 3.5 * z[t] - 0.1 * x[t])
    assert cs.convergent_cross_mapping(x, z, E=3, n_samples=1)["p_x_to_y"] <= 0.01


def test_shift_p_detects_effect_of_persistent_treatment():
    rng = np.random.default_rng(5)
    d = np.zeros(600)
    for t in range(1, 600):
        d[t] = 0.95 * d[t - 1] + rng.standard_normal()
    y = 0.5 * d + rng.standard_normal(600)
    assert cs.dml_partial_linear(y, d, rng.standard_normal((600, 1)))["p"] <= 0.01


def test_dml_unidentified_treatment_raises():
    X = np.arange(200.0)[:, None]
    with pytest.raises(ValueError):
        cs.dml_partial_linear(np.ones(200), np.ones(200), X)


def _sim_sv(n=800, mu=-9.0, phi=0.97, se=0.2, nu=8.0, seed=3):
    rng = np.random.default_rng(seed)
    h = np.full(n, mu)
    for t in range(1, n):
        h[t] = mu + phi * (h[t - 1] - mu) + se * rng.standard_normal()
    r = np.exp(h / 2) * rng.standard_t(nu, n) * np.sqrt((nu - 2) / nu)
    return r, np.exp(h / 2)


def test_particle_filter_tracks_vol_and_is_causal():
    r, vol = _sim_sv()
    kw = dict(mu=-9.0, phi=0.97, sigma_eta=0.2, nu=8.0, n_particles=1000)
    res = cs.sv_particle_filter(r, **kw)
    assert np.corrcoef(res["vol"], vol)[0, 1] > 0.6
    assert np.mean((res["vol"] - vol) ** 2) < 0.7 * np.mean((vol - vol.mean()) ** 2)
    changed = r.copy()
    changed[400:] *= 10
    for other in (cs.sv_particle_filter(r[:400], **kw), cs.sv_particle_filter(changed, **kw)):
        np.testing.assert_array_equal(res["vol"][:400], other["vol"][:400])
        np.testing.assert_array_equal(res["vol_pred"][:400], other["vol_pred"][:400])
    np.testing.assert_array_equal(res["vol_pred"][:401], cs.sv_particle_filter(changed, **kw)["vol_pred"][:401])
    gap = r[:50].copy()
    gap[10] = np.nan
    assert np.isfinite(cs.sv_particle_filter(gap, **kw)["vol"]).all()


def test_james_stein_beats_raw_means_in_mse():
    rng = np.random.default_rng(4)
    truth = rng.normal(0.0, 0.5, 20)
    raw = js = 0.0
    for _ in range(500):
        obs = truth + rng.standard_normal(20)
        raw += np.mean((obs - truth) ** 2)
        js += np.mean((cs.james_stein(obs, 1.0) - truth) ** 2)
    assert js < 0.6 * raw
    np.testing.assert_allclose(cs.james_stein([1, 1.1, 0.9, 1], 100.0), 1.0)  # 양의 부분


def test_hill_and_pickands_recover_pareto():
    rng = np.random.default_rng(5)
    x = rng.pareto(3.0, 100_000) + 1.0
    assert abs(cs.hill_estimator(x, 2000) - 3.0) < 0.25
    assert abs(cs.pickands_estimator(x, 2000) - 1 / 3) < 0.15
    with pytest.raises(ValueError):
        cs.hill_estimator(-x, 10)
    with pytest.raises(ValueError):
        cs.pickands_estimator(x[:100], 26)


def test_dml_overlapping_label_rejects_y_lags():
    rng = np.random.default_rng(0)
    y, d, X = rng.standard_normal(300), rng.standard_normal(300), rng.standard_normal((300, 1))
    with pytest.raises(ValueError, match="label_horizon"):
        cs.dml_partial_linear(y, d, X, label_horizon=5)
    assert cs.dml_partial_linear(y, d, X, label_horizon=5, lags=0)["n"] > 0
    for bad in ({"gap": 2}, {"hac_lags": 1}):
        with pytest.raises(ValueError, match="label_horizon"):
            cs.dml_partial_linear(y, d, X, label_horizon=5, lags=0, **bad)


def test_dml_residuals_ignore_later_rows_of_fold():
    rng = np.random.default_rng(3)
    y, d, X = rng.standard_normal(600), rng.standard_normal(600), rng.standard_normal((600, 2))
    base = cs.dml_partial_linear(y, d, X)
    y2, d2, X2 = y.copy(), d.copy(), X.copy()
    y2[560:] += 50
    d2[560:] -= 30
    X2[560:] *= 4
    changed = cs.dml_partial_linear(y2, d2, X2)
    k = base["u"].size - (600 - 560)  # u, v 는 첫 학습 블록 뒤부터
    for key in ("u", "v"):
        np.testing.assert_array_equal(base[key][:k], changed[key][:k])


def test_past_center_ignores_future_rows():
    from quant_core.causal_stats import _past_center
    import numpy as np
    x = np.arange(50.0) ** 1.5
    y = x.copy()
    y[30:] += 1e3
    for h in (1, 3):
        assert np.array_equal(_past_center(x, h)[:30], _past_center(y, h)[:30])


def test_dml_flags_small_sample():
    g = np.random.default_rng(1)
    for n, small in ((cs.DML_MIN_N - 1, True), (cs.DML_MIN_N, False)):
        res = cs.dml_partial_linear(g.normal(size=n), g.normal(size=n), g.normal(size=n))
        assert res["small_sample"] is small
