import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from quant_core import cost_models as cm  # noqa: E402
from quant_core import validation_lab as vl  # noqa: E402


def rets(t=1000, m=10, seed=3):
    return np.random.default_rng(seed).normal(0.0005, 0.01, (t, m))


def test_effective_trials_and_dsr():
    x = rets()
    assert 9 < vl.effective_trials(x) <= 10
    assert vl.effective_trials(np.tile(x[:, :1], 10)) == pytest.approx(1.0)
    assert vl.dsr_raw is vl.deflated_sharpe
    r = x[:, 0]
    # 시행이 모두 같으면 선택 편향이 없으므로 PSR 과 같다
    assert vl.dsr_effective(r, np.tile(x[:, :1], 10)) == pytest.approx(vl.probabilistic_sharpe_ratio(r))
    assert vl.dsr_effective(r, x) < vl.probabilistic_sharpe_ratio(r)
    with pytest.raises(ValueError):
        vl.dsr_effective(r, np.full((10, 2), np.nan))


def test_sharpe_se_and_min_length():
    r = rets()[:, 0]
    assert vl.lo_sharpe_se(r, lags=0) == pytest.approx(1 / np.sqrt(len(r)), rel=0.05)
    ar = np.convolve(r, np.ones(5) / 5, "valid")
    assert vl.lo_sharpe_se(ar) > 1.5 * vl.lo_sharpe_se(ar, lags=0)
    assert vl.min_backtest_length(1) == 0.0
    assert vl.min_backtest_length(100) > vl.min_backtest_length(10) > 0
    assert vl.min_backtest_length(10, 0) == float("inf")


def test_risk_metrics():
    r = np.array([-0.10, 0.05, 0.05, -0.02])
    assert vl.omega_ratio(r) == pytest.approx(0.10 / 0.12)
    assert vl.sortino_ratio(r) == pytest.approx(r.mean() / np.sqrt((0.01 + 0.0004) / 4))
    assert vl.calmar_ratio(r, 4) == pytest.approx((np.prod(1 + r) - 1) / 0.10)
    dd = [0.10, 1 - 0.9 * 1.05, 1 - 0.9 * 1.05 ** 2, 1 - 0.9 * 1.05 ** 2 * 0.98]
    assert vl.ulcer_index(r) == pytest.approx(np.sqrt(np.mean(np.square(dd))))
    var, cvar = vl.var_cvar(np.linspace(-0.1, 0.1, 201), 0.95)
    assert var == pytest.approx(0.09) and cvar == pytest.approx(0.095)
    assert vl.tail_ratio(np.linspace(-0.1, 0.1, 201)) == pytest.approx(1.0)
    assert vl.sortino_ratio([0.01, 0.02]) == float("inf")


def test_cost_primitives():
    # (0.5*0.25*50 + 2.5) / (5000*50) * 1e4
    assert cm.futures_one_way_bps(5000, 50, 0.25, 2.5) == pytest.approx(0.35)
    assert cm.roll_cost([1.0, -0.5], [False, True], 1.0) == pytest.approx([0, 1e-4])
    assert cm.sqrt_impact_bps(100, 10000, 0.02) == pytest.approx(20.0)
    assert cm.borrow_cost(-1.0, "mid_cap") == pytest.approx(0.01 / 252)
    with pytest.raises(ValueError):
        cm.sqrt_impact_bps(1, 0, 0.02)


def test_dual_cost_table_and_haircut():
    g = rets()[:, 0]
    t = cm.dual_cost_table(g, 0.5, "sp500_large")
    assert list(t["realistic"]) == [0.5, 1, 2, 3] and list(t["harsh"]) == [1, 2]
    assert t["realistic"][1]["net_sharpe"] == pytest.approx(vl.sharpe(g - 0.5 * 3.5e-4))
    assert t["harsh"][2]["net_sharpe"] == pytest.approx(vl.sharpe(g - 0.5 * 30e-4))
    with pytest.raises(ValueError):
        cm.dual_cost_table(g, 0.5, cm.FUTURES_TIER)
    with pytest.raises(ValueError):
        cm.dual_cost_table(g, -0.1, "mid_cap")
    assert cm.dual_cost_table(g, 0.5, cm.FUTURES_TIER, one_way_bps=0.35)["realistic"][1]["one_way_bps"] == 0.35
    for bps in cm.SURVIVORSHIP_BPS:
        assert cm.survivorship_haircut(g, 1.0, bps) == pytest.approx(g - bps / 1e4 / 252)
    assert cm.survivorship_haircut(g, -1.0, 300) == pytest.approx(g)
