"""선언형 알파 DSL: 화이트리스트·한도·인과성·shadow 상한·실패 보존. 합성 자료만 쓴다(오프라인)."""
import json

import numpy as np
import pytest

import alpha_dsl as dsl
import alpha_factory as af
import common
from quant_core import validation_lab


@pytest.fixture(autouse=True)
def _iso(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)


def market(t=260, n=4, seed=3):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, (t, n)), axis=0))
    open_ = close * np.exp(rng.normal(0, 0.005, (t, n)))
    return {"open": open_, "close": close, "high": np.maximum(open_, close) * 1.01,
            "low": np.minimum(open_, close) * 0.99, "volume": rng.integers(1000, 9000, (t, n)).astype(float)}


CLOSE, VOL, OPEN = {"field": "close"}, {"field": "volume"}, {"field": "open"}
MOM = {"op": "ts_ret", "args": [CLOSE], "window": 5}


def node(name, window=12):
    arity, windowed, _, _ = dsl.OPERATORS[name]
    out = {"op": name}
    if arity:
        out["args"] = [MOM, {"op": "ts_delta", "args": [VOL], "window": 3}, {"const": 0.5}][:arity]
    if name == "where":
        out["args"] = [{"op": "gt", "args": [CLOSE, OPEN]}, MOM, {"op": "neg", "args": [MOM]}]
    if name == "clip":
        out["args"] = [MOM, {"const": -0.01}, {"const": 0.01}]
    if windowed:
        out["window"] = window
    return out


def test_operator_table_matches_contract():
    assert set(dsl.OPERATORS) == set(
        "ts_mean ts_std ts_rank ts_delta ts_ret ts_ema ts_max ts_min ts_corr yang_zhang_vol ou_sscore kalman_vel "
        "perm_entropy amihud cs_rank cs_zscore cs_demean add sub mul div neg abs clip tanh where gt lt".split())


@pytest.mark.parametrize("name", sorted(dsl.OPERATORS))
def test_operator_is_causal(name):
    data = market()
    full = dsl.evaluate(node(name), data)
    assert full.shape == data["close"].shape and np.isfinite(full[-50:]).any()
    for t in (40, 130, 200):
        future = {k: v.copy() for k, v in data.items()}
        for v in future.values():
            v[t:] = v[t:][::-1] * 3.7 + 11
        np.testing.assert_allclose(dsl.evaluate(node(name), future)[:t], full[:t], rtol=1e-9, atol=1e-12, equal_nan=True)
        cut = {k: v[:t] for k, v in data.items()}
        np.testing.assert_allclose(dsl.evaluate(node(name), cut), full[:t], rtol=1e-9, atol=1e-12, equal_nan=True)


@pytest.mark.parametrize("name", sorted(n for n, v in dsl.OPERATORS.items() if v[1]))
def test_window_extremes_do_not_crash(name):
    for w in (1, 504):
        assert dsl.evaluate(node(name, w), market(t=130, n=1)).shape == (130, 1)


def _chain(depth):
    a = CLOSE
    for _ in range(depth - 1):
        a = {"op": "neg", "args": [a]}
    return a


def _tree(levels):
    return CLOSE if levels == 0 else {"op": "add", "args": [_tree(levels - 1), _tree(levels - 1)]}


def test_limits_and_whitelist():
    assert dsl.validate(_chain(8))["depth"] == 8 and dsl.validate(_tree(4))["nodes"] == 31
    cyclic = {"op": "neg", "args": []}
    cyclic["args"].append(cyclic)
    bad = [_chain(9), _tree(5), cyclic,
           {"op": "eval", "args": [CLOSE]}, {"op": "__import__", "args": [CLOSE]}, {"op": ["neg"], "args": [CLOSE]},
           {"field": "__class__"}, {"field": ["close"]}, "close", None, 3,
           {"op": "neg", "args": [CLOSE], "extra": 1}, {"op": "neg", "args": [CLOSE, CLOSE]}, {"op": "neg"},
           {"op": "neg", "args": [CLOSE], "window": 3}, {"op": "ts_mean", "args": [CLOSE]},
           {"const": float("nan")}, {"const": float("inf")}, {"const": "1"}, {"const": True}, {"const": 10 ** 400}]
    bad += [{"op": "ts_mean", "args": [CLOSE], "window": w} for w in (0, -1, 505, 2.0, "5", True)]
    for ast in bad:
        with pytest.raises(dsl.DSLError):
            dsl.validate(ast)


def test_one_dimensional_input_and_formula():
    d = {k: v[:, 0] for k, v in market().items()}
    assert dsl.evaluate(MOM, d).shape == (260,)
    assert dsl.formula(MOM) == "ts_ret(close, 5)"
    with pytest.raises(dsl.DSLError):
        dsl.evaluate(VOL, {"close": d["close"]})


