import math
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from quant_core import rough_vol as rv  # noqa: E402


def _fbm(H, n, seed):
    """fGn(촐레스키)의 누적합 = fBm."""
    k = np.arange(n, dtype=float)
    g = 0.5 * ((k + 1) ** (2 * H) - 2 * k ** (2 * H) + np.abs(k - 1) ** (2 * H))
    L = np.linalg.cholesky(g[np.abs(k[:, None] - k[None, :]).astype(int)])
    return np.cumsum(L @ np.random.default_rng(seed).standard_normal(n))


@pytest.mark.parametrize("H", [0.1, 0.5])
def test_recovers_hurst(H):
    assert rv.estimate_hurst(_fbm(H, 3000, 1)) == pytest.approx(H, abs=0.04)


def test_noise_biases_hurst_down():
    x = _fbm(0.4, 3000, 2)
    noisy = x + np.random.default_rng(3).normal(0, 1.0, len(x))
    assert rv.estimate_hurst(noisy) < rv.estimate_hurst(x) - 0.1


@pytest.mark.parametrize("h", [1, 5])
def test_forecast_is_causal(h):
    x = _fbm(0.1, 300, 4)
    full = rv.rfsv_forecast(x, 0.1, h, window=100)
    for t in (1, 50, 100, 101, 250):
        np.testing.assert_allclose(rv.rfsv_forecast(x[:t], 0.1, h, window=100), full[:t], rtol=1e-12)


def test_weights_and_constant_series():
    w = rv.rfsv_weights(0.1, 1, 50)
    assert w.sum() == pytest.approx(1) and (w > 0).all() and (np.diff(w) < 0).all()
    np.testing.assert_allclose(rv.rfsv_forecast(np.full(80, -9.0), 0.1, window=50), -9.0)
    with pytest.raises(ValueError):
        rv.rfsv_weights(0.5)


def test_qlike_hand_value():
    assert rv.qlike(2.0, 1.0) == pytest.approx(1 - math.log(2))
    assert rv.qlike(3.0, 3.0) == 0


def test_variance_floor_is_causal():
    v = rv.garman_klass_var([1, 1, 1], [1, 1.1, 1], [1, 0.9, 1], [1, 1, 1])
    assert np.isnan(v[0]) and v[2] == v[1] > 0


def test_compare_is_causal():
    v = np.exp(_fbm(0.1, 700, 5) - 9)
    a = rv.compare_qlike(v[:620])
    b = rv.compare_qlike(v)
    for k in ("rough", "ewma", "har"):
        np.testing.assert_allclose(a["loss"][k], b["loss"][k][:a["n_oos"]], rtol=1e-7)
