import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from quant_core import anytime_valid as av  # noqa: E402
from quant_core import behavioral_psych as bp  # noqa: E402

RNG = np.random.default_rng(7)
R = RNG.normal(0, 0.02, 400)
P = 100 * np.cumprod(1 + R)
V = RNG.uniform(0.001, 0.05, 400)

SIGNALS = [
    lambda n: bp.capital_gains_overhang(P[:n], V[:n], 60),
    lambda n: bp.max_effect(R[:n]),
    lambda n: bp.high_52w_ratio(P[:n]),
    lambda n: bp.extrapolation_index(R[:n]),
    lambda n: av.e_process(R[:n]),
]


@pytest.mark.parametrize("f", SIGNALS)
def test_causal_prefix(f):
    np.testing.assert_allclose(f(300), f(400)[:300])


def test_cgo_matches_brute_force():
    w, t = 30, 200
    weights, prices = [], []
    for n in range(1, w + 1):
        s = V[t - n]
        for tau in range(1, n):
            s *= 1 - V[t - n + tau]
        weights.append(s)
        prices.append(P[t - n])
    ref = np.dot(weights, prices) / sum(weights)
    assert bp.capital_gains_overhang(P, V, w)[t] == pytest.approx((P[t] - ref) / P[t])


def test_max_and_extrapolation_brute_force():
    assert bp.max_effect(R)[100] == pytest.approx(np.sort(R[80:101])[-5:].mean())
    k = np.arange(51)
    assert bp.extrapolation_index(R, 0.9)[50] == pytest.approx(0.1 * np.sum(0.9**k * R[50::-1]))


def test_e_process_type_one_error_and_power():
    null = [av.rejects(np.random.default_rng(s).normal(0, 0.01, 500), 0.05) for s in range(400)]
    assert np.mean(null) <= 0.05
    assert av.rejects(np.random.default_rng(1).normal(0.003, 0.01, 2000), 0.05)


def test_e_process_rejects_bound_violation():
    with pytest.raises(ValueError):
        av.e_process([0.0, -0.3], bound=0.2)
