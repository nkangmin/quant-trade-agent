import sys
from pathlib import Path

import numpy as np
import pytest
from scipy.stats import norm

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from quant_core import derivatives_rnd as d  # noqa: E402

S, T, r, q, vol = 100.0, 0.5, 0.04, 0.015, 0.25


@pytest.mark.parametrize("kind", ["call", "put"])
@pytest.mark.parametrize("K", [70.0, 100.0, 135.0])
def test_greeks_vs_finite_difference(kind, K):
    g = d.bsm_greeks(S, K, T, r, vol, q, kind)
    p = lambda s=S, t=T, v=vol: float(d.bsm_price(s, K, t, r, v, q, kind))
    dl = lambda t=T, v=vol: float(d.bsm_greeks(S, K, t, r, v, q, kind)["delta"])
    h, e = 1e-2, 1e-5
    fd = {
        "delta": (p(s=S + h) - p(s=S - h)) / (2 * h),
        "gamma": (p(s=S + h) - 2 * p() + p(s=S - h)) / h ** 2,
        "vega": (p(v=vol + e) - p(v=vol - e)) / (2 * e),
        "theta": -(p(t=T + e) - p(t=T - e)) / (2 * e),
        "vanna": (dl(v=vol + e) - dl(v=vol - e)) / (2 * e),
        "charm": -(dl(t=T + e) - dl(t=T - e)) / (2 * e),
    }
    for name, val in fd.items():
        assert float(g[name]) == pytest.approx(val, rel=1e-5, abs=1e-7), name


def test_parity_and_implied_vol():
    K = np.linspace(60, 160, 21)
    diff = d.bsm_price(S, K, T, r, vol, q) - d.bsm_price(S, K, T, r, vol, q, "put")
    assert diff == pytest.approx(S * np.exp(-q * T) - K * np.exp(-r * T), abs=1e-10)
    for kind in ("call", "put"):
        for k in (80.0, 100.0, 125.0):
            price = d.bsm_price(S, k, T, r, vol, q, kind)
            assert d.implied_vol(price, S, k, T, r, q, kind) == pytest.approx(vol, abs=1e-8)
    with pytest.raises(ValueError):
        d.implied_vol(S + 1, S, 100, T, r)


def test_bl_recovers_lognormal():
    u = np.linspace(-1, 1, 1201)
    K = S * np.exp(1.3 * (0.6 * u + 0.4 * u ** 3))  # 불균등 격자
    out = d.breeden_litzenberger(K, d.bsm_price(S, K, T, r, vol, q), T, r)
    mu, sd = np.log(S) + (r - q - vol ** 2 / 2) * T, vol * np.sqrt(T)
    x = out["strikes"]
    true = norm.pdf(np.log(x), mu, sd) / x
    assert np.max(np.abs(out["density"] - true)) < 1e-4
    assert out["total_mass"] == pytest.approx(1, abs=1e-6)
    assert out["negative_mass"] < 1e-9
    m = d.rn_moments(out)
    assert m["mean"] == pytest.approx(mu, abs=1e-4)
    assert m["std"] == pytest.approx(sd, abs=1e-4)
    assert abs(m["skew"]) < 1e-2 and abs(m["excess_kurtosis"]) < 1e-2
    assert d.prob_below(out, 90) == pytest.approx(norm.cdf((np.log(90) - mu) / sd), abs=1e-4)
    with pytest.raises(ValueError):
        d.prob_below(out, 1.0)


def test_bl_reports_negative_mass():
    K = np.arange(80.0, 121.0, 5)
    C = d.bsm_price(S, K, T, r, vol)
    C[4] += 1.0  # 버터플라이 차익
    out = d.breeden_litzenberger(K, C, T, r)
    assert out["negative_mass"] > 0 and (out["density"] < 0).any()


def test_sabr_recovers_params():
    F, K = 100.0, np.linspace(70, 140, 15)
    true = dict(alpha=2.0, beta=0.5, rho=-0.4, nu=0.6)
    fit = d.sabr_calibrate(F, K, T, d.sabr_vol(F, K, T, **true), beta=0.5)
    for key, val in true.items():
        assert fit[key] == pytest.approx(val, rel=1e-5)
    assert fit["rmse"] < 1e-8
    near = d.sabr_vol(F, np.array([F * (1 - 1e-6), F, F * (1 + 1e-6)]), T, **true)
    assert np.ptp(near) < 1e-5
    # beta=1, nu=0 은 BSM 상수 변동성
    assert d.sabr_vol(F, K, T, 0.2, 1.0, 0.0, 0.0) == pytest.approx(0.2)


def test_vrp_and_gex():
    ret = np.full(20, 0.01)
    assert d.variance_risk_premium(0.2, ret) == pytest.approx(0.04 - 0.0252)
    g = d.dealer_gex(S, [100, 100, 110], T, [vol] * 3, [10, 10, 5], ["call", "put", "call"], r)
    unit = d.bsm_greeks(S, 110, T, r, vol)["gamma"] * 5 * 100 * S ** 2 * 0.01
    assert g["total"] == pytest.approx(float(unit))
    assert g["by_strike"] == pytest.approx([0.0, float(unit)])
    assert g["call"] + g["put"] == pytest.approx(g["total"])


@pytest.mark.parametrize("call", [
    lambda: d.bsm_price(-1, 100, T, r, vol),
    lambda: d.bsm_price(S, 100, 0, r, vol),
    lambda: d.bsm_price(S, 100, T, r, np.nan),
    lambda: d.bsm_price(S, 100, T, r, vol, kind="x"),
    lambda: d.breeden_litzenberger([100, 90, 110], [1, 2, 3], T, r),
    lambda: d.sabr_vol(100, 100, T, 0.2, 0.5, 1.0, 0.3),
    lambda: d.sabr_calibrate(100, [90, 110], T, [0.2, 0.2]),
    lambda: d.variance_risk_premium(0.2, []),
    lambda: d.dealer_gex(S, [100], T, [vol], [-1], ["call"]),
])
def test_validation(call):
    with pytest.raises(ValueError):
        call()
