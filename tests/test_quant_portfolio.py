import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from quant_core import portfolio_opt as po, execution_tca as tca  # noqa: E402


def _returns(n=120, p=20, seed=0):
    rng = np.random.default_rng(seed)
    f = rng.normal(size=(n, 2))
    B = rng.normal(size=(2, p))
    return f @ B * 0.01 + rng.normal(size=(n, p)) * 0.01


def test_ledoit_wolf():
    X = _returns()
    S = np.cov(X.T, bias=True)
    for tgt in ("identity", "constant_corr"):
        cov, sh = po.ledoit_wolf(X, tgt)
        assert 0 <= sh <= 1
        assert np.linalg.eigvalsh(cov).min() > 0
        assert np.linalg.cond(cov) <= np.linalg.cond(S)


def test_rmt():
    X = _returns()
    C = po.rmt_clean_cov(X)
    assert np.allclose(C, C.T)
    assert np.linalg.eigvalsh(C).min() > 0
    assert np.allclose(np.diag(C), np.diag(np.cov(X.T, bias=True)))


def _cov4():
    sd = np.array([0.1, 0.2, 0.15, 0.3])
    corr = np.array([[1, .9, .1, .1], [.9, 1, .1, .1], [.1, .1, 1, .2], [.1, .1, .2, 1]])
    return corr * np.outer(sd, sd)


def test_hrp_nco():
    cov = _cov4()
    w = po.hrp_weights(cov)
    assert w.sum() == pytest.approx(1) and (w > 0).all()
    assert w[0] > w[1]  # 상관 높은 쌍에서 저변동 자산이 더 큼
    X = _returns(p=9)
    wn = po.nco_weights(np.cov(X.T))
    assert wn.sum() == pytest.approx(1)
    assert po.nco_weights(cov, n_clusters=2).sum() == pytest.approx(1)


def test_black_litterman():
    cov = _cov4()
    wm = np.array([.4, .3, .2, .1])
    pi = 2.5 * cov @ wm
    mu, _ = po.black_litterman(cov, wm, 2.5, 0.05)
    assert np.allclose(mu, pi)
    P = np.eye(4)
    Q = np.array([.05, -.02, .03, .08])
    mu1, _ = po.black_litterman(cov, wm, 2.5, 0.05, P, Q, np.eye(4) * 1e-12)
    assert np.allclose(mu1, Q, atol=1e-6)
    d = []
    for u in (0.0, 1.0, 10.0):
        beliefs = [{"expected_return_bps": 500, "return_std_bps": 300, "epistemic_uncertainty": u}] * 4
        P2, Q2, Om = po.anip_views(beliefs)
        m, _ = po.black_litterman(cov, wm, 2.5, 0.05, P2, Q2, Om)
        d.append(np.linalg.norm(m - pi))
    assert d[0] > d[1] > d[2]
    assert po.anip_views([{"symbol": "A", "expected_return_bps": 100, "return_std_bps": 50,
                           "epistemic_uncertainty": 1}], assets=["B", "A"])[0].tolist() == [[0, 1]]


def test_cvar():
    rng = np.random.default_rng(1)
    R = rng.normal(0.0005, 1, size=(600, 4)) * np.array([0.01, 0.02, 0.03, 0.015])
    ew = np.full(4, .25)
    r = po.cvar_optimize(R, max_weight=0.6)
    w = r["weights"]
    assert w.sum() == pytest.approx(1) and (w >= -1e-9).all() and (w <= 0.6 + 1e-9).all()
    assert r["cvar"] <= po.portfolio_cvar(ew, R) + 1e-9
    rt = po.cvar_optimize(R, target_cvar=0.03)
    assert rt["cvar"] <= 0.03 + 1e-7
    for _ in range(50):
        a, b = rng.dirichlet(np.ones(4)), rng.dirichlet(np.ones(4))
        t = rng.uniform()
        assert po.portfolio_cvar(t * a + (1 - t) * b, R) <= \
            t * po.portfolio_cvar(a, R) + (1 - t) * po.portfolio_cvar(b, R) + 1e-12


def test_kelly():
    base = po.fractional_kelly(0.05, 0.04, 0.1, 0.1)
    assert base > 0
    assert po.fractional_kelly(0.05, 0.04, 0.5, 0.1) < base
    assert po.fractional_kelly(0.05, 0.04, 0.1, 0.5) < base
    assert po.fractional_kelly(-0.05, 0.04) == 0.0


def test_almgren_chriss():
    tw = tca.almgren_chriss_trajectory(1000, 1, 10, 0.3, 0.01, 0.001, 0.0)
    assert np.allclose(tw["trades"], 100)
    hi = tca.almgren_chriss_trajectory(1000, 1, 10, 0.3, 0.01, 0.001, 50.0)
    x = hi["holdings"]
    assert x[0] == 1000 and x[-1] == 0 and (np.diff(x) < 0).all()
    assert hi["trades"].sum() == pytest.approx(1000)
    assert hi["trades"][0] > 100 and hi["variance"] < tw["variance"]
    assert hi["expected_cost"] > tw["expected_cost"]
    assert tca.impact_cost(100, 10000, 0.02) > 0


def test_is_and_vwap():
    fills = [(60, 100.4, 100.3), (40, 100.6, 100.5)]
    for side, sgn in (("buy", 1), ("sell", -1)):
        r = tca.implementation_shortfall(100.0, 100.2, fills, 101.0, side, order_qty=120, half_spread=0.05)
        filled = 100
        avg = (60 * 100.4 + 40 * 100.6) / 100
        total = (filled * (avg - 100.0) + 20 * (101.0 - 100.0)) * sgn / (100.0 * 120) * 1e4
        assert r["total_bps"] == pytest.approx(total)
        assert r["delay"] + r["spread"] + r["impact"] + r["timing"] == pytest.approx(r["total_bps"])
    assert tca.slippage_bps(101, 100, "buy") == pytest.approx(100)
    assert tca.slippage_bps(101, 100, "sell") == pytest.approx(-100)
    vol = np.array([100, 300, 200, 50, 350.0])
    s = tca.vwap_schedule(vol, 400, 0.5)
    assert s.sum() == pytest.approx(400) and (s <= 0.5 * vol + 1e-9).all()
    with pytest.raises(ValueError):
        tca.vwap_schedule(vol, 10000, 0.1)


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf])
def test_non_finite_risk_inputs_fail_closed(bad):
    with pytest.raises(ValueError):
        po.portfolio_cvar([0.5, 0.5], [[0.01, bad], [0.0, 0.01]])
    assert po.fractional_kelly(bad, 0.04) == 0.0
    assert po.fractional_kelly(0.05, bad) == 0.0
    assert po.fractional_kelly(0.05, 0.04, uncertainty=bad) == 0.0
