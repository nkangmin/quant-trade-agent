import numpy as np
import pandas as pd
import pytest

from quant_core import stat_econometrics as se


def _sim_hmm(T, mu, sd, A, seed=1):
    rng = np.random.default_rng(seed)
    K = len(mu)
    s = np.empty(T, int)
    s[0] = 0
    for t in range(1, T):
        s[t] = rng.choice(K, p=A[s[t - 1]])
    return rng.normal(np.array(mu)[s], np.array(sd)[s]), s


def test_hmm_recovers_states_and_filter_accuracy():
    A = np.full((3, 3), 0.025)
    np.fill_diagonal(A, 0.95)
    mu, sd = [-0.02, 0.0, 0.02], [0.01, 0.01, 0.01]
    r, s = _sim_hmm(2000, mu, sd, A)
    m = se.gaussian_hmm_fit(r, 3, 80, seed=0)
    assert np.all(np.diff(m["mu"]) > 0)
    assert np.allclose(m["mu"], mu, atol=0.004)
    post = se.hmm_filter_posterior(m, r)
    assert post.shape == (2000, 3) and np.allclose(post.sum(axis=1), 1)
    assert (post.argmax(axis=1) == s).mean() > 0.7


def test_hmm_two_state_variance_regime_and_regime4():
    A = np.array([[0.97, 0.03], [0.05, 0.95]])
    r, s = _sim_hmm(1500, [0.001, -0.002], [0.005, 0.03], A, seed=2)
    p = se.regime_posterior_4(r, n_iter=25)
    assert set(p) == {"BULL", "SIDEWAYS", "VOLATILE", "CRASH"}
    assert abs(sum(p.values()) - 1) < 1e-9
    full = se.regime_posterior_4(r, full=True, n_iter=25)
    assert np.allclose(sum(full.values()), 1)
    # 고변동 상태 구간에서 VOLATILE+CRASH 확률이 저변동 구간보다 높다
    hv = full["VOLATILE"] + full["CRASH"]
    assert hv[s == 1].mean() > hv[s == 0].mean() + 0.3


def test_bocpd_spikes_at_mean_jump():
    rng = np.random.default_rng(3)
    x = np.concatenate([rng.normal(0, 1, 150), rng.normal(4, 1, 150)])
    cp = se.bocpd(x, hazard=1 / 100, beta0=1.0)
    base = cp[20:145].mean()
    assert base < 0.15
    assert cp[150:156].max() > 0.5


def test_garch_recovers_persistence():
    rng = np.random.default_rng(4)
    T, om, al, be = 4000, 0.1, 0.1, 0.8
    r = np.empty(T)
    s2 = om / (1 - al - be)
    for t in range(T):
        r[t] = np.sqrt(s2) * rng.standard_normal()
        s2 = om + al * r[t] ** 2 + be * s2
    m = se.garch11_fit(r)
    assert abs(m["alpha"] + m["beta"] - 0.9) < 0.15
    f = se.garch11_forecast(m, 5)
    assert f.shape == (5,) and np.all(f > 0)


def test_egarch_runs_and_forecast_positive():
    rng = np.random.default_rng(5)
    r = rng.standard_normal(800) * 0.01
    m = se.egarch11_fit(r)
    f = se.egarch11_forecast(m, 3)
    assert np.all(f > 0) and abs(np.sqrt(f[0]) - 0.01) < 0.004


def test_range_vol_estimators_close_to_true_sigma():
    rng = np.random.default_rng(6)
    sigma, n, m = 0.02, 1500, 60  # 일 sigma, 일중 m 스텝
    steps = rng.normal(0, sigma / np.sqrt(m), (n, m))
    paths = 100 * np.exp(np.cumsum(steps.ravel()).reshape(n, m))
    paths = np.hstack([np.concatenate(([100.0], paths[:-1, -1]))[:, None], paths])  # 시가=전일 종가
    o, c = paths[:, 0], paths[:, -1]
    h, l = paths.max(axis=1), paths.min(axis=1)
    for est in (se.parkinson(h, l, 250)[-1], se.garman_klass(o, h, l, c, 250)[-1],
                se.yang_zhang(o, h, l, c, 250)[-1]):
        assert abs(est - sigma) / sigma < 0.25
    ew = se.ewma_vol(np.diff(np.log(c)), 0.99)
    assert abs(ew[-1] - sigma) / sigma < 0.4


def test_har_rv_fit_forecast():
    rng = np.random.default_rng(7)
    lrv = np.zeros(600)
    for t in range(1, 600):
        lrv[t] = 0.9 * lrv[t - 1] + 0.3 * rng.standard_normal()
    rv = np.exp(lrv)
    m = se.har_rv_fit(rv)
    assert m["coef"].shape == (4,) and m["r2"] > 0.2
    assert se.har_rv_forecast(m, rv) > 0


