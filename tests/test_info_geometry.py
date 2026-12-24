import math

import numpy as np
import pytest

from quant_core import info_geometry as ig


def _spd(rng, p=3):
    A = rng.normal(size=(p, p))
    return A @ A.T + 0.5 * np.eye(p)


def _gauss(rng):
    return rng.normal(size=3), _spd(rng)


def test_hand_values():
    assert ig.fisher_rao_1d(0, 1, 0, math.e) == pytest.approx(math.sqrt(2))
    assert ig.fisher_rao_1d(0, 1, 1, 1) == pytest.approx(math.sqrt(2) * math.acosh(1.25))
    assert ig.spd_distance(np.eye(2), math.e * np.eye(2)) == pytest.approx(math.sqrt(2))
    assert ig.fisher_rao_same_mean(1.0, math.e ** 2) == pytest.approx(ig.fisher_rao_1d(0, 1, 0, math.e))
    # KL 합: 0.5*(4 + 1/4 - 2) + 0.5*1*(1 + 1/4)
    assert ig.jeffreys_divergence(0, 1, 1, 4) == pytest.approx(1.75)
    # W2^2 = |dmu|^2 + (1-2)^2 + (3-1)^2
    assert ig.bures_wasserstein2([0, 0], np.diag([1, 9]), [2, 0], np.diag([4, 1])) == pytest.approx(3.0)
    assert ig.fisher_rao_approx(0, 1, 3, 1) == pytest.approx(3.0)


def test_identity_and_symmetry():
    rng = np.random.default_rng(0)
    (m1, S1), (m2, S2) = _gauss(rng), _gauss(rng)
    for f in (ig.fisher_rao_approx, ig.jeffreys_divergence, ig.bures_wasserstein2):
        assert f(m1, S1, m2, S2) == pytest.approx(f(m2, S2, m1, S1))
        assert f(m1, S1, m1, S1) == pytest.approx(0, abs=1e-7)
    assert ig.spd_distance(S1, S2) == pytest.approx(ig.spd_distance(S2, S1))
    assert ig.fisher_rao_1d(1, 2, 3, 4) == pytest.approx(ig.fisher_rao_1d(3, 4, 1, 2))


def test_triangle_inequality_for_true_metrics():
    rng = np.random.default_rng(1)
    for _ in range(100):
        (ma, A), (mb, B), (mc, C) = _gauss(rng), _gauss(rng), _gauss(rng)
        assert ig.spd_distance(A, C) <= ig.spd_distance(A, B) + ig.spd_distance(B, C) + 1e-9
        assert ig.bures_wasserstein2(ma, A, mc, C) <= (
            ig.bures_wasserstein2(ma, A, mb, B) + ig.bures_wasserstein2(mb, B, mc, C) + 1e-9)
        x, y, z = [(rng.normal(), rng.uniform(0.1, 3)) for _ in range(3)]
        assert ig.fisher_rao_1d(*x, *z) <= ig.fisher_rao_1d(*x, *y) + ig.fisher_rao_1d(*y, *z) + 1e-9


def test_affine_invariance():
    rng = np.random.default_rng(2)
    (m1, S1), (m2, S2) = _gauss(rng), _gauss(rng)
    A, b = rng.normal(size=(3, 3)) + 3 * np.eye(3), rng.normal(size=3)
    t = (A @ m1 + b, A @ S1 @ A.T, A @ m2 + b, A @ S2 @ A.T)
    for f in (ig.fisher_rao_approx, ig.jeffreys_divergence):
        assert f(*t) == pytest.approx(f(m1, S1, m2, S2), rel=1e-8)
    assert ig.spd_distance(t[1], t[3]) == pytest.approx(ig.spd_distance(S1, S2), rel=1e-8)
    assert ig.fisher_rao_1d(5, 6, 11, 3) == pytest.approx(ig.fisher_rao_1d(1, 2, 3, 1))  # y = 3x+2
    Q = np.linalg.qr(rng.normal(size=(3, 3)))[0]  # W2 는 강체변환에만 불변
    assert ig.bures_wasserstein2(Q @ m1 + b, Q @ S1 @ Q.T, Q @ m2 + b, Q @ S2 @ Q.T) == pytest.approx(
        ig.bures_wasserstein2(m1, S1, m2, S2))


def test_singular_and_invalid_covariance():
    S = np.ones((2, 2))
    assert ig.bures_wasserstein2([0, 0], S, [0, 0], S) == pytest.approx(0, abs=1e-7)
    assert ig.bures_wasserstein2([0, 0], np.zeros((2, 2)), [0, 0], np.eye(2)) == pytest.approx(math.sqrt(2))
    for call in (lambda: ig.spd_distance(S, np.eye(2)),
                 lambda: ig.jeffreys_divergence([0, 0], np.eye(2), [0, 0], S),
                 lambda: ig.fisher_rao_approx([0, 0], S, [0, 0], np.eye(2)),
                 lambda: ig.bures_wasserstein2([0, 0], [[1, 2], [2, 1]], [0, 0], np.eye(2)),
                 lambda: ig.spd_distance([[1, 0.5], [0, 1]], np.eye(2)),
                 lambda: ig.fisher_rao_1d(0, 0, 0, 1)):
        with pytest.raises(ValueError):
            call()
    # 작은 단위(수익률 분산)는 특이로 오판하지 않는다
    assert ig.spd_distance(np.diag([1e-14, 1.0]), np.diag([1e-14, 1.0])) == pytest.approx(0, abs=1e-8)


@pytest.mark.parametrize("metric", ["bw2", "jeffreys", "fisher_approx"])
def test_rolling_causal_and_detects_break(metric):
    rng = np.random.default_rng(3)
    X = rng.normal(0, 0.01, size=(200, 3))
    X[120:] *= 4
    s = ig.rolling_break_score(X, 30, metric)
    assert np.isnan(s[:59]).all() and np.isfinite(s[59:]).all()
    assert 120 <= np.nanargmax(s) < 180
    Y = X.copy()
    Y[101:] = rng.normal(5, 2, size=Y[101:].shape)
    np.testing.assert_allclose(s[:101], ig.rolling_break_score(Y, 30, metric)[:101], rtol=1e-12)  # BLAS 정렬에 따른 ULP 차이 허용
    np.testing.assert_allclose(s[:101], ig.rolling_break_score(X[:101], 30, metric), rtol=1e-12)  # BLAS 정렬에 따른 ULP 차이 허용


def test_rolling_singular_window_and_1d():
    X = np.random.default_rng(4).normal(size=(40, 2))
    X[:, 1] = 0.0
    assert np.isnan(ig.rolling_break_score(X, 10, "jeffreys")).all()
    assert np.isfinite(ig.rolling_break_score(X, 10, "bw2")[19:]).all()
    assert np.isfinite(ig.rolling_break_score(X[:, 0], 10)[19:]).all()
    with pytest.raises(ValueError):
        ig.rolling_break_score(X, 1)
