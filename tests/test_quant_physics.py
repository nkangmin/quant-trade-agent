import math

import numpy as np
import pytest

from quant_core import physics_econophysics as pe


def _ou(n, theta, rng, sigma=1.0, mu=0.0):
    b = math.exp(-theta)
    s = sigma * math.sqrt((1 - b * b) / (2 * theta))
    e = rng.normal(0, s, n)
    x = np.empty(n)
    x[0] = mu
    for t in range(1, n):
        x[t] = mu + b * (x[t - 1] - mu) + e[t]
    return x


def _fgn(n, h, rng):
    k = np.arange(n)
    g = 0.5 * (np.abs(k + 1) ** (2 * h) - 2 * np.abs(k) ** (2 * h) + np.abs(k - 1) ** (2 * h))
    idx = np.abs(k[:, None] - k[None, :])
    L = np.linalg.cholesky(g[idx] + 1e-10 * np.eye(n))
    return L @ rng.normal(size=n)


def test_ou_half_life_recovery():
    x = _ou(10000, 0.1, np.random.default_rng(1), mu=2.0)
    f = pe.ou_fit_mle(x)
    assert abs(f["half_life"] - math.log(2) / 0.1) / (math.log(2) / 0.1) < 0.2
    assert abs(f["mu"] - 2.0) < 0.5 and f["sigma"] > 0


def test_ou_kalman_tracks_mu_and_sscore():
    x = _ou(3000, 0.1, np.random.default_rng(2), mu=3.0)
    mu = pe.ou_kalman(x, theta=0.1, q=1e-5, r=1.0)
    assert abs(mu[-1] - 3.0) < 0.7
    s = pe.ou_sscore(x, 100)
    assert np.isnan(s[:99]).all() and abs(np.nanstd(s) - 1) < 0.4


def test_dfa_hurst():
    rng = np.random.default_rng(3)
    h_rw = pe.dfa_hurst(rng.normal(size=4000))
    h_p = pe.dfa_hurst(_fgn(1500, 0.8, rng))
    assert abs(h_rw - 0.5) < 0.08
    assert h_p > 0.65 and h_p > h_rw + 0.1
    assert pe.multifractal_width(rng.normal(size=3000)) >= 0


def test_hawkes_branching_recovery():
    rng = np.random.default_rng(4)
    mu, beta = 0.2, 1.0
    alpha = 0.5 * math.expm1(beta)
    n = 20000
    ev = np.zeros(n)
    d = math.exp(-beta)
    S = 0.0
    for t in range(n):
        ev[t] = rng.poisson(mu + alpha * S)
        S = d * (S + ev[t])
    assert abs(pe.hawkes_branching_ratio(alpha, beta) - 0.5) < 1e-12
    f = pe.hawkes_fit(ev)
    assert abs(f["branching"] - 0.5) < 0.12
    assert abs(f["mu"] - mu) < 0.08


def test_rmt_denoise_noise_corr():
    rng = np.random.default_rng(5)
    R = rng.normal(size=(300, 60))
    C = np.corrcoef(R, rowvar=False)
    D = pe.rmt_denoise_cov(R)
    wC, wD = np.linalg.eigvalsh(C), np.linalg.eigvalsh(D)
    assert wD.var() < wC.var()
    assert wD.min() > 0
    assert np.allclose(np.diag(D), 1.0) and np.allclose(D, D.T)
    lo, hi = pe.mp_bounds(60, 300)
    assert lo < 1 < hi
    cv = pe.rmt_denoise_cov(R, return_cov=True)
    assert np.linalg.eigvalsh(cv).min() > 0


def test_absorption_and_rank():
    rng = np.random.default_rng(6)
    f = rng.normal(size=(500, 1))
    R = f + 0.3 * rng.normal(size=(500, 10))
    C = np.cov(R, rowvar=False)
    assert pe.absorption_ratio(C, 1) > 0.7
    assert pe.effective_rank(C) < pe.effective_rank(np.eye(10)) == pytest.approx(10)
    assert pe.absorption_ratio(np.eye(10), 10) == pytest.approx(1.0)


