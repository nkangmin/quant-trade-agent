import numpy as np
import pytest

from quant_core.risk_control import merton_gz_weights as w

MU = [0.08, 0.05]
COV = [[0.04, 0.01], [0.01, 0.09]]
# det = 0.0035, cov^-1 mu = [(0.09*0.08-0.01*0.05), (0.04*0.05-0.01*0.08)] / det
RAW = np.array([0.0067, 0.0012]) / 0.0035


def test_hand_calculation_without_drawdown():
    np.testing.assert_allclose(w(MU, COV, [100, 110], gamma=4, w_max=1), RAW / 4)
    np.testing.assert_allclose(w(MU, COV, [100], gamma=4, w_max=0.2), [0.2, RAW[1] / 4])


def test_hand_calculation_with_cushion():
    cushion = ((0.15 - 0.12) / 0.88) / ((0.15 - 0.10) / 0.90)
    np.testing.assert_allclose(w(MU, COV, [100, 88], gamma=4, w_max=1), RAW / 4 * cushion)


def test_reduce_only_and_zero_beyond_15_percent():
    prev = w(MU, COV, [100], gamma=4, w_max=1)
    for e in np.linspace(100, 80, 81):
        cur = w(MU, COV, [100, e], gamma=4, w_max=1)
        assert (cur <= prev + 1e-12).all()
        if e <= 85:
            assert not cur.any()
        prev = cur


def test_short_weights_are_clipped():
    np.testing.assert_allclose(w([0.04, -0.09], np.diag([0.04, 0.09]), [1], 2, 1), [0.5, 0])


@pytest.mark.parametrize("kw", [
    dict(cov=[[0.04, 0.04], [0.04, 0.04]]),
    dict(cov=[[0.04, 0.05], [0.05, 0.04]]),
    dict(cov=[[0.04, 0.01], [0.0, 0.09]]),
    dict(cov=[[np.nan, 0], [0, 0.09]]),
    dict(cov=np.eye(3)),
    dict(mu=[np.nan, 0.05]),
    dict(equity_curve=[100, np.nan]),
    dict(equity_curve=[]),
    dict(gamma=0),
    dict(gamma=np.nan),
    dict(w_max=np.nan),
    dict(soft=0.2),
])
def test_bad_input_is_zero(kw):
    args = dict(mu=MU, cov=COV, equity_curve=[100], gamma=4, w_max=1) | kw
    np.testing.assert_array_equal(w(**args), [0, 0])


def test_gross_cap_scales_down_proportionally():
    args = dict(mu=MU, cov=COV, equity_curve=[100], gamma=0.01, w_max=1)
    np.testing.assert_allclose(w(**args), [0.5, 0.5])
    np.testing.assert_allclose(w(**args, gross_cap=2.0), [1, 1])
    np.testing.assert_array_equal(w(**args, gross_cap=np.nan), [0, 0])
