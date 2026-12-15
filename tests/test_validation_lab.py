import sys
from math import comb
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from quant_core import validation_lab as vl  # noqa: E402
import experiments  # noqa: E402


@pytest.fixture(autouse=True)
def tmp_exp(tmp_path, monkeypatch):
    monkeypatch.setattr(experiments, "path", lambda: tmp_path / "experiments.jsonl")


def noise(t=500, m=30, seed=1):
    return np.random.default_rng(seed).normal(0, 0.01, (t, m))


def test_noise_pbo_and_spa():
    x = noise()
    assert 0.3 <= vl.pbo(x) <= 0.8
    assert vl.hansen_spa(x, n_boot=200, seed=2)["p_value"] > 0.1
    assert vl.whites_reality_check(x, n_boot=200, seed=2)["p_value"] > 0.1


def test_alpha_spa_small():
    x = noise()
    x[:, 3] += 0.002
    assert vl.hansen_spa(x, n_boot=200, seed=2)["p_value"] < 0.05
    assert vl.whites_reality_check(x, n_boot=200, seed=2)["p_value"] < 0.05
    assert vl.pbo(x) < 0.3


def test_dsr_monotone():
    r = np.random.default_rng(3).normal(0.0008, 0.01, 750)
    v = [vl.deflated_sharpe(r, n) for n in (1, 5, 50, 500)]
    assert all(a >= b for a, b in zip(v, v[1:])) and v[0] > v[-1]
    lo = np.random.default_rng(3).normal(0.0002, 0.01, 750)
    assert vl.deflated_sharpe(r, 10) > vl.deflated_sharpe(lo, 10)


def test_dsr_uses_experiment_log():
    experiments.log("t", 100, [])
    r = np.random.default_rng(3).normal(0.0008, 0.01, 750)
    assert vl.deflated_sharpe(r) == vl.deflated_sharpe(r, 100)


def test_cpcv():
    sp = vl.cpcv_splits(120, 6, 2, purge=3, embargo=2)
    assert len(sp) == comb(6, 2)
    for tr, te in sp:
        assert not set(tr) & set(te)
        assert all(abs(int(i) - int(j)) > 3 for j in te[:1] for i in tr[tr < j][-1:])
    out = vl.cpcv_paths_oos_sharpe(noise(120, 1)[:, 0], 6, 2, 3, 2)
    assert out["n_splits"] == 15 and out["n_paths"] == 5 and len(out["path_sharpe"]) == 5


def test_cost_monotone():
    g = np.random.default_rng(4).normal(0.001, 0.01, 300)
    c = vl.cost_stress(g, np.full(300, 0.5), 10)
    s = [c[m]["sharpe"] for m in (0.5, 1, 2, 3)]
    q = [c[m]["cum_return"] for m in (0.5, 1, 2, 3)]
    assert s == sorted(s, reverse=True) and q == sorted(q, reverse=True)


def test_ci():
    lo, hi = vl.block_bootstrap_ci(np.random.default_rng(5).normal(0.001, 0.01, 400), n=200)
    assert lo < hi


def test_holdout_once(tmp_path):
    dev, g = vl.sealed_holdout(100, 0.2, tmp_path / "h.json")
    assert len(dev) == 80
    assert len(g.open("x")) == 20
    with pytest.raises(RuntimeError):
        g.open("again")
    _, g2 = vl.sealed_holdout(100, 0.2, tmp_path / "h.json")
    with pytest.raises(RuntimeError):
        g2.open("again")


def test_gauntlet(tmp_path):
    t = 750
    to = np.full(t, 0.1)
    nm = noise(t, 30, 7)
    best = nm[:, int(np.argmax(nm.mean(0)))]
    _, g = vl.sealed_holdout(t, 0.2, tmp_path / "a.json")
    bad = vl.gauntlet(best, to, nm, guard=g, n_boot=200)
    assert not bad["passed"] and bad["reasons"]
    al = noise(t, 30, 8)
    al[:, 0] += 0.002
    _, g = vl.sealed_holdout(t, 0.2, tmp_path / "b.json")
    good = vl.gauntlet(al[:, 0], to, al, guard=g, n_boot=200)
    assert good["passed"], good
