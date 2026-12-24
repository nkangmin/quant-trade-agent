"""무작위·카오스 입력(급락, 점프, 거래량 0)에서 f(x[:t]) == f(x)[:t]."""
import numpy as np
import pandas as pd
import pytest

from quant_core import behavioral_psych as bp
from quant_core import microstructure_daily as ms
from quant_core.anytime_valid import e_process

N, CUT = 420, 330


def _market(seed):
    rng = np.random.default_rng(seed)
    r = np.clip(rng.standard_t(3, N) * 0.015, -0.4, 0.4)
    r[rng.choice(N, 5, replace=False)] = rng.choice([-0.3, 0.3], 5)  # 점프
    idx = pd.bdate_range("2020-01-01", periods=N)
    close = pd.Series(100 * np.cumprod(1 + r), index=idx)
    high = close * (1 + np.abs(rng.normal(0, 0.01, N)))
    low = close * (1 - np.abs(rng.normal(0, 0.01, N)))
    vol = pd.Series(rng.lognormal(13, 1, N), index=idx)
    vol.iloc[rng.choice(N, 8, replace=False)] = 0.0
    return r, high, low, close, vol, rng.uniform(0, 0.2, N)


FUNCS = {
    "cgo": lambda r, h, l, c, v, t: bp.capital_gains_overhang(c.to_numpy(), t),
    "max": lambda r, h, l, c, v, t: bp.max_effect(r),
    "high52": lambda r, h, l, c, v, t: bp.high_52w_ratio(c.to_numpy()),
    "extrap": lambda r, h, l, c, v, t: bp.extrapolation_index(r),
    "corwin": lambda r, h, l, c, v, t: ms.corwin_schultz(h, l, c),
    "abdi": lambda r, h, l, c, v, t: ms.abdi_ranaldo(h, l, c),
    "roll": lambda r, h, l, c, v, t: ms.roll_spread(c),
    "kyle": lambda r, h, l, c, v, t: ms.kyle_lambda(c, v),
    "evalue": lambda r, h, l, c, v, t: e_process(r, bound=0.45),
}


@pytest.mark.parametrize("seed", range(5))
@pytest.mark.parametrize("name", FUNCS)
def test_prefix_invariance(name, seed):
    data = _market(seed)
    full = np.asarray(FUNCS[name](*data), dtype=float)
    head = np.asarray(FUNCS[name](*(x[:CUT] for x in data)), dtype=float)
    assert np.isfinite(head).any()
    np.testing.assert_allclose(head, full[:CUT], rtol=1e-9, atol=1e-12, equal_nan=True)
