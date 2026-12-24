"""알파 랩 v5: 슬리브별 접두 불변(인과), 체결 지연, latest_weights, 합성 자료 전 과정. 네트워크·장부 없음."""
import json

import numpy as np
import pandas as pd
import pytest

import quant_alpha_lab_v5 as v5

T, M = 900, 40


def _walk(n, m, seed, vol=0.012):
    r = np.random.default_rng(seed).normal(0.0002, vol, (n, m))
    return 100 * np.cumprod(1 + r, axis=0)


def _prefix(fn, X, cuts=(830, 871)):
    full = fn(X)
    assert np.nan_to_num(np.abs(full)).sum() > 0, "빈 신호는 검사가 아니다"
    for t in cuts:
        np.testing.assert_allclose(fn(X[:t]), full[:t], rtol=1e-9, atol=1e-10, equal_nan=True)


@pytest.fixture(scope="module")
def eq():
    C = _walk(T, M, 1)
    O = C * (1 + np.random.default_rng(2).normal(0, 0.004, C.shape))
    V = np.random.default_rng(3).uniform(1e5, 1e6, C.shape)
    return np.column_stack([C, O, V, _walk(T, 1, 4)])


def _split(X):
    return X[:, :M], X[:, M:2 * M], X[:, 2 * M:3 * M], X[:, -1]


def test_s1_prefix(eq):
    def fn(X):
        c, o, v, m = _split(X)
        return v5.s1_targets(v5.s1_scores(c, o, v, 30), v5.v3.rets(c), np.nan_to_num(v5.v3.rets(m)))
    _prefix(fn, eq)


def test_s5_s6_prefix(eq):
    def s5(X):
        c, _, v, m = _split(X)
        return v5.s5_targets(c, v, m, 30)

    def s6(X):
        c, o, v, m = _split(X)
        return v5.s6_targets(c, o, v, m, 30)
    _prefix(s5, eq)
    _prefix(s6, eq)


def test_s2_s7_prefix():
    spy, hyg, sec = _walk(T, 1, 5)[:, 0], _walk(T, 1, 6, 0.005)[:, 0], _walk(T, 9, 7)
    vix = 18 + np.random.default_rng(8).normal(0, 4, T)
    _prefix(lambda X: v5.s2_targets(X[:, 0], X[:, 1], X[:, 2]), np.column_stack([spy, vix, np.full(T, 19.0)]))
    _prefix(lambda X: v5.s7_targets(X[:, 0], X[:, 1], X[:, 2:]), np.column_stack([spy, hyg, sec]))


def test_s3_s4_s8_prefix():
    _prefix(v5.s3_targets, _walk(T, 6, 9))
    n = len(v5.S4_ASSETS)
    A = np.column_stack([_walk(T, n, 10, 0.006), np.full(T, 4.0), np.full(T, 3.0), np.full(T, 20.0), np.full(T, 21.0)])
    _prefix(lambda X: v5.s4_targets(X[:, :n], X[:, n], X[:, n + 1], X[:, n + 2], X[:, n + 3]), A)
    R = np.random.default_rng(11).normal(0.0003, 0.008, (T, 4))
    R[:300, 0] = np.nan
    _prefix(lambda X: v5.meta_weights(X, X, np.zeros(len(X))), R)


def test_jump_gate_flags_only_down_jumps():
    r = np.random.default_rng(0).normal(0, 0.01, 200)
    r[100], r[150] = -0.12, 0.12
    j = v5.jump_recent(r)
    assert j[100:105].all() and not j[99] and not j[105] and not j[150]


def test_meta_gz_cuts_exposure_in_drawdown():
    R = np.random.default_rng(1).normal(-0.002, 0.008, (900, 3))
    W = v5.meta_weights(R, R, np.zeros(900))
    N = v5.meta_weights(R, R, np.zeros(900), use_gz=False)
    assert np.nansum(W[-1]) < np.nansum(N[-1])


def test_next_day_execution():
    W = np.full((6, 1), np.nan)
    W[2] = 1.0
    R = np.zeros((6, 1))
    R[3], R[4] = 0.5, 0.1
    g = v5.v3.simulate(W, R, 0.0)["gross"]
    assert g[3] == 0 and g[4] == pytest.approx(0.1)


def test_latest_weights(tmp_path):
    p = tmp_path / "r.json"
    assert v5.latest_weights(p) == {}
    p.write_text(json.dumps({"latest_weights": {"S2": {"SPY": 0.5}}}))
    assert v5.latest_weights(p) == {"S2": {"SPY": 0.5}}
    p.write_text("{broken")
    assert v5.latest_weights(p) == {}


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
                c = np.full(len(idx), 2.0 if key == "IRX" else 3.0)
            elif key.startswith("VIX"):
                c = np.abs(18 + rng.normal(0, 3, len(idx))) + (1 if key == "VIX3M" else 0)
            else:
                c = 100 * np.cumprod(1 + rng.normal(0.0002, 0.01, len(idx)))
            o = c * (1 + rng.normal(0, 0.003, len(idx)))
            cache[key] = pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.005, "low": np.minimum(o, c) * 0.995,
                                       "close": c, "volume": rng.uniform(1e5, 1e6, len(idx))}, index=idx)
        return cache[key]
    names = [f"Z{i:02d}" for i in range(60)]
    out = tmp_path / "res.json"
    res = v5.evaluate(out, False, tmp_path, loader=loader, lister=lambda k: names if k == "nyse_daily" else [],
                      top=40, log=lambda *_: None)
    for k in v5.LABELS:
        h = res["hypotheses"][k]
        assert not h["skipped"], (k, h.get("reason"))
        assert h["lookahead"]["ok"], (k, h["lookahead"])
    assert set(v5.latest_weights(out)) == set(v5.LABELS)
    assert "S1" not in v5.v4.HYPS
    assert not list(tmp_path.glob("portfolio_state*"))


def test_s3_roll_substitute_is_excess_of_rf(monkeypatch):
    idx = pd.bdate_range("2024-01-01", periods=400)
    px = pd.Series(100 * 1.001 ** np.arange(400), index=idx)
    flag = np.zeros(400, bool)
    flag[350] = True
    ret = px / px.shift(1) - 1
    view = pd.DataFrame({"clean": ret, "proxy": ret, "flagged": flag}, index=idx)
    seen = {}
    monkeypatch.setattr(v5.fh, "clean_returns", lambda *a: view)
    monkeypatch.setattr(v5.v3, "close_panel", lambda *a: (px.to_frame(), {}))
    monkeypatch.setattr(v5, "s3_targets", lambda C, **k: seen.setdefault("C", C) * np.nan)
    monkeypatch.setattr(v5, "_variant", lambda *a: {})
    monkeypatch.setattr(v5, "_bundle", lambda *a: None)
    ctx = {"cal": idx, "rf": np.full(400, 0.0002), "loader": None, "fut": {r: px for r in v5.S3_ASSETS}}
    v5.build_s3(ctx)
    got = seen["C"][1:, 0] / seen["C"][:-1, 0] - 1
    assert got[349] == pytest.approx(0.001 - 0.0002) and got[348] == pytest.approx(0.001)
