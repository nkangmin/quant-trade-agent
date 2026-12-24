import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from quant_core import portfolio_opt as po  # noqa: E402


def _cov(p=6, seed=0, n=200):
    rng = np.random.default_rng(seed)
    X = rng.normal(size=(n, p)) * np.linspace(0.01, 0.03, p) + rng.normal(size=(n, 1)) * 0.005
    return np.cov(X.T)


ALLOC = [po.herc_weights, po.erc_weights, po.max_diversification_weights]


@pytest.mark.parametrize("f", ALLOC)
def test_allocators_caps_singular_nan(f):
    w = f(_cov(), max_weight=0.25)
    assert (w >= 0).all() and w.max() <= 0.25 + 1e-9 and w.sum() == pytest.approx(1)
    assert f(_cov(3), max_weight=0.2).sum() == pytest.approx(0.6)  # 남는 몫은 현금
    C = _cov(3)[np.ix_([0, 0, 1, 2], [0, 0, 1, 2])]  # 특이(중복 자산)
    w = f(C)
    assert np.isfinite(w).all() and w.sum() == pytest.approx(1)
    assert f(np.array([[0.04]])) == pytest.approx([1])
    for bad in (np.full((2, 2), np.nan), np.zeros((2, 2))):
        with pytest.raises(ValueError):
            f(bad)


def test_erc_equal_contributions_and_md_optimal():
    C = _cov()
    w = po.erc_weights(C)
    rc = w * (C @ w)
    assert rc == pytest.approx(np.full(6, rc.mean()), rel=1e-6)
    sd = np.sqrt(np.diag(C))
    ratio = lambda x: x @ sd / np.sqrt(x @ C @ x)
    best = ratio(po.max_diversification_weights(C))
    assert all(best >= ratio(x) - 1e-8 for x in np.random.default_rng(1).dirichlet(np.ones(6), 500))


def test_herc_two_clusters():
    C = np.diag([0.01, 0.01, 0.04, 0.04])
    C[0, 1] = C[1, 0] = 0.009
    C[2, 3] = C[3, 2] = 0.036
    w = po.herc_weights(C, n_clusters=2)
    r0, r1 = 0.0095, 0.038
    assert w[:2].sum() == pytest.approx(r1 / (r0 + r1))


def test_gp_step():
    w = po.garleanu_pedersen_step([0.5, 0.0, 0.2], [0.51, 0.4, 0.0], trade_rate=0.5, no_trade_band=0.02)
    assert w == pytest.approx([0.5, 0.2, 0.1])
    free = po.garleanu_pedersen_step([0.0], [0.4], cost=0.0)
    slow = po.garleanu_pedersen_step([0.0], [0.4], cost=10.0)
    fade = po.garleanu_pedersen_step([0.0], [0.4], cost=10.0, decay=1.0)
    assert free == pytest.approx([0.4]) and 0 < fade[0] < slow[0] < 0.4
    w = po.garleanu_pedersen_step([0.9, 0.9], [1.0, 1.0], trade_rate=1.0, max_weight=0.8)
    assert w.sum() <= 1 + 1e-12 and w.max() <= 0.8
    with pytest.raises(ValueError):
        po.garleanu_pedersen_step([0.0], [np.nan], trade_rate=0.5)
    with pytest.raises(ValueError):
        po.garleanu_pedersen_step([0.0], [0.1])


def test_entropy_pooling():
    x = np.linspace(-0.1, 0.1, 101)
    q = np.full(101, 1 / 101)
    p = po.entropy_pooling(q, A_eq=[x], b_eq=[0.02])
    assert p.sum() == pytest.approx(1) and p @ x == pytest.approx(0.02, abs=1e-6)
    assert np.diff(np.log(p)) == pytest.approx(np.full(100, np.diff(np.log(p))[0]))  # 지수 틸트
    assert po.entropy_pooling(q, A_ub=[x], b_ub=[0.05]) == pytest.approx(q)  # 비활성 부등식
    assert po.entropy_pooling(q, A_ub=[x], b_ub=[-0.03]) @ x == pytest.approx(-0.03, abs=1e-6)
    assert po.entropy_pooling(q) == pytest.approx(q)
    with pytest.raises(ValueError):
        po.entropy_pooling(q, A_eq=[x], b_eq=[0.5])


def test_cdar():
    R = np.random.default_rng(3).normal(0.0005, 0.01, size=(150, 4))
    lo = po.cdar_optimize(R, max_weight=0.4)
    w = lo["weights"]
    assert w.sum() == pytest.approx(1) and w.max() <= 0.4 + 1e-9 and w.min() >= 0
    assert lo["cdar"] <= po.portfolio_cdar(np.full(4, 0.25), R) + 1e-9
    hi = po.cdar_optimize(R, target_cdar=lo["cdar"] * 1.3, max_weight=0.4)
    assert hi["mode"] == "target" and hi["cdar"] <= lo["cdar"] * 1.3 + 1e-8
    assert R.mean(0) @ hi["weights"] >= R.mean(0) @ w - 1e-12
    assert po.cdar_optimize(R, target_cdar=-1.0)["mode"] == "target_infeasible_min_cdar"
    assert po.portfolio_cdar([1.0], [[-0.1], [0.05]], 0.5) == pytest.approx(0.1)
    with pytest.raises(ValueError):
        po.cdar_optimize(np.full((5, 2), np.nan))


def test_grossman_zhou():
    g = po.grossman_zhou_scale
    assert g([100, 110]) == 1 and g([100, 90]) == 1
    assert 0 < g([100, 87]) < g([100, 89]) < 1
    assert g([100, 85]) == 0 and g([100, 50]) == 0
    assert g([]) == 0 and g([100, np.nan]) == 0 and g([0.0]) == 0


def test_fractional_kelly_uncertainty():
    f = po.fractional_kelly_uncertainty
    assert f(0.01, 0.04, 0.01, max_fraction=1) == pytest.approx(0.125)
    assert f(0.01, 0.04, 0.0) == pytest.approx(0.125)  # 상한 half-Kelly
    assert f(1.0, 0.04, 0.0) == 1.0
    assert f(-0.01, 0.04, 0.0) == 0 and f(np.nan, 0.04, 0.0) == 0 and f(0.01, 0.0, 0.0) == 0


def test_cdar_infeasible_target_holds_cash():
    R = -np.abs(np.random.default_rng(0).normal(0.01, 0.005, (60, 3)))  # 전 자산 하락
    out = po.cdar_optimize(R, target_cdar=0.01)
    assert out["mode"] == "target_infeasible_min_cdar"
    assert out["cdar"] <= 0.01 + 1e-9 and out["weights"].sum() < 1.0


@pytest.mark.parametrize("bad", [float("nan"), -0.5])
def test_kelly_bad_caps_are_zero(bad):
    assert po.fractional_kelly_uncertainty(0.01, 0.04, 0.001, max_weight=bad) == 0.0
    assert po.fractional_kelly_uncertainty(0.01, 0.04, 0.001, max_fraction=bad) == 0.0
