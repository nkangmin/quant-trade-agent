import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from quant_core import tda_topology as tda  # noqa: E402

SQUARE = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], dtype=float)


def circle(n):
    a = 2 * np.pi * np.arange(n) / n
    return np.column_stack((np.cos(a), np.sin(a)))


def test_embedding():
    np.testing.assert_array_equal(tda.takens_embedding(np.arange(6), 3, 2), [[0, 2, 4], [1, 3, 5]])


def test_unit_square():
    np.testing.assert_allclose(tda.persistence_h1(SQUARE), [[1.0, np.sqrt(2)]])
    np.testing.assert_allclose(tda.persistence_h0(SQUARE), [[0, 1]] * 3)


@pytest.mark.parametrize("n", [6, 12, 20])
def test_circle_one_loop(n):
    # 원 위 n 등분점: birth = 이웃 현, death = 정삼각형 급 현(k = ceil(n/3))
    chord = lambda k: 2 * np.sin(np.pi * k / n)
    np.testing.assert_allclose(tda.persistence_h1(circle(n)), [[chord(1), chord(int(np.ceil(n / 3)))]])


def test_two_separate_squares_and_no_loop():
    assert len(tda.persistence_h1(np.vstack((SQUARE, SQUARE + 10)))) == 2
    assert tda.persistence_h1(np.arange(8.0)[:, None]).shape == (0, 2)
    assert tda.persistence_h0(np.array([[0.0], [0.0], [3.0]]))[:, 1].tolist() == [0.0, 3.0]


def test_entropy_and_landscape():
    two = [[0, 2], [5, 7]]
    assert tda.persistence_entropy(two) == pytest.approx(np.log(2))
    assert tda.persistence_entropy(np.empty((0, 2))) == 0.0
    # 겹치는 막대도 전체 층 합은 텐트 합과 같다: 수치 적분과 비교
    dg = np.array([[0.0, 2.0], [0.5, 3.0]])
    t = np.linspace(0, 3, 300001)
    tents = np.maximum(0, np.minimum(t - dg[:, :1], dg[:, 1:] - t))
    layers = np.sort(tents, axis=0)
    for p in (1, 2):
        num = (np.sum(layers ** p) * (t[1] - t[0])) ** (1 / p)
        assert tda.landscape_norm(dg, p) == pytest.approx(num, rel=1e-6)


def test_early_warning_causal_prefix():
    r = np.random.default_rng(3).normal(0, 0.01, 110)
    kw = dict(window=20, baseline=30, min_history=10)
    full, part = tda.rolling_early_warning(r, **kw), tda.rolling_early_warning(r[:80], **kw)
    for k in full:
        np.testing.assert_allclose(part[k], full[k][:80])
    assert np.isfinite(full["index"][-1])
    assert np.isnan(full["index"][:28]).all()
