"""알파 랩 v4(MAC·CNB·HRPH·ENS) 구성요소 시험. 합성 자료만 쓴다(다운로드 없음). 모든 신호는 f(x[:t]) == f(x)[:t]."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import alpha_factory as af  # noqa: E402
import quant_alpha_lab_v4 as lab  # noqa: E402


def gbm(T, mu=0.0003, sd=0.01, seed=0, p0=100.0):
    r = np.random.default_rng(seed).normal(mu, sd, T)
    return p0 * np.cumprod(1 + r)


def frame(close, dates, vol=1e6):
    c = np.asarray(close, float)
    return pd.DataFrame({"time": dates, "open": c * 0.999, "high": c * 1.004, "low": c * 0.996, "close": c,
                         "volume": np.full(len(c), vol)})


def _panel(T=700, M=5, seed=0):
    return np.column_stack([gbm(T, 0.0004 * (j - 2), 0.012, seed + j) for j in range(M)])


def _vix(T):
    return 18 + 6 * np.sin(np.arange(T) / 30.0), np.full(T, 20.0)


def test_all_v4_signals_causal():
    C = _panel()
    T, M = C.shape
    vx, v3m = _vix(T)
    tnx, irx = 2 + np.sin(np.arange(T) / 50.0), np.full(T, 2.0)
    risk = np.array([1, 1, 0, 0, 1], bool)
    bond = np.array([0, 0, 1, 1, 0], bool)
    eq = np.array([1, 1, 0, 0, 0], bool)
    Xm = np.column_stack([C, tnx, irx, vx, v3m])
    Xh = np.column_stack([C, vx, v3m])
    nets = np.random.default_rng(3).normal(0.0003, 0.01, (T, 3))
    nets[:300, 2] = np.nan
    Xe = np.column_stack([nets, C[:, 0], vx, v3m])
    fns = {
        "trend": (lambda x: lab.trend_score(x), C),
        "mac": (lambda x: lab.mac_targets(x[:, :M], x[:, M], x[:, M + 1], x[:, M + 2], x[:, M + 3], risk, bond), Xm),
        "mac_nocarry_nocrash": (lambda x: lab.mac_targets(x[:, :M], x[:, M], x[:, M + 1], x[:, M + 2], x[:, M + 3], risk, bond,
                                                          use_carry=False, use_crash=False), Xm),
        "hrp_base": (lambda x: lab.hrp_scaled_base(x), C),
        "ivp_unlev": (lambda x: lab.hrp_scaled_base(x, "ivp", None), C),
        "hedge": (lambda x: lab.hedge_targets(x[:, :M], x[:, M], x[:, M + 1], eq), Xh),
        "lever_cost": (lambda x: lab.lever_cost(lab.hrp_scaled_base(x), np.ones(M, bool)), C),
        "regime": (lambda x: lab.regime_state(x[:, 3], x[:, 4], x[:, 5]), Xe),
        "ens": (lambda x: lab.regime_weights(x[:, :3], lab.regime_state(x[:, 3], x[:, 4], x[:, 5])), Xe),
        "ens_nopurge": (lambda x: lab.regime_weights(x[:, :3], lab.regime_state(x[:, 3], x[:, 4], x[:, 5]), purge=0, embargo=0), Xe),
    }
    for k, (fn, x) in fns.items():
        res = af.lookahead_test(fn, x)
        assert res["ok"], (k, res)


@pytest.mark.parametrize("buffer", [True, False])
def test_cnb_signal_causal(buffer):
    T, N = 420, 48
    rng = np.random.default_rng(7)
    f = rng.normal(0, 0.01, (T, 3))
    g = np.repeat(np.arange(3), N // 3)
    R = 0.0003 + f[:, g] + rng.normal(0, 0.01, (T, N))
    C = 50 * np.cumprod(1 + R, axis=0)
    spy = gbm(T, 0.0003, 0.01, 99)
    O, H, L, V = C * 0.999, C * 1.004, C * 0.996, np.full_like(C, 1e6)
    X = np.column_stack([C, spy])
    res = af.lookahead_test(lambda x: lab.cnb_signal(x, O, H, L, V, n_top=N, buffer=buffer), X, n_cuts=5)
    assert res["ok"], res


def test_buffer_pick_keeps_held_inside_exit_band():
    order = ["a", "b", "c", "d", "e", "f"]
    assert lab.buffer_pick(order, set(), 2, 3) == ["a", "b"]
    assert lab.buffer_pick(order, {"c"}, 2, 3) == ["c", "a"]          # c 는 이탈 구간(상위 3) 안이라 유지
    assert lab.buffer_pick(order, {"d"}, 2, 3) == ["a", "b"]          # d 는 밖이라 청산
    assert lab.buffer_pick(order, {"b", "c"}, 2, 3) == ["b", "c"]


def test_crash_filter_removes_risk_longs_only():
    T = 400
    up = 100 * np.exp(np.linspace(0, 0.5, T))
    dn = 100 * np.exp(np.linspace(0, -0.5, T))
    C = np.column_stack([up, dn, up]) * (1 + 0.004 * np.sin(np.arange(T)))[:, None]
    vx = np.where(np.arange(T) >= 350, 30.0, 15.0)
    v3m = np.full(T, 20.0)
    z = np.zeros(T)
    risk = np.array([True, True, False])
    W = lab.mac_targets(C, z, z, vx, v3m, risk, np.zeros(3, bool), use_carry=False)
    assert W[340, 0] > 0 and W[340, 1] < 0 and W[340, 2] > 0
    assert W[360, 0] == 0 and W[360, 1] < 0 and W[360, 2] > 0          # 위험자산 롱만 0, 숏·비위험 유지


def test_bond_carry_blend():
    s = lab.carry_score([3.0, 1.0, np.nan], [2.0, 2.0, 2.0], [False, True])
    assert s.tolist() == [[0.0, 1.0], [0.0, -1.0], [0.0, 0.0]]


def test_hedge_shorts_es_equal_to_equity_sleeve_on_backwardation():
    C = _panel(T=500, M=4)
    vx = np.where(np.arange(500) % 2 == 0, 25.0, 15.0)
    v3m = np.full(500, 20.0)
    eq = np.array([True, True, False, False])
    W = lab.hedge_targets(C, vx, v3m, eq, tv=None)
    i = 300
    assert W[i, -1] == pytest.approx(-W[i, :2].sum())
    assert W[i + 1, -1] == 0.0
    N = lab.hedge_targets(C, vx, v3m, eq, tv=None, hedge=False)
    assert np.nanmax(np.abs(N[:, -1])) == 0.0


def test_hrp_vol_target_and_cap():
    C = _panel(T=500, M=4)
    W = lab.hrp_scaled_base(C, "hrp", 0.12, 2.0)
    rows = W[np.all(np.isfinite(W), axis=1)]
    assert len(rows) and np.all(rows.sum(axis=1) <= 2.0 + 1e-9) and np.all(rows >= 0)
    U = lab.hrp_scaled_base(C, "hrp", None)
    assert np.allclose(U[np.all(np.isfinite(U), axis=1)].sum(axis=1), 1.0)
    lc = lab.lever_cost(np.array([[1.5, 0.5], [np.nan, np.nan], [np.nan, np.nan], [0.5, 0.2]]), np.array([True, True]))
    assert lc[:2].tolist() == [0.0, 0.0] and lc[2] == pytest.approx(1.0 * lab.LEVER_SPREAD / 252)


def test_regime_weights_ignore_purged_embargoed_days():
    T = 900
    rng = np.random.default_rng(1)
    X = rng.normal(0.0004, 0.01, (T, 2))
    reg = np.ones(T)
    W = lab.regime_weights(X, reg, step=21)
    i = max(k for k in range(T) if np.all(np.isfinite(W[k])))
    Y = X.copy()
    Y[i - 25: i + 1] = 0.5                                             # 정제+엠바고(26일) 안의 값은 비중에 영향이 없어야 한다
    W2 = lab.regime_weights(Y, reg, step=21)
    assert W2[i] == pytest.approx(W[i])
    assert W[i].sum() == pytest.approx(1.0)
    W3 = lab.regime_weights(Y, reg, step=21, purge=0, embargo=0)
    assert not np.allclose(W3[i], W[i])


def test_regime_conditioning_prefers_component_good_in_current_regime():
    T = 1000
    reg = np.where((np.arange(T) // 50) % 2 == 0, 1.0, 0.0)
    a = np.where(reg == 1, 0.002, -0.002) + 0.001 * np.sin(np.arange(T))
    b = np.where(reg == 1, -0.002, 0.002) + 0.001 * np.cos(np.arange(T))
    W = lab.regime_weights(np.column_stack([a, b]), reg, step=1, start=700)
    on = [i for i in range(700, T) if reg[i] == 1]
    off = [i for i in range(700, T) if reg[i] == 0]
    assert np.mean(W[on, 0]) > 0.6 and np.mean(W[off, 1]) > 0.6


def test_evaluate_end_to_end_synthetic_counts_all_trials(tmp_path, monkeypatch):
    import experiments
    monkeypatch.setattr(experiments, "path", lambda: tmp_path / "exp.jsonl")
    experiments.log("prior", 219, [], "이전 가설")
    monkeypatch.setattr(lab, "MIN_EVAL_DAYS", 300)
    T = 1100
    dates = pd.bdate_range("2019-01-02", periods=T)
    store = {}
    for k, n in enumerate(sorted(set(lab.MAC_ETF) | set(lab.HRP_ASSETS) | {"QQQ"})):
        store[(n, "cross_asset")] = frame(gbm(T, 0.0003, 0.011, 10 + k), dates)
    for k, n in enumerate(lab.FUT8):
        store[(n, "cme_futures")] = frame(gbm(T, 0.0002 * (1 if k % 2 else -1), 0.012, 100 + k), dates)
    store[("IRX", "cme_futures")] = frame(np.full(T, 4.0), dates)
    store[("TNX", "cme_futures")] = frame(4.0 + np.sin(np.arange(T) / 80.0), dates)
    store[("VIX", "cme_futures")] = frame(18 + 6 * np.sin(np.arange(T) / 40.0), dates)
    store[("VIX3M", "cme_futures")] = frame(np.full(T, 20.0), dates)

    def loader(name, kind):
        if (name, kind) not in store:
            raise FileNotFoundError(f"{kind}/{name}")
        return store[(name, kind)]
    out = tmp_path / "res.json"
    res = lab.evaluate(out, False, tmp_path, loader=loader, lister=lambda kind: [], log=lambda *_: None)
    assert out.exists() and set(res["hypotheses"]) == set(lab.HYPS)
    assert res["config"]["dsr_n_trials"] == 219 + lab.N_NEW_VARIANTS
    H = res["hypotheses"]
    assert H["CNB"]["skipped"]
    for k in ("MAC", "HRPH", "ENS"):
        h = H[k]
        assert not h["skipped"], (k, h.get("reason"))
        assert h["lookahead"]["ok"], (k, h["lookahead"])
        assert h["gauntlet"]["n_trials"] == 219 + lab.N_NEW_VARIANTS
        assert len(h["variants"]) == 4 and "holdout" in h["gauntlet"]["checks"]
        cm = h["primary_stats"]["cost_matrix"]
        assert set(cm) == {"0.5", "1.0", "2.0", "3.0"} and cm["3.0"]["cagr"] <= cm["0.5"]["cagr"] + 1e-12
        assert h["gauntlet"]["sharpe_basis"] == "무위험 초과"
    assert set(H["HRPH"]["gauntlet"]["checks"]["spa"]["by_reference"]) == {"SPY", "QQQ", "rf"}
    assert set(H["MAC"]["gauntlet"]["checks"]["spa"]["by_reference"]) == {"rf"}
    assert H["ENS"]["info"]["components"] == ["MAC", "HRPH"]
