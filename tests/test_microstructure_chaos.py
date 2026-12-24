"""V14-87: 무거래·가격제한(고=저)·결측·오류 봉이 섞여도 스프레드 추정치는 유한·비음수이거나 NaN 이고 인과적이다."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from quant_core import microstructure_daily as md  # noqa: E402


def bars(seed: int, n: int = 160):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    high, low = close * (1 + rng.random(n) * 0.02), close * (1 - rng.random(n) * 0.02)
    volume = rng.integers(1, 10_000, n).astype(float)
    kind = rng.integers(0, 12, n)
    kind[40:75] = 0                                   # 창보다 긴 거래정지
    halt = kind == 0                                  # 무거래: 직전 종가로 고=저=종가
    for i in np.flatnonzero(halt):
        if i:
            close[i] = close[i - 1]
    high[halt] = low[halt] = close[halt]
    volume[halt] = 0
    limit = kind == 1                                 # 가격제한: 한 값에 고정, 거래는 있음
    high[limit] = low[limit] = close[limit]
    high[kind == 2] = np.nan
    close[kind == 3] = -1
    low[kind == 4] = high[kind == 4] * 2              # 고 < 저
    volume[kind == 5] = np.inf
    return high, low, close, volume


ESTIMATORS = {
    "cs": lambda h, l, c, v: md.corwin_schultz(h, l, c),
    "ar": lambda h, l, c, v: md.abdi_ranaldo(h, l, c),
    "roll": lambda h, l, c, v: md.roll_spread(c),
    "kyle": lambda h, l, c, v: md.kyle_lambda(c, v),
    "ofi": lambda h, l, c, v: md.order_flow_imbalance(h, l, c, v),
}


@pytest.mark.parametrize("name", ESTIMATORS)
@pytest.mark.parametrize("seed", range(8))
def test_chaos_bars(name, seed):
    data = bars(seed)
    full = ESTIMATORS[name](*data).to_numpy()
    assert len(full) == 160 and not np.isinf(full).any()
    if name in ("cs", "ar", "roll"):
        assert (full[np.isfinite(full)] >= 0).all()
    if name == "ofi":
        assert (np.abs(full[np.isfinite(full)]) <= 1 + 1e-9).all()
    for cut in (1, 30, 70, 120):
        np.testing.assert_allclose(ESTIMATORS[name](*[x[:cut] for x in data]).to_numpy(), full[:cut],
                                   rtol=1e-9, atol=1e-12)


@pytest.mark.parametrize("name", ESTIMATORS)
def test_never_traded(name):
    flat = np.full(60, 50.0)
    out = ESTIMATORS[name](flat, flat, flat, np.zeros(60)).to_numpy()
    assert not np.isinf(out).any()
    assert (np.abs(out[np.isfinite(out)]) <= 1e-12).all()
