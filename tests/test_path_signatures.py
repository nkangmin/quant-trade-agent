import numpy as np
import pytest

from quant_core import path_signatures as ps


def _walk(n=12, d=3, seed=7):
    return np.cumsum(np.random.default_rng(seed).normal(size=(n, d)), axis=0)


def test_straight_line_is_tensor_exponential():
    v = np.array([1.0, -2.0, 0.5])
    path = np.outer([0.0, 0.2, 0.7, 1.0], v) + 3.0
    expected = np.concatenate([v, np.multiply.outer(v, v).ravel() / 2,
                               np.multiply.outer(np.multiply.outer(v, v), v).ravel() / 6])
    np.testing.assert_allclose(ps.signature(path), expected, atol=1e-12)


def test_corner_path_textbook_values():
    # 오른쪽 1, 위 1
    s = ps.signature([[0, 0], [1, 0], [1, 1]])
    np.testing.assert_allclose(s[:6], [1, 1, 0.5, 1, 0, 0.5])
    s3 = s[6:].reshape(2, 2, 2)
    np.testing.assert_allclose([s3[0, 0, 0], s3[0, 0, 1], s3[0, 1, 1], s3[1, 0, 0]], [1 / 6, 0.5, 0.5, 0])


@pytest.mark.parametrize("depth", [1, 2, 3])
def test_chen_identity(depth):
    p = _walk()
    joined = ps.chen_product(ps.signature(p[:6], depth), ps.signature(p[5:], depth), 3, depth)
    np.testing.assert_allclose(joined, ps.signature(p, depth), rtol=1e-10, atol=1e-10)


def test_shuffle_identity():
    s = ps.signature(_walk())
    s1, s2, s3 = s[:3], s[3:12].reshape(3, 3), s[12:].reshape(3, 3, 3)
    np.testing.assert_allclose(np.outer(s1, s1), s2 + s2.T, atol=1e-9)
    # i ш jk = ijk + jik + jki
    rhs = s3 + s3.transpose(1, 0, 2) + s3.transpose(2, 0, 1)
    np.testing.assert_allclose(np.einsum("i,jk->ijk", s1, s2), rhs, atol=1e-9)


def test_reparameterisation_invariance():
    p = _walk()
    fine = [p[0]]
    for a, b in zip(p[:-1], p[1:]):
        fine += [a + u * (b - a) for u in (0.1, 0.1, 0.85, 1.0)]
    np.testing.assert_allclose(ps.signature(fine), ps.signature(p), rtol=1e-10, atol=1e-10)


def test_time_augment_and_lead_lag_shapes():
    np.testing.assert_allclose(ps.time_augment([5.0, 6.0, 8.0]), [[0, 5], [0.5, 6], [1, 8]])
    np.testing.assert_allclose(ps.lead_lag([1.0, 2.0, 4.0]),
                               [[1, 1], [2, 1], [2, 2], [4, 2], [4, 4]])


def test_levy_area_sign():
    x = np.array([0.0, 1.0, 1.0, 0.0, 0.0])
    y = np.array([0.0, 0.0, 1.0, 1.0, 0.0])  # x 를 한 박자 뒤따른다
    pair = np.column_stack([x, y])
    assert ps.levy_area(pair) == pytest.approx(1.0)
    assert ps.levy_area(pair, 1, 0) == pytest.approx(-1.0)
    # lead-lag 면적 = 이차변동 / 2
    z = _walk(30, 1)
    assert ps.levy_area(ps.lead_lag(z)) == pytest.approx(np.sum(np.diff(z[:, 0]) ** 2) / 2)


@pytest.mark.parametrize("leadlag", [False, True])
def test_rolling_is_causal_and_matches_direct(leadlag):
    x = _walk(90, 2)
    full = ps.rolling_signature(x, leadlag=leadlag)
    d = 5 if leadlag else 3
    size = d + d * d + d ** 3
    assert full.shape == (90, 2 * size)
    assert np.isnan(full[:19, :size]).all() and np.isfinite(full[19:, :size]).all()
    assert np.isnan(full[:59, size:]).all() and np.isfinite(full[59:, size:]).all()
    for cut in (25, 60, 75):
        np.testing.assert_array_equal(ps.rolling_signature(x[:cut], leadlag=leadlag), full[:cut])
    seg = x[10:70]
    seg = ps.lead_lag(seg) if leadlag else seg
    np.testing.assert_allclose(full[69, size:], ps.signature(ps.time_augment(seg)))


@pytest.mark.parametrize("call", [
    lambda: ps.signature([[0.0, np.nan], [1.0, 1.0]]),
    lambda: ps.signature(np.zeros((3, 2, 2))),
    lambda: ps.signature(np.empty((0, 2))),
    lambda: ps.signature([0.0, 1.0], depth=4),
    lambda: ps.chen_product(np.zeros(3), np.zeros(3), 2, 2),
    lambda: ps.time_augment([0.0, 1.0], t=[1.0, 1.0]),
    lambda: ps.levy_area([0.0, 1.0]),
    lambda: ps.rolling_signature([0.0, 1.0], windows=(1,)),
    lambda: ps.rolling_signature([0.0, 1.0], windows=()),
])
def test_bad_input(call):
    with pytest.raises(ValueError):
        call()
