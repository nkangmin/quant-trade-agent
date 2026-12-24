import math

import numpy as np
import pytest
from scipy.special import gamma, pbdv

from quant_core import optimal_stopping as os_

P = dict(kappa=1.0, mean=0.3, sigma=0.5, r=0.2)


@pytest.mark.parametrize("fn", [os_.ou_F, os_.ou_G])
@pytest.mark.parametrize("p", [P, dict(kappa=8.0, mean=-1.0, sigma=0.3, r=0.01)])
def test_fundamental_solutions_satisfy_ode(fn, p):
    sd = p["sigma"] / math.sqrt(2 * p["kappa"])
    h = 1e-3 * sd
    for x in p["mean"] + sd * np.array([-4.0, -1.0, 0.0, 1.0, 4.0]):
        lo, mid, hi = (fn(v, **p) for v in (x - h, x, x + h))
        d1, d2 = (hi - lo) / (2 * h), (hi - 2 * mid + lo) / h ** 2
        terms = (0.5 * p["sigma"] ** 2 * d2, p["kappa"] * (p["mean"] - x) * d1, -p["r"] * mid)
        assert abs(sum(terms)) < 1e-4 * sum(map(abs, terms))


def test_fundamental_matches_parabolic_cylinder():
    nu, k = P["r"] / P["kappa"], math.sqrt(2 * P["kappa"]) / P["sigma"]
    for x in (-1.5, 0.0, 0.3, 1.0, 2.0):
        z = k * (x - P["mean"])
        ref = gamma(nu) * math.exp(z * z / 4) * pbdv(-nu, -z)[0]
        assert os_.ou_F(x, **P) == pytest.approx(ref, rel=1e-8)


@pytest.mark.parametrize("L", [None, -0.4])
def test_smooth_fit(L):
    s = os_.solve_double_stop(**P, c=0.02, stop_loss=L)
    h = 1e-6
    slope = lambda f, x, sign: sign * (f(x + sign * h) - f(x)) / h
    assert slope(s.value_exit, s.exit_level, -1) == pytest.approx(1.0, abs=1e-4)
    pts = [(s.entry_level, 1)] + ([] if L is None else [(s.entry_lower, -1)])
    for x, sign in pts:
        assert slope(s.value_entry, x, sign) == pytest.approx(slope(s.value_entry, x, -sign), abs=1e-4)
    if L is not None:
        assert L < s.entry_lower < s.entry_level < s.exit_level
        assert s.exit_level < os_.solve_double_stop(**P, c=0.02).exit_level
        assert s.value_exit(L) == pytest.approx(L - 0.02)


def test_cost_monotonicity():
    sols = [os_.solve_double_stop(**P, c=c) for c in (0.0, 0.01, 0.05, 0.1)]
    assert np.all(np.diff([s.exit_level for s in sols]) > 0)
    assert np.all(np.diff([s.entry_level for s in sols]) < 0)


@pytest.mark.parametrize("L", [None, -0.4])
def test_optimal_beats_perturbed(L):
    c = 0.02
    s = os_.solve_double_stop(**P, c=c, stop_loss=L)
    b, d, a = s.exit_level, s.entry_level, s.entry_lower
    xs = np.linspace(-0.35, b + 0.2, 15)
    for eps in (-0.08, -0.02, 0.02, 0.08):
        for x in xs:
            assert s.value_exit(x) >= os_.exit_value(x, b + eps, **P, c=c, stop_loss=L) - 1e-10
            assert s.value_entry(x) >= os_.entry_value(x, d + eps, b, **P, c=c, stop_loss=L, a=a) - 1e-10
            if L is not None:
                assert s.value_entry(x) >= os_.entry_value(x, d, b, **P, c=c, stop_loss=L, a=a + eps / 2) - 1e-10


@pytest.mark.parametrize("L", [None, -0.2])
def test_exit_value_matches_monte_carlo(L):
    c, x0, dt, n = 0.02, 0.2, 0.01, 40000
    s = os_.solve_double_stop(**P, c=c, stop_loss=L)
    rng = np.random.default_rng(7)
    phi = math.exp(-P["kappa"] * dt)
    sd = P["sigma"] * math.sqrt((1 - phi ** 2) / (2 * P["kappa"]))
    x, pay = np.full(n, x0), np.zeros(n)
    for i in range(int(40 / dt)):
        y = P["mean"] + phi * (x - P["mean"]) + sd * rng.standard_normal(len(x))
        done = np.zeros(len(x), bool)
        for level, side in ((s.exit_level, 1.0), (L, -1.0)):
            if level is None:
                continue
            g0, g1 = side * (level - x), side * (level - y)
            bridge = np.exp(-2 * np.maximum(g0, 0) * np.maximum(g1, 0) / (P["sigma"] ** 2 * dt))
            hit = ~done & (rng.random(len(x)) < bridge)
            pay[n - len(x) + np.flatnonzero(hit)] = math.exp(-P["r"] * (i + 0.5) * dt) * (level - c)
            done |= hit
        # 남은 경로를 뒤쪽에 모아 둔다
        order = np.argsort(~done, kind="stable")
        tail = pay[n - len(x):]
        pay[n - len(x):] = tail[order]
        x = y[order][done.sum():]
        if not len(x):
            break
    assert abs(pay.mean() - s.value_exit(x0)) < 4 * pay.std() / math.sqrt(n) + 2e-3


@pytest.mark.parametrize("bad", [dict(kappa=0), dict(sigma=-1), dict(r=0), dict(c=-0.1), dict(mean=float("nan")),
                                 dict(stop_loss=5.0), dict(c=50.0, stop_loss=-0.4)])
def test_invalid_input_raises(bad):
    with pytest.raises(ValueError):
        os_.solve_double_stop(**{**P, "c": 0.02, **bad})


def test_fit_is_causal_and_validated():
    rng = np.random.default_rng(1)
    x = np.zeros(3000)
    for i in range(1, len(x)):
        x[i] = 0.9 * x[i - 1] + rng.normal(0, 0.1)
    y = x.copy()
    y[2001:] += 100.0
    for w in (None, 500):
        assert os_.fit_ou_causal(x, 2000, w) == os_.fit_ou_causal(y, 2000, w) == os_.fit_ou_causal(x[:2001], window=w)
    assert os_.fit_ou_causal(x)["kappa"] == pytest.approx(-math.log(0.9), rel=0.2)
    for bad in (dict(x=x, t=3000), dict(x=x, t=5), dict(x=1.05 ** np.arange(50)), dict(x=x, dt=0),
                dict(x=np.r_[x[:20], np.nan])):
        with pytest.raises(ValueError):
            os_.fit_ou_causal(**bad)
