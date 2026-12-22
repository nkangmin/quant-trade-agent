"""validation_lab 비용 기준·SPA 기준 수익, 알파 랩 v3(H0010~H0015) 구성요소 시험. 합성 자료만 쓴다(다운로드 없음)."""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import alpha_factory as af  # noqa: E402
import quant_alpha_lab_v3 as lab  # noqa: E402
from quant_core import validation_lab as vl  # noqa: E402


def gbm(T, mu=0.0003, sd=0.01, seed=0, p0=100.0):
    r = np.random.default_rng(seed).normal(mu, sd, T)
    return p0 * np.cumprod(1 + r)


def frame(close, dates, vol=1e6):
    c = np.asarray(close, float)
    return pd.DataFrame({"time": dates, "open": c * 0.999, "high": c * 1.004, "low": c * 0.996, "close": c,
                         "volume": np.full(len(c), vol)})


# ----------------------------------------------------------------------------- gauntlet 비용 기준·기준 수익

def test_gauntlet_net_of_costs_equals_explicit_gross(tmp_path, monkeypatch):
    import experiments
    monkeypatch.setattr(experiments, "path", lambda: tmp_path / "exp.jsonl")
    rng = np.random.default_rng(1)
    gross = rng.normal(0.0008, 0.01, 600)
    to = np.abs(rng.normal(0.05, 0.02, 600))
    net = gross - to * 15e-4
    pm = np.column_stack([net, net * 0.7, rng.normal(0, 0.01, 600)])
    a = vl.gauntlet(net, to, pm, cost_bps=15.0, n_trials=3, gross_returns=gross)
    b = vl.gauntlet(net, to, pm, cost_bps=15.0, n_trials=3, net_of_costs=True)
    assert a["cost_basis"] == "net+gross 명시" and b["cost_basis"] == "net(gross 복원)"
    assert a["checks"]["cost2x"]["value"] == pytest.approx(b["checks"]["cost2x"]["value"], rel=1e-9)
    assert a["checks"]["dsr"]["value"] == pytest.approx(b["checks"]["dsr"]["value"], rel=1e-12)
    # 하위호환: returns=gross 로 보면 net 을 넘길 때 2x 비용 Sharpe 가 더 낮다(이중 차감)
    c = vl.gauntlet(net, to, pm, cost_bps=15.0, n_trials=3)
    assert c["cost_basis"] == "returns=gross(하위호환)"
    assert c["checks"]["cost2x"]["value"] < a["checks"]["cost2x"]["value"]


def test_gauntlet_rejects_excess_matrix_with_reference():
    r = np.random.default_rng(2).normal(0.0005, 0.01, 300)
    pm = np.column_stack([r, r * 0.5])
    with pytest.raises(ValueError):
        vl.gauntlet(r, np.zeros(300), pm, excess_matrix=pm, n_trials=2, benchmark_returns=r * 0.9)
    with pytest.raises(ValueError):
        vl.gauntlet(r, np.zeros(300), pm, excess_matrix=pm, n_trials=2, risk_free_returns=np.full(300, 1e-4))


def test_spa_with_benchmark_and_rf():
    rng = np.random.default_rng(3)
    T = 1500
    bench = rng.normal(0.0005, 0.01, T)
    rf = np.full(T, 0.04 / 252)
    alpha = bench + 0.002 + rng.normal(0, 0.004, (T, 2)).T
    noise = bench - 0.0003 + rng.normal(0, 0.004, (T, 2)).T      # 알파 없음(비용만큼 열등)
    good = vl.hansen_spa(alpha.T, n_boot=300, benchmark_returns={"SPY": bench}, risk_free_returns=rf)
    bad = vl.hansen_spa(noise.T, n_boot=300, benchmark_returns={"SPY": bench}, risk_free_returns=rf)
    assert set(good["by_reference"]) == {"SPY", "rf"}
    assert good["p_value"] == max(good["by_reference"].values())
    assert good["p_value"] < 0.05
    assert bad["by_reference"]["SPY"] > 0.1 and bad["p_value"] > 0.1
    # 기준 없이는 예전 동작(입력이 곧 초과수익)
    old = vl.hansen_spa(alpha.T - bench[:, None], n_boot=300)
    assert "by_reference" not in old
    assert old["p_value"] == pytest.approx(good["by_reference"]["SPY"])