def test_entropies():
    rng = np.random.default_rng(7)
    r = rng.normal(size=3000)
    sine = np.sin(2 * np.pi * np.arange(3000) / 100)
    assert pe.permutation_entropy(r) > 0.95
    assert pe.permutation_entropy(sine) < 0.5
    assert pe.shannon_entropy(r, 8) > pe.shannon_entropy(np.round(r), 8) * 0.9
    assert pe.shannon_entropy(np.ones(10)) == 0
    assert abs(pe.renyi_entropy(r, 1.0, 8) - pe.shannon_entropy(r, 8)) < 1e-9
    assert pe.renyi_entropy(r, 2.0, 8) <= pe.shannon_entropy(r, 8) + 1e-9
    assert pe.mutual_information(r, r + 0.1 * rng.normal(size=3000)) > pe.mutual_information(r, rng.normal(size=3000))


def test_transfer_entropy_direction():
    rng = np.random.default_rng(8)
    n = 6000
    x = rng.normal(size=n)
    y = np.zeros(n)
    for t in range(1, n):
        y[t] = 0.8 * x[t - 1] + 0.3 * rng.normal()
    assert pe.transfer_entropy(x, y) > pe.transfer_entropy(y, x) + 0.05


def test_rolling_kl_detects_shift():
    rng = np.random.default_rng(9)
    x = np.concatenate([rng.normal(size=300), rng.normal(3, 1, 300)])
    k = pe.rolling_kl(x, 50, 8)
    assert np.nanmax(k[300:380]) > 5 * np.nanmedian(k[100:290])


def test_filters_smooth():
    rng = np.random.default_rng(10)
    t = np.arange(512)
    clean = np.sin(2 * np.pi * t / 128)
    x = clean + 0.5 * rng.normal(size=512)
    y = pe.fft_denoise(x, 0.05)
    assert np.mean((y - clean) ** 2) < np.mean((x - clean) ** 2)
    ph, amp = pe.hilbert_phase_amp(clean)
    assert np.all(np.diff(ph[5:-5]) > 0) and abs(np.median(amp) - 1) < 0.1
    kt = pe.kalman_trend(np.arange(300) * 0.5 + rng.normal(size=300), q=1e-4, r=1.0)
    assert abs(kt[-1, 1] - 0.5) < 0.1
    w = pe.wavelet_denoise_causal(x, 32, 3)
    assert np.mean((w[40:] - clean[40:]) ** 2) < np.mean((x[40:] - clean[40:]) ** 2)
    with pytest.raises(ValueError):
        pe.wavelet_denoise_causal(x, 30, 3)


# 인과 불변성: f(x[:t])[-1] == f(x)[t-1]. (비인과 제외: fft_denoise, hilbert_phase_amp, ou_fit_mle, dfa/hawkes_fit/rmt/TE 일괄)
_CAUSAL = {
    "ou_kalman": lambda x: pe.ou_kalman(x, 0.1, 1e-4, 1.0),
    "ou_sscore": lambda x: pe.ou_sscore(x, 40),
    "hawkes_intensity": lambda x: pe.hawkes_intensity(np.abs(x).round(), 0.2, 0.5, 1.0),
    "fft_denoise_causal": lambda x: pe.fft_denoise_causal(x, 32, 0.2),
    "wavelet_denoise_causal": lambda x: pe.wavelet_denoise_causal(x, 32, 3),
    "kalman_trend": lambda x: pe.kalman_trend(x, 1e-3, 1.0),
    "rolling_kl": lambda x: pe.rolling_kl(x, 20, 6),
}


@pytest.mark.parametrize("name", list(_CAUSAL))
def test_causal_invariance(name):
    f = _CAUSAL[name]
    x = _ou(300, 0.1, np.random.default_rng(11))
    full = f(x)
    for t in (60, 100, 173, 299):
        a, b = np.atleast_1d(f(x[:t])[-1]), np.atleast_1d(full[t - 1])
        assert np.allclose(a, b, equal_nan=True), (name, t)
