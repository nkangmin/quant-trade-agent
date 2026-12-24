import numpy as np
import pytest

from quant_core import lppls

WINDOWS = (60, 100, 140)


def _lppls(n=200, tc=215.0, m=0.5, w=9.0, a=5.0, b=-0.05, c1=0.002, c2=0.001, noise=0.0, seed=0):
    d = tc - np.arange(n)
    y = a + d ** m * (b + c1 * np.cos(w * np.log(d)) + c2 * np.sin(w * np.log(d)))
    return y + noise * np.random.default_rng(seed).normal(size=n)


@pytest.mark.parametrize("noise", [0.0, 0.002])
def test_recovers_parameters(noise):
    f = lppls.fit(_lppls(noise=noise))
    tc_tol, m_tol, w_tol = (0.01, 0.001, 0.001) if noise == 0 else (8.0, 0.15, 1.0)
    assert f["tc"] == pytest.approx(215.0, abs=tc_tol)
    assert f["m"] == pytest.approx(0.5, abs=m_tol)
    assert f["omega"] == pytest.approx(9.0, abs=w_tol)
    assert f["B"] < 0 and f["qualified"]
    assert lppls.fit(_lppls(noise=noise)) == f  # 결정적


def test_negative_bubble_not_qualified():
    f = lppls.fit(_lppls(b=0.05))
    assert f["B"] > 0 and not f["qualified"]


def test_confidence_high_on_bubble():
    out = lppls.ds_lppls_confidence(np.exp(_lppls(tc=208.0)), windows=WINDOWS, step=30)
    assert out[199] == 1.0


def test_confidence_low_on_random_walks():
    vals = []
    for seed in range(12):
        p = 100 * np.exp(np.cumsum(np.random.default_rng(seed).normal(0, 0.01, 140)))
        vals.append(lppls.ds_lppls_confidence(p, windows=WINDOWS)[-1])
    assert np.mean(vals) < 0.2


def test_causal():
    p = 100 * np.exp(_lppls(noise=0.003) - 5)
    full = lppls.ds_lppls_confidence(p, windows=(60, 100), step=20)
    cut = lppls.ds_lppls_confidence(p[:150], windows=(60, 100), step=20)
    np.testing.assert_array_equal(full[:150], cut)
    changed = p.copy()
    changed[150:] *= 3
    np.testing.assert_array_equal(
        lppls.ds_lppls_confidence(changed, windows=(60, 100), step=20)[:150], cut)
    assert np.isnan(cut[:99]).all() and np.isfinite(cut[99])


def test_flat_window_counts_as_no_bubble():
    out = lppls.ds_lppls_confidence(np.full(60, 10.0), windows=(60,))
    assert out[-1] == 0.0


@pytest.mark.parametrize("bad", [np.arange(10.0), np.ones(100), np.r_[np.arange(50.0), np.nan],
                                 np.ones((40, 2))])
def test_fit_bad_input(bad):
    with pytest.raises(ValueError):
        lppls.fit(bad)


@pytest.mark.parametrize("price,kw", [
    (np.r_[np.ones(99), 0.0], {}), (np.r_[np.ones(99), np.nan], {}), (np.ones((100, 2)), {}),
    (np.ones(100), {"windows": ()}), (np.ones(100), {"windows": (10,)}), (np.ones(100), {"step": 0}),
])
def test_confidence_bad_input(price, kw):
    with pytest.raises(ValueError):
        lppls.ds_lppls_confidence(price, **kw)
