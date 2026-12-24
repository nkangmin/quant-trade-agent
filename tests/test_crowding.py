import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from quant_core.crowding import crowding_fragility_index as cfi  # noqa: E402

RNG = np.random.default_rng(11)
T = 300
POS, SV, CS = RNG.normal(size=T), RNG.uniform(size=T), np.cumsum(RNG.normal(size=T))
RET = RNG.normal(0, 0.01, (T, 5))
KW = dict(z_window=100, corr_window=30, min_history=20)


def run(n):
    return cfi(POS[:n], SV[:n], RET[:n], CS[:n], **KW)


def test_causal_prefix():
    a, b = run(200), run(T)
    np.testing.assert_allclose(a["index"], b["index"][:200])
    np.testing.assert_array_equal(a["n_used"], b["n_used"][:200])
    for k in a["z"]:
        np.testing.assert_allclose(a["z"][k], b["z"][k][:200])


def test_z_and_fusion_brute_force():
    out = run(T)
    past = POS[150:250]
    assert out["z"]["positioning"][250] == pytest.approx((POS[250] - past.mean()) / past.std())
    expect = np.mean([min(max(z[250], 0), 4) / 4 for z in out["z"].values()])
    assert out["index"][250] == pytest.approx(expect)
    assert out["n_used"][250] == 4


def test_missing_inputs_are_skipped():
    out = cfi(positioning=POS, **KW)
    assert list(out["z"]) == ["positioning"]
    assert np.isnan(out["index"][:20]).all() and (out["n_used"][:20] == 0).all()
    gap = POS.copy()
    gap[250] = np.nan
    out = cfi(gap, SV, **KW)
    assert out["n_used"][250] == 1


def test_common_shock_raises_fragility():
    ret = RET.copy()
    ret[220:] = RNG.normal(0, 0.01, (80, 1)) + RNG.normal(0, 0.001, (80, 5))
    assert cfi(asset_returns=ret, **KW)["index"][250] > 0.5


def test_bad_inputs():
    with pytest.raises(ValueError):
        cfi()
    with pytest.raises(ValueError):
        cfi(POS, SV[:-1])