def _fake_gauntlet(passed):
    def g(returns, turnover, perf_matrix, **kw):
        assert np.asarray(perf_matrix).shape[1] >= 2 and kw["guard"] is not None
        return {"passed": passed, "reasons": [] if passed else ["DSR 미달"], "n_trials": kw["n_trials"],
                "checks": {"dsr": {"value": np.float64(0.99), "ok": passed}, "holdout": {"value": None, "ok": False}}}
    return g


def test_survivor_stops_at_shadow(monkeypatch):
    monkeypatch.setattr(validation_lab, "gauntlet", _fake_gauntlet(True))
    h = af.compile_and_test_dsl(af.propose_dsl(MOM), market())
    assert h["status"] == "shadow" and h["causal_ok"]
    with pytest.raises(ValueError, match="shadow"):
        af.step(h, shadow_summary={"days": 90, "total": 1.0}, benchmark={"qqq": 0.0, "rules": 0.0})
    with pytest.raises(ValueError):
        af.promote_paper(h)
    assert af.get(h["id"])["status"] == "shadow"
    with pytest.raises(ValueError):
        af.compile_and_test_dsl(h, market())
    stats = af.dsl_stats()
    assert (stats["total"], stats["shadow"], stats["failed"]) == (1, 1, 0)
    assert stats["items"][0]["formula"] == "ts_ret(close, 5)" and stats["items"][0]["ast"] == MOM
    json.dumps(stats, allow_nan=False)


def test_failures_persist_and_block_retry(monkeypatch, tmp_path):
    assert af.dsl_stats() == {"total": 0, "shadow": 0, "failed": 0, "items": []}
    bad = af.propose_dsl({"op": "exec", "args": []})
    assert bad["status"] == "rejected" and bad["stage"] == "proposed"
    monkeypatch.setattr(validation_lab, "gauntlet", _fake_gauntlet(False))
    af.compile_and_test_dsl(af.propose_dsl(MOM), market())
    no_field = af.compile_and_test_dsl(af.propose_dsl(VOL), {"close": market()["close"]})
    assert no_field["status"] == "rejected" and not no_field["causal_ok"]
    saved = json.loads((tmp_path / "research" / "hypotheses.json").read_text(encoding="utf-8"))
    assert [h["status"] for h in saved] == ["rejected"] * 3 and af.dsl_stats()["failed"] == 3
    with pytest.raises(af.DuplicateHypothesis):
        af.propose_dsl(MOM)


def test_distinct_asts_are_not_merged_by_statement_normalising():
    af.propose_dsl({"const": -1})
    af.propose_dsl({"const": 1})
    assert af.dsl_stats()["total"] == 2


def test_short_data_leaves_ledger_untouched():
    h = af.propose_dsl(MOM)
    with pytest.raises(ValueError):
        af.compile_and_test_dsl(h, market(t=50))
    assert af.get(h["id"])["status"] == "proposed"


def test_evolve_round_is_seeded_and_records_everything(monkeypatch, tmp_path):
    def run(sub):
        monkeypatch.setattr(common, "DATA", tmp_path / sub)
        first = af.evolve_round(market(), seed=7, n_candidates=5)
        second = af.evolve_round(market(), seed=8, n_candidates=5)
        return first, second, [(i["formula"], i["status"]) for i in af.dsl_stats()["items"]]

    a, b = run("a"), run("b")
    assert a == b and a[0]["tested"] == 5 and len(a[2]) == 10
    assert len({f for f, _ in a[2]}) == 10
    assert {s for _, s in a[2]} <= {"shadow", "rejected"}
    json.dumps(af.dsl_stats(), allow_nan=False)


def test_cli_evolve_reads_cache_only(monkeypatch, capsys):
    monkeypatch.setattr(af, "load_cached", lambda symbols: market())
    assert af.main(["evolve", "--n", "2"]) == 0
    assert json.loads(capsys.readouterr().out)["tested"] == 2


def test_load_cached_aligns_symbols(tmp_path):
    import pandas as pd
    import market_data
    d = market(t=30, n=2)
    days = pd.date_range("2025-01-01", periods=30)
    for j, name in enumerate(("AAA", "BBB")):
        frame = pd.DataFrame({k: v[:, j] for k, v in d.items()}, index=days.rename("time"))
        market_data.write(name, frame.iloc[j * 5:], tmp_path)
    out = af.load_cached(["AAA", "BBB", "NONE"], tmp_path)
    assert out["close"].shape == (25, 2)