def test_gauntlet_with_rf_reports_basis(tmp_path):
    rng = np.random.default_rng(4)
    r = rng.normal(0.0006, 0.01, 800)
    pm = np.column_stack([r, r * 0.5, rng.normal(0, 0.01, 800)])
    g = vl.HoldoutGuard(800, 0.25, tmp_path / "h.json")
    res = vl.gauntlet(r, np.full(800, 0.01), pm, cost_bps=15.0, n_trials=3, guard=g, gross_returns=r + 0.01 * 15e-4,
                      benchmark_returns={"SPY": r * 0.5, "QQQ": r * 0.4}, risk_free_returns=np.full(800, 1e-4))
    assert res["sharpe_basis"] == "무위험 초과"
    assert set(res["checks"]["spa"]["by_reference"]) == {"SPY", "QQQ", "rf"}
    assert res["checks"]["holdout"]["value"] is not None


# ----------------------------------------------------------------------------- 자료 계층

def test_normalize_and_missing_loader_reason():
    d = pd.DataFrame({"time": ["2024-01-03T00:00:00-05:00", "2024-01-02T00:00:00-05:00", "2024-01-03T00:00:00-05:00"],
                      "Close": [10.0, -1.0, 11.0]})
    f = lab.normalize_frame(d)
    assert list(f.index) == [pd.Timestamp("2024-01-02"), pd.Timestamp("2024-01-03")]
    assert np.isnan(f["close"].iloc[0]) and f["close"].iloc[1] == 11.0

    def loader(name, kind):
        raise FileNotFoundError(name)
    df, why = lab.load_frame("ES", ("cme_futures",), loader)
    assert df is None and "ES" in why and "FileNotFoundError" in why


def test_rf_from_irx_is_lagged():
    rf = lab.rf_from_irx([4.0, 5.0, 6.0])
    assert np.isnan(rf[0]) and rf[1] == pytest.approx(0.04 / 252) and rf[2] == pytest.approx(0.05 / 252)


def test_evaluate_skips_when_loader_missing(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "cross_asset_data", None)     # import 실패를 흉내
    import experiments
    monkeypatch.setattr(experiments, "path", lambda: tmp_path / "exp.jsonl")
    out = tmp_path / "r.json"
    res = lab.evaluate(out, False, tmp_path, log=lambda *_: None)
    assert out.exists() and set(res["hypotheses"]) == set(lab.HYPS)
    assert all(h["skipped"] and "cross_asset_data" in h["reason"] for h in res["hypotheses"].values())
    assert res["holdout_reused"] is True


# ----------------------------------------------------------------------------- 시뮬레이터

def test_sim_book_lag_cash_and_financed_futures():
    T = 6
    R = np.full((T, 1), 0.01)
    rf = np.full(T, 0.001)
    s = lab.sim_book(R, {0: np.array([0.5])}, rf)
    assert s["gross"][1] == pytest.approx(0.001)                   # 결정 0 → 체결 1 → 수익 2부터
    assert s["gross"][2] == pytest.approx(0.5 * 0.01 + 0.5 * 0.001)
    assert s["turn_s"][2] == pytest.approx(0.5) and s["turn_f"].sum() == 0
    f = lab.sim_book(R, {0: np.array([1.0])}, rf, funded=[False], rolls=[4.0])
    assert f["gross"][2] == pytest.approx(0.01 + 0.001)            # 선물: 명목 수익 + 담보 현금 T-bill
    assert f["turn_f"][2] == pytest.approx(1.0 + 2 * 4.0 / 252, rel=1e-9)
    assert f["turn_s"].sum() == 0 and f["short"].sum() == 0
    sh = lab.sim_book(R, {0: np.array([-0.5])}, rf)
    assert sh["short"][2] == pytest.approx(0.5)
    v = lab.make_variant(sh)
    assert np.all(lab.vnet(v, 2.0) <= lab.vnet(v, 1.0) + 1e-15)


# ----------------------------------------------------------------------------- 신호: 인과성·값

def _panel(T=700, M=5, seed=0):
    return np.column_stack([gbm(T, 0.0004 * (j - 2), 0.012, seed + j) for j in range(M)])