def test_engle_granger_cointegrated_vs_independent():
    rng = np.random.default_rng(8)
    n = 1000
    x = np.cumsum(rng.standard_normal(n))
    e = np.zeros(n)
    for t in range(1, n):
        e[t] = 0.5 * e[t - 1] + rng.standard_normal()
    y = 1.0 + 2.0 * x + e
    r = se.engle_granger(y, x)
    assert r["adf_stat"] < r["crit"] and r["cointegrated"] and abs(r["beta"] - 2) < 0.05
    a = np.cumsum(rng.standard_normal(n))
    b = np.cumsum(rng.standard_normal(n))
    assert not se.engle_granger(a, b)["cointegrated"]
    j = se.johansen_trace(np.column_stack([y, x]))
    assert j["rank"] >= 1
    j2 = se.johansen_trace(np.column_stack([a, b]))
    assert j2["rank"] == 0


def test_kalman_hedge_converges_and_is_causal():
    rng = np.random.default_rng(9)
    n = 1500
    x = np.cumsum(rng.standard_normal(n)) + 50
    y = 0.5 + 1.5 * x + 0.1 * rng.standard_normal(n)
    k = se.kalman_hedge_ratio(y, x)
    assert abs(k["beta"][-1] - 1.5) < 0.05
    t = 700
    k2 = se.kalman_hedge_ratio(y[:t], x[:t])
    assert k2["beta"][-1] == k["beta"][t - 1]


def test_gpd_recovers_xi_and_var_es():
    xi, beta = 0.3, 1.0
    u = np.random.default_rng(10).uniform(size=20000)
    losses = beta / xi * ((1 - u) ** (-xi) - 1)  # 순수 파레토 꼬리
    m = se.pot_gpd_fit(losses, 0.95)
    assert abs(m["xi"] - xi) < 0.15
    r = se.evt_var_es(losses, 0.99, 0.95)
    true_var = beta / xi * (0.01 ** (-xi) - 1)
    assert abs(r["var"] - true_var) / true_var < 0.15 and r["es"] > r["var"]


def test_purged_kfold_no_overlap_and_embargo():
    n, k, hold = 200, 5, 7
    le = np.minimum(np.arange(n) + hold, n - 1)
    folds = se.purged_kfold_indices(n, k, le, 0.02)
    emb = int(np.ceil(n * 0.02))
    assert len(folds) == k
    for tr, te in folds:
        a, tmax = te[0], max(te[-1], le[te].max())
        assert len(np.intersect1d(tr, te)) == 0
        for i in tr:
            assert not (i <= tmax and le[i] >= a)  # 라벨 구간 비중첩
            assert not (tmax < i <= tmax + emb)  # 엠바고
        assert len(tr) > 0.5 * n


def test_cross_sectional_features_and_meta_label():
    rng = np.random.default_rng(11)
    T, N = 150, 12
    P = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, 0.01, (T, N)), axis=0)))
    V = pd.DataFrame(rng.uniform(1e5, 2e5, (T, N)))
    f = se.cross_sectional_features(P, V)
    assert set(f) == {"mom", "rev", "vol", "amihud", "volz"}
    row = f["mom"].iloc[-1]
    assert abs(row.mean()) < 1e-9 and abs(row.std(ddof=0) - 1) < 1e-9
    # 인과: 미래 행을 잘라도 같은 날 값 동일
    f2 = se.cross_sectional_features(P.iloc[:100], V.iloc[:100])
    for k in f:
        np.testing.assert_allclose(f2[k].iloc[-1].to_numpy(), f[k].iloc[99].to_numpy(), equal_nan=True)

    n = 600
    X = rng.standard_normal((n, 3))
    side = rng.choice([-1, 1], n)
    outcome = side * (X[:, 0] * 1.5 + rng.standard_normal(n))
    res = se.meta_label_fit_predict(X, side, outcome, k=5, embargo_frac=0.01)
    p, y = res["proba"], res["meta_y"]
    assert np.all((p > 0) & (p < 1))
    acc = ((p > 0.5) == (y > 0.5)).mean()
    assert acc > 0.62


def test_causal_invariance():
    rng = np.random.default_rng(12)
    r = rng.normal(0, 0.01, 400)
    t = 250
    m = se.gaussian_hmm_fit(r[:200], 2, 30)
    np.testing.assert_allclose(se.hmm_filter_posterior(m, r[:t])[-1], se.hmm_filter_posterior(m, r)[t - 1])
    assert se.ewma_vol(r[:t])[-1] == pytest.approx(se.ewma_vol(r)[t - 1], rel=1e-12)
    h = 100 * np.exp(np.cumsum(r)) * 1.01
    l = h / 1.02
    a, b = se.parkinson(h[:t], l[:t], 20)[-1], se.parkinson(h, l, 20)[t - 1]
    assert a == pytest.approx(b, rel=1e-12)
    x = rng.normal(0, 1, 300)
    assert se.bocpd(x[:t])[-1] == pytest.approx(se.bocpd(x)[t - 1], rel=1e-9)
