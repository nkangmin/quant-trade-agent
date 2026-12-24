import numpy as np
import pytest

from quant_core import alpha_ml_core as ml
from quant_core import conformal_drift as cd

RNG = np.random.default_rng(7)
T, N = 320, 12
RET = RNG.normal(0, 0.01, (T, N))
MKT = RET.mean(1)
CLOSE = 100 * np.exp(np.cumsum(RET, 0))


def prefix(fn, cut, *arrays):
    """미래를 잘라내도(그리고 바꿔도) 과거 출력은 같아야 한다."""
    full = fn(*arrays)
    part = fn(*[a[:cut] for a in arrays])
    for k in (full if isinstance(full, dict) else [None]):
        f, p = (full, part) if k is None else (full[k], part[k])
        np.testing.assert_allclose(np.asarray(f, float)[:cut], np.asarray(p, float), rtol=1e-8, atol=1e-10)


def test_aci_prefix_and_coverage():
    y = np.random.default_rng(1).standard_t(4, 1500) * 0.01
    prefix(lambda v: cd.aci_intervals(v, horizon=3), 900, y)
    r = cd.aci_intervals(y)
    ok = np.isfinite(r["lo"])
    cover = np.mean((y[ok] >= r["lo"][ok]) & (y[ok] <= r["hi"][ok]))
    assert abs(cover - 0.9) < 0.03
    y2 = y.copy()
    y2[1000] = 9.0                       # y[t] 는 자기 구간에 영향이 없다
    assert cd.aci_intervals(y2)["hi"][1000] == r["hi"][1000]


def test_drift_detects_shift_and_prefix():
    g = np.random.default_rng(2)
    x = np.concatenate([g.normal(0, 1, 500), g.normal(3, 1, 150)])
    f = lambda v: cd.drift_detector(v, ref=120, test=40, calib=200)
    r = f(x)
    assert r["drift"][530:560].all()
    prefix(f, 480, x)
    assert cd.rbf_mmd2(x[:100], x[100:200]) < 0.05 < cd.rbf_mmd2(x[:100], x[500:600])


def test_triple_barrier_values_and_prefix():
    c = np.array([100, 101, 100, 101, 100, 120, 100.0])
    r = ml.triple_barrier(c, 2, up=2, dn=2, vol_span=2)
    assert r["label"][4] == 1 and r["t1"][4] == 5
    assert np.isnan(r["label"][6]) and r["t1"][6] == -1
    full = ml.triple_barrier(CLOSE, 5)
    part = ml.triple_barrier(CLOSE[:200], 5)
    done = part["t1"] >= 0
    for k in full:
        np.testing.assert_allclose(full[k][:200][done], part[k][done])
    assert (part["t1"][done] < 200).all()


def test_uniqueness_and_bootstrap():
    np.testing.assert_allclose(ml.uniqueness_weights([0, 0, 5], [2, 2, 6]), [0.5, 0.5, 1.0])
    d = ml.sequential_bootstrap([0, 0, 0, 10], [5, 5, 5, 15], size=400, seed=1)
    assert np.mean(d == 3) > 0.3
    with pytest.raises(ValueError):
        ml.uniqueness_weights([1], [1])


def test_residualize_momentum_overnight_prefix():
    sector = np.arange(N) % 3
    size = np.log(CLOSE)
    prefix(lambda r, m, s: ml.residualize(r, m, sector, s, window=40), 200, RET, MKT, size)
    res = ml.residualize(RET, MKT, sector, size, window=40, ridge=0.0)["resid"]
    np.testing.assert_allclose(res[100:][:, sector == 0].mean(1), 0, atol=1e-10)
    f = lambda r, m: ml.residual_momentum(r, m, reg_window=120, lookback=60, skip=10)
    prefix(f, 220, RET, MKT)
    assert np.isfinite(f(RET, MKT)[150]).all()
    opens = CLOSE * (1 + RNG.normal(0, 0.003, CLOSE.shape))
    prefix(ml.overnight_intraday, 200, opens, CLOSE)
    d = ml.overnight_intraday(opens, CLOSE)
    np.testing.assert_allclose((1 + d["overnight"][1:]) * (1 + d["intraday"][1:]), CLOSE[1:] / CLOSE[:-1])


def test_purged_kfold_no_overlap():
    times = np.repeat(np.arange(100), 3)
    for tr, te in ml.purged_kfold(times, 5, 4, embargo=3):
        a, b = times[te].min(), times[te].max()
        s = times[tr]
        assert not ((s + 5 >= a) & (s <= b + 5 + 3)).any()


def test_solvers_recover_signal():
    g = np.random.default_rng(3)
    X = g.normal(size=(2000, 4))
    y = X @ [1.0, -0.5, 0, 0] + 0.1 * g.normal(size=2000)
    w = np.ones(2000)
    for f in ml.EnsembleRanker.BASE:
        np.testing.assert_allclose(f(X, y, w)[1:], [1, -0.5, 0, 0], atol=0.03)
    b = ml.fit_logistic(X, (y > 0).astype(float), w, l2=1e-3)
    assert b[1] > 1 and b[2] < -0.5


def _panel():
    g = np.random.default_rng(4)
    F = g.normal(size=(260, 20, 3))
    fwd = 0.02 * F[:, :, 0] + 0.02 * g.normal(size=(260, 20))
    return F, fwd


def test_walk_forward_signal_causal_prefix():
    F, fwd = _panel()
    kw = dict(horizon=5, min_train=100, refit=20)
    s = ml.walk_forward_scores(F, fwd, **kw)
    first = 100 + 5
    assert np.isnan(s[:first]).all() and np.isfinite(s[first:]).all()
    assert np.corrcoef(s[first:].ravel(), fwd[first:].ravel())[0, 1] > 0.4
    np.testing.assert_allclose(s[:200], ml.walk_forward_scores(F[:200], fwd[:200], **kw))
    k = first + 4 * 20                      # 재학습일: k 시점에 미확정인 라벨(s >= k-5)을 오염
    bad = fwd.copy()
    bad[k - 5:] = np.random.default_rng(9).normal(size=bad[k - 5:].shape)
    np.testing.assert_allclose(ml.walk_forward_scores(F, bad, **kw)[:k + 20], s[:k + 20])