def test_all_weight_functions_causal():
    C = _panel()
    T = len(C)
    vx = 15 + 5 * np.sin(np.arange(T) / 30)
    v3 = np.full(T, 17.0)
    X = np.column_stack([C, vx, v3])
    mrate = np.full(C.shape, 0.08)
    fns = {
        "tsmom": lambda x: lab.tsmom_vp(x),
        "allweather": lambda x: lab.allweather_targets(x[:, :5], x[:, 5], x[:, 6], "hrp", True),
        "sector": lambda x: lab.sector_targets(x[:, :3], x[:, 3:5], 2, True, "haven"),
        "trend": lambda x: lab.trend_dir(x),
        "overlay": lambda x: lab.overlay_targets(x, 0.10, True, mrate[:len(x)]),
        "ens": lambda x: lab.ens_weights(lab.rets(x)),
        "volmanage": lambda x: lab.vol_manage(lab.rets(x[:, 0]), np.ones(len(x))),
    }
    for k, fn in fns.items():
        res = af.lookahead_test(fn, X if k == "allweather" else C)
        assert res["ok"], (k, res)


def test_cn_signal_causal():
    T, N = 420, 45
    rng = np.random.default_rng(7)
    f = rng.normal(0, 0.01, (T, 3))
    g = np.repeat(np.arange(3), N // 3)
    R = 0.0003 + f[:, g] + rng.normal(0, 0.01, (T, N))
    C = 50 * np.cumprod(1 + R, axis=0)
    spy = gbm(T, 0.0003, 0.01, 99)
    O, H, L, V = C * 0.999, C * 1.004, C * 0.996, np.full_like(C, 1e6)
    X = np.column_stack([C, spy])
    res = af.lookahead_test(lambda x: lab.cn_signal(x, O, H, L, V, n_top=N), X, n_cuts=5)
    assert res["ok"], res


def test_tsmom_sign_recovery():
    T = 400
    C = np.column_stack([100 * np.exp(np.linspace(0, 0.5, T)), 100 * np.exp(np.linspace(0, -0.5, T))])
    C = C * (1 + 0.005 * np.sin(np.arange(T))[:, None])
    W = lab.tsmom_vp(C, 0.10)
    rows = W[np.all(np.isfinite(W), axis=1)]
    assert len(rows) > 0 and np.all(rows[:, 0] > 0) and np.all(rows[:, 1] < 0)
    assert np.all(np.abs(rows).sum(axis=1) <= 3.0 + 1e-12)


def test_vix_scale():
    s = lab.vix_scale([20, 30, np.nan, 25], [25, 25, 20, 25], derisk=0.5)
    assert list(s) == [1.0, 0.5, 1.0, 1.0]


def test_overlay_respects_loss_and_margin_bounds():
    T = 700
    C = np.column_stack([100 * np.exp(np.linspace(0, s * 0.8, T)) * (1 + 0.03 * np.sin(np.arange(T) / 3.0))
                         for s in (1, -1, 1, -1)])
    mrate = np.full(C.shape, 0.5)
    W = lab.overlay_targets(C, 0.40, True, mrate, gross_cap=10.0)
    d = lab.overlay_diagnostics(W, C, mrate, 1.5, 300)
    assert d["max_loss_est_target"] <= 0.028 + 1e-12
    assert d["max_margin_use_target"] <= 0.60 + 1e-12
    U = lab.overlay_targets(C, 0.40, False, None, gross_cap=10.0)
    assert np.nanmax(np.abs(U).sum(axis=1)) > np.nanmax(np.abs(W).sum(axis=1))


def test_inverse_variance_ensemble_weights():
    T = 300
    a = 0.01 * np.where(np.arange(T) % 2 == 0, 1.0, -1.0)
    X = np.column_stack([a, 2 * a])
    W = lab.ens_weights(X, "ivar", 21)
    row = W[np.all(np.isfinite(W), axis=1)][0]
    assert row == pytest.approx([0.8, 0.2])
    E = lab.ens_weights(X, "equal", 21)
    assert E[np.all(np.isfinite(E), axis=1)][0] == pytest.approx([0.5, 0.5])


def test_cluster_recovery():
    rng = np.random.default_rng(5)
    T, per = 300, 10
    f = rng.normal(0, 0.02, (T, 3))
    X = np.column_stack([f[:, k] + rng.normal(0, 0.004, T) for k in range(3) for _ in range(per)])
    lab_ = lab.cluster_labels(X, 3)
    groups = [set(lab_[k * per:(k + 1) * per]) for k in range(3)]
    assert all(len(g) == 1 for g in groups)
    assert len(set.union(*groups)) == 3


def test_sector_safe_haven_routing():
    T = 400
    up = 100 * np.exp(np.linspace(0, 0.4, T))
    down = 100 * np.exp(np.linspace(0, -0.4, T))
    Cs = np.column_stack([up, down, up * 1.01])
    Cz = np.column_stack([np.full(T, 100.0), np.full(T, 50.0)])
    W = lab.sector_targets(Cs, Cz, 3, True, "haven")
    row = W[np.all(np.isfinite(W), axis=1)][-1]
    assert row[1] == 0 and row[3] == pytest.approx(1 / 6) and row[4] == pytest.approx(1 / 6)
    assert row.sum() == pytest.approx(1.0)
    Wc = lab.sector_targets(Cs, Cz, 3, True, "cash")
    assert Wc[np.all(np.isfinite(Wc), axis=1)][-1].sum() == pytest.approx(2 / 3)


# ----------------------------------------------------------------------------- 끝단 실행(합성, 기록 없음)

def test_evaluate_end_to_end_synthetic(tmp_path, monkeypatch):
    import experiments
    monkeypatch.setattr(experiments, "path", lambda: tmp_path / "exp.jsonl")
    monkeypatch.setattr(lab, "MIN_EVAL_DAYS", 300)
    T = 1100
    dates = pd.bdate_range("2019-01-02", periods=T)
    store = {}
    names = sorted(set(lab.ETF_CROSS) | set(lab.ALLWEATHER) | set(lab.SECTORS) | set(lab.SAFE) | set(lab.ETF_PROXY.values()))
    for k, n in enumerate(names):
        store[(n, "cross_asset")] = frame(gbm(T, 0.0003, 0.011, 10 + k), dates)
    for k, n in enumerate(sorted(set(lab.CME_TSMOM) | set(lab.OVERLAY_FUT))):
        store[(n, "cme_futures")] = frame(gbm(T, 0.0002 * (1 if k % 2 else -1), 0.012, 100 + k), dates)
    store[("IRX", "cme_futures")] = frame(np.full(T, 4.0), dates)
    store[("VIX", "cross_asset")] = frame(18 + 6 * np.sin(np.arange(T) / 40.0), dates)
    store[("VIX3M", "cross_asset")] = frame(np.full(T, 20.0), dates)

    def loader(name, kind):
        if (name, kind) not in store:
            raise FileNotFoundError(f"{kind}/{name}")
        return store[(name, kind)]
    specs = {c: {"mult": 1000.0, "margin_init": 5000.0} for c in lab.OVERLAY_FUT if c != "CL"}
    out = tmp_path / "res.json"
    res = lab.evaluate(out, False, tmp_path, loader=loader, lister=lambda kind: [], contract_specs=specs, log=lambda *_: None)
    assert out.exists() and set(res["hypotheses"]) == set(lab.HYPS)
    H = res["hypotheses"]
    assert H["H0012"]["skipped"] and "nyse_daily" in H["H0012"]["reason"]
    for k in ("H0010", "H0011", "H0013", "H0014", "H0015"):
        h = H[k]
        assert not h["skipped"], (k, h.get("reason"))
        assert h["lookahead"]["ok"], (k, h["lookahead"])
        assert "holdout" in h["gauntlet"]["checks"] and h["holdout_reused"] is True
        cm = h["primary_stats"]["cost_matrix"]
        assert set(cm) == {"0.5", "1.0", "2.0", "3.0"} and cm["2.0"]["cagr"] <= cm["1.0"]["cagr"] + 1e-12
        assert h["gauntlet"]["sharpe_basis"] == "무위험 초과"
    assert set(H["H0011"]["gauntlet"]["checks"]["spa"]["by_reference"]) == {"SPY", "QQQ", "rf"}
    assert set(H["H0010"]["gauntlet"]["checks"]["spa"]["by_reference"]) == {"rf"}
    assert "portable_alpha_0.5x" in H["H0010"]["primary_stats"]
    assert "excess_vs_SPY" in H["H0013"]["primary_stats"]
    assert H["H0014"]["info"]["carry"].startswith("자료 없음")
    assert "CL" in H["H0014"]["info"]["excluded"]
    assert "futures_minus_etf_proxy_net_1x" in H["H0014"]
    assert any("생존편향" in s for s in res["limitations"]) and any("롤 조정" in s for s in res["limitations"])


def test_equity_universe_canonical_symbols_and_fresher_source():
    assert lab.canonical("brk.b") == "BRK-B" and {"SPY", "SMH"} <= lab.known_etfs()
    idx = pd.date_range("2024-01-01", periods=5)
    old = pd.DataFrame({"close": [1.0] * 3, "volume": [1.0] * 3}, index=idx[:3])
    new = pd.DataFrame({"close": [2.0] * 5, "volume": [1.0] * 5}, index=idx)
    got = lab.load_equity("AAA", lambda name, kind: old if kind == "nyse_daily" else new)
    assert len(got) == 5 and lab.load_equity("AAA", lambda name, kind: None) is None
    daily = lab.default_lister("daily")
    assert len(daily) < 600 and ("BRK-B" in daily or not daily)


def test_load_equity_drops_all_nan_close_source():
    idx = pd.date_range("2024-01-01", periods=5)
    dead = pd.DataFrame({"close": [np.nan] * 5, "volume": [1.0] * 5}, index=idx)
    good = pd.DataFrame({"close": [2.0] * 3, "volume": [1.0] * 3}, index=idx[:3])
    got = lab.load_equity("AAA", lambda name, kind: dead if kind == "nyse_daily" else good)
    assert len(got) == 3
    assert lab.load_equity("AAA", lambda name, kind: dead) is None


def test_rerun_uses_dev_window_only_and_reruns_ensemble(tmp_path, monkeypatch):
    import experiments
    import alpha_factory as af
    monkeypatch.setattr(experiments, "path", lambda: tmp_path / "exp.jsonl")
    monkeypatch.setattr(lab, "MIN_EVAL_DAYS", 100)
    monkeypatch.setattr(lab, "register_all", lambda record, log=print: {k: k for k in lab.HYPS})
    monkeypatch.setattr(af, "get", lambda hid: None)
    seen = []
    real = lab.vl.gauntlet

    def spy_gauntlet(returns, turnover, perf_matrix, **kw):
        refs = [kw["gross_returns"], kw["risk_free_returns"], *(kw["benchmark_returns"] or {}).values()]
        seen.append({len(returns), len(turnover), len(perf_matrix), *map(len, refs)})
        return real(returns, turnover, perf_matrix, **kw)
    monkeypatch.setattr(lab.vl, "gauntlet", spy_gauntlet)

    def build(seed):
        def fn(ctx, *_):
            T = ctx["T"]
            rng = np.random.default_rng(seed)
            W = np.full((T, 2), 0.5)
            R = rng.normal(0.0003, 0.01, (T, 2))
            V = {n: lab.simulate(W * k, R, ctx["rf"]) for n, k in (("a", 1.0), ("b", 0.5))}
            return {"variants": V, "primary": "a", "start": ctx["min_start"], "signal_fn": lambda X: X, "look_x": R[-100:]}
        return fn
    for i, k in enumerate(("H0010", "H0011", "H0012", "H0013", "H0014", "H0015")):
        monkeypatch.setattr(lab, "build_h" + k[1:], build(i))
    dates = pd.bdate_range("2019-01-02", periods=900)

    def loader(name, kind):
        return frame(np.full(900, 4.0) if name == "IRX" else gbm(900, seed=1), dates)
    out = tmp_path / "res.json"
    old = {"label": "old", "gauntlet": {"passed": True}}
    out.write_text(json.dumps({"hypotheses": {k: old for k in lab.HYPS}}), encoding="utf-8")
    res = lab.evaluate(out, True, tmp_path, loader=loader, lister=lambda kind: [], contract_specs={},
                       log=lambda *_: None, rerun=("H0012",))
    H = res["hypotheses"]
    assert H["H0010"] == old                                   # 입력이 같은 가설은 유지
    assert len(seen) == 2                                      # H0012 와 H0015 둘 다 재판정
    for h, lens in zip((H["H0012"], H["H0015"]), seen):
        assert h["rerun"] and h["stats_window"] == "dev"
        assert lens == {h["n_dev_days"]} and h["n_eval_days"] == h["n_dev_days"]
        assert h["holdout_descriptive"] is None and h["eval_end"] < str(dates[-1].date())
        assert not list(tmp_path.glob("holdout_*.json"))
