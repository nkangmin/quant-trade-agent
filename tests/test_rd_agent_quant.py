import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import common  # noqa: E402
import experiments  # noqa: E402
import rd_agent_quant as rd  # noqa: E402


def _loader(n=900):
    cal = pd.bdate_range("2017-01-02", periods=n)

    def load(symbol):
        rng = np.random.default_rng(sum(map(ord, symbol)))
        c = 100 * np.cumprod(1 + rng.normal(0.0003, 0.01, n))
        return pd.DataFrame({"close": c, "volume": rng.integers(1000, 9000, n).astype(float)}, index=cal)

    return load


@pytest.fixture(scope="module")
def panel():
    return rd.load_panel(loader=_loader())


def test_holdout_rows_never_loaded(panel):
    p, cut = panel
    assert len(p["close"]) == 675 and p["close"].index.max() < pd.Timestamp(cut)
    assert p["rf"].index.max() < pd.Timestamp(cut)


@pytest.mark.parametrize("model", ["ridge", "kernel_ridge", "shallow_tree", "regime_ridge"])
def test_causality_future_change_does_not_alter_past_weights(panel, model):
    p, _ = panel
    cfg = {**rd.BASE_CONFIG, "features": "all", "model": model}
    t = 560
    q = {k: v.copy() for k, v in p.items()}
    q["close"].iloc[t + 1:] *= np.random.default_rng(1).uniform(0.5, 1.5, q["close"].iloc[t + 1:].shape)
    q["volume"].iloc[t + 1:] *= 3
    a, b = rd.weights(rd.scores(p, cfg), cfg), rd.weights(rd.scores(q, cfg), cfg)
    assert a[:t + 1].any()
    np.testing.assert_array_equal(a[:t + 1], b[:t + 1])
    assert not np.array_equal(a[t + 1:], b[t + 1:])


def test_bandit_tries_all_arms_then_prefers_reward():
    assert rd.ucb1({}) == "features"
    assert rd.ucb1({"features": [1.0]}) == "model"
    stats = {"features": [0.1] * 20, "model": [0.9] * 20, "turnover": [0.1] * 20}
    assert rd.ucb1(stats) == "model"
    stats["turnover"] = [0.1]                      # 적게 시험한 팔은 탐색 보너스를 받는다
    assert rd.ucb1(stats) == "turnover"
    assert rd.ucb1(stats, ["features"]) == "features"


def test_mechanism_required(tmp_path):
    f, path = rd.load_forest(tmp_path / "f.json"), tmp_path / "f.json"
    for bad in ("", "   ", None):
        with pytest.raises(ValueError):
            rd.declare(f, path, None, "root", bad, rd.BASE_CONFIG)
    assert not path.exists() and not f["nodes"]


@pytest.mark.parametrize("text", ["{broken", "[]", '{"nodes": [{"id": 1}]}', ""])
def test_corrupt_forest_stops_and_is_not_reset(tmp_path, monkeypatch, panel, text):
    monkeypatch.setattr(common, "DATA", tmp_path)
    path = tmp_path / "f.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(rd.CorruptForest):
        rd.run_cycle(*panel, trials=1, fpath=path, rpath=tmp_path / "r.json")
    assert path.read_text(encoding="utf-8") == text
    assert not experiments.path().exists()


def test_cycle_persists_resumes_and_counts_prior_trials(tmp_path, monkeypatch, panel):
    monkeypatch.setattr(common, "DATA", tmp_path)
    experiments.log("older", 50, [])
    f, r = tmp_path / "f.json", tmp_path / "r.json"
    first = rd.run_cycle(*panel, trials=4, fpath=f, rpath=r)
    nodes = rd.load_forest(f)["nodes"]
    assert [n["arm"] for n in nodes] == ["root", "features", "model", "turnover"]
    assert first["n_trials_for_dsr"] == 54 and all(n["mechanism"] and n["result"] for n in nodes)
    second = rd.run_cycle(*panel, trials=1, fpath=f, rpath=r)
    assert rd.load_forest(f)["nodes"][:4] == nodes
    assert second["trials_in_forest"] == 5 and second["n_trials_for_dsr"] == 55
    saved = json.loads(r.read_text(encoding="utf-8"))
    assert saved["verdict"] == "REJECTED" and not saved["gates"]["holdout"]["ok"]
    assert any(x.startswith("SURVIVORSHIP") for x in saved["flags"])
    assert not list(tmp_path.glob("**/holdout_*"))


def test_single_trial_fails_pbo_and_spa(tmp_path, monkeypatch, panel):
    monkeypatch.setattr(common, "DATA", tmp_path)
    out = rd.run_cycle(*panel, trials=1, fpath=tmp_path / "f.json", rpath=tmp_path / "r.json")
    assert out["gates"]["pbo"] == out["gates"]["spa"] == {"value": None, "ok": False}


def test_holdout_data_rejected(tmp_path, panel):
    p, _ = panel
    with pytest.raises(ValueError):
        rd.run_cycle(p, str(p["close"].index[-1].date()), trials=1, fpath=tmp_path / "f.json", rpath=tmp_path / "r.json")


def test_drift_turnover_is_charged_and_price_gap_return_is_kept(monkeypatch):
    idx = pd.RangeIndex(8)
    close = pd.DataFrame({"a": [100, 100, 100, 110, np.nan, 132, 132, 132], "b": [100.0] * 8}, index=idx)
    monkeypatch.setattr(rd, "EVAL_START", rd.LAG + 1)
    monkeypatch.setattr(rd, "scores", lambda p, c: None)
    monkeypatch.setattr(rd, "weights", lambda s, c: np.full((8, 2), 0.5))
    bt = rd.backtest({"close": close, "rf": pd.Series(np.zeros(8), index=idx)}, {})
    assert np.prod(1 + bt["gross"]) == pytest.approx(1.05 * 1.10)
    assert bt["turnover"][1:].sum() > 0


def test_stale_forest_scores_are_recomputed_before_new_trials(tmp_path, monkeypatch, panel):
    monkeypatch.setattr(experiments, "log", lambda *a, **k: None)
    monkeypatch.setattr(experiments, "summary", lambda: {"tried": 3})
    f, r = tmp_path / "f.json", tmp_path / "r.json"
    p, cut = panel[0], panel[1]
    rd.run_cycle(p, cut, trials=3, fpath=f, rpath=r)
    doc = json.loads(f.read_text())
    good = [(n["reward"], n["verdict"], n["result"]) for n in doc["nodes"]]
    for n in doc["nodes"]:
        n["result"] = dict(n["result"], sharpe_excess_ann=99.0, sharpe_2x_cost_ann=99.0)
        n["reward"], n["verdict"] = (0.999 if n["parent"] else n["reward"]), "STALE"
    f.write_text(json.dumps(doc))
    rd.run_cycle(p, cut, trials=0, fpath=f, rpath=r)
    now = [(n["reward"], n["verdict"], n["result"]) for n in json.loads(f.read_text())["nodes"]]
    assert now == good
