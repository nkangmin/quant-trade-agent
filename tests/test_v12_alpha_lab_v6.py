"""알파 랩 v6: 접두 불변(인과), MST, 합성 자료 전 과정. 네트워크·실장부 없음."""
import numpy as np
import pandas as pd
import pytest

import quant_alpha_lab_v6 as v6


def _walk(n, m, seed, vol=0.012):
    r = np.random.default_rng(seed).normal(0.0002, vol, (n, m))
    return 100 * np.cumprod(1 + r, axis=0)


def _prefix(fn, X, cuts=(700, 871)):
    full = fn(X)
    assert np.nan_to_num(np.abs(full)).sum() > 0, "빈 신호는 검사가 아니다"
    for t in cuts:
        np.testing.assert_allclose(fn(X[:t]), full[:t], rtol=1e-9, atol=1e-10, equal_nan=True)


@pytest.mark.parametrize("win,own", [(63, False), (126, False), (63, True)])
def test_m1_prefix(win, own):
    _prefix(lambda X: v6.m1_targets(X[:, :2], X[:, 2], X[:, 3], win, own), _walk(900, 4, 1))


@pytest.mark.parametrize("mode", ["corr", "mst", "none"])
def test_m2_prefix(mode):
    _prefix(lambda X: v6.m2_targets(X, mode), _walk(900, 9, 2))


def test_mst_length_known():
    assert v6.mst_length(np.ones((4, 4))) == pytest.approx(0.0)
    assert v6.mst_length(np.eye(4)) == pytest.approx(np.sqrt(2))


def test_gate_only_reduces_exposure():
    C = _walk(1200, 9, 3)
    g, n = v6.m2_targets(C, "corr"), v6.m2_targets(C, "none")
    assert (np.nan_to_num(g) <= np.nan_to_num(n) + 1e-12).all()
    assert np.nansum(g) < np.nansum(n)


def test_evaluate_synthetic(tmp_path, monkeypatch):
    import experiments
    monkeypatch.setattr(experiments, "path", lambda: tmp_path / "exp.jsonl")
    idx = pd.bdate_range("2017-01-02", periods=2100)
    cache = {}

    def loader(name, kind):
        key = name.lstrip("^")
        if key not in cache:
            rng = np.random.default_rng(sum(map(ord, key)) * 31 + len(key))
            if key in ("IRX", "TNX"):
                c = np.full(len(idx), 2.0)
            elif key.startswith("VIX"):
                c = np.abs(18 + rng.normal(0, 3, len(idx)))
            else:
                c = 100 * np.cumprod(1 + rng.normal(0.0002, 0.01, len(idx)))
            cache[key] = pd.DataFrame({"open": c, "high": c * 1.005, "low": c * 0.995, "close": c,
                                       "volume": np.full(len(idx), 1e6)}, index=idx)
        return cache[key]
    saved = v6.v4.HYPS
    res = v6.evaluate(tmp_path / "res.json", False, tmp_path, loader=loader, lister=lambda k: [], log=lambda *_: None)
    for k in v6.LABELS:
        h = res["hypotheses"][k]
        assert not h["skipped"], (k, h.get("reason"))
        assert h["lookahead"]["ok"], (k, h["lookahead"])
        assert set(h["cost_tables"]) >= {"tiered", "harsh"}
        assert len(h["variants"]) == 3
    assert v6.v4.HYPS is saved
    assert not list(tmp_path.glob("portfolio_state*"))
