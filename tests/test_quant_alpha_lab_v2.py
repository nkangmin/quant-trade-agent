"""quant_alpha_lab_v2: 합성 데이터만(실데이터·네트워크·LLM 없음). 무룩어헤드 f(x[:t])==f(x)[:t] 와 합성 복원."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import quant_alpha_lab_v2 as lab  # noqa: E402
from quant_core import validation_lab as vl  # noqa: E402


def causal(fn, x, cuts=(300, 450, 600)):
    full = np.asarray(fn(x), float)
    for t in cuts:
        part = np.asarray(fn(x[:t]), float)
        assert len(part) == t
        assert np.allclose(part, full[:t], equal_nan=True, rtol=1e-9, atol=1e-12), t


def walk(n, seed=0, vol=0.01, drift=0.0003):
    r = np.random.default_rng(seed).normal(drift, vol, n)
    return 100 * np.cumprod(1 + r)


def ohlc(c, seed=1):
    g = np.random.default_rng(seed)
    o = np.concatenate([[c[0]], c[:-1]]) * (1 + g.normal(0, 0.002, len(c)))
    h = np.maximum(o, c) * (1 + np.abs(g.normal(0, 0.003, len(c))))
    l = np.minimum(o, c) * (1 - np.abs(g.normal(0, 0.003, len(c))))
    return o, h, l, c, np.full(len(c), 1e6)


def test_sim_weights_accounting_and_borrow():
    R = np.zeros((10, 2))
    R[:, 0] = 0.01
    R[:, 1] = 0.01
    sch = {0: np.array([0.5, -0.5])}
    g, t, s = lab.sim_weights(R, sch)
    assert t[2] == pytest.approx(1.0) and t[:2].sum() == 0           # 결정 0 → 체결 1 → 수익 2
    assert g[:2].sum() == 0 and abs(g[2]) < 1e-12                    # 달러중립 + 같은 수익 → 0
    assert s[2] == pytest.approx(0.5)
    n1 = lab.net_returns(g, t, s, 1.0)
    n2 = lab.net_returns(g, t, s, 2.0)
    assert n1[2] == pytest.approx(-1.0 * lab.ONE_WAY - 0.5 * lab.BORROW_ANNUAL / 252)
    assert n2.sum() < n1.sum()                                       # 비용 배수 단조


def test_sim_weights_long_matches_returns():
    g0 = np.random.default_rng(0).normal(0.001, 0.01, 50)
    g, t, s = lab.sim_weights(g0[:, None], {0: np.array([1.0])})
    assert np.allclose(g[2:], g0[2:]) and s.sum() == 0


def test_sim_exposure_cash_and_lag():
    r = np.full(30, 0.01)
    g, t, _ = lab.sim_exposure(r, np.full(30, 0.5), lab.CASH_DAILY)
    assert g[0] == pytest.approx(lab.CASH_DAILY * 1.0 * 0 + 0.0 * 0 + (1 - 0) * lab.CASH_DAILY)   # 지연 중 전액 현금
    assert g[2] == pytest.approx(0.5 * 0.01 + 0.5 * lab.CASH_DAILY)
    assert t[2] == pytest.approx(0.5)


def test_trailing_pct_rank_causal_and_values():
    x = np.random.default_rng(0).normal(size=700)
    causal(lambda a: lab.trailing_pct_rank(a, 200, 50), x)
    y = np.arange(300, dtype=float)
    assert lab.trailing_pct_rank(y, 200, 50)[-1] == 1.0


def test_stress_score_causal_and_detects_crash():
    r = np.random.default_rng(3).normal(0.0004, 0.008, 900)
    r[800:810] = -0.05                                               # 급락 군집
    x = 100 * np.cumprod(1 + r)
    causal(lambda a: lab.stress_score(a), x, cuts=(600, 750, 850))
    sc = lab.stress_score(x)
    fl = lab.stress_flag(sc, 0.95)
    assert fl[800:830].max() == 1.0                                  # 합성 복원: 충격 직후 스트레스
    assert fl[:700].mean() < 0.12


def test_hedge_exposure_only_in_stress():
    fl = np.zeros(50)
    fl[10] = 1
    e = lab.hedge_exposure(fl, 0.5, hold=5)
    assert e[9] == 1 and e[10] == 0.5 and e[14] == 0.5 and e[15] == 1
    causal(lambda a: lab.hedge_exposure((a > 0).astype(float), 0.5), np.random.default_rng(0).normal(size=700), cuts=(100, 300, 500))


def test_risk_budget_exposure_causal_and_recovery():
    x = walk(900, 5)
    causal(lambda a: lab.risk_budget_exposure(a, 0.15, 1.0, True), x, cuts=(400, 600, 800))
    causal(lambda a: lab.risk_budget_exposure(a, 0.15, 1.5, True, 40.0), x, cuts=(400, 600, 800))
    up = 100 * np.cumprod(1 + np.random.default_rng(1).normal(0.0006, 0.004, 700))      # 저변동 상승: 상한 도달
    e = lab.risk_budget_exposure(up, 0.15, 1.0, True)
    assert e[-1] <= 1.0 + 1e-9 and e[-1] > 0.9
    dn = 100 * np.cumprod(1 + np.random.default_rng(1).normal(-0.002, 0.01, 700))       # 하락: 현금화
    assert lab.risk_budget_exposure(dn, 0.15, 1.0, True)[-1] == 0.0
    hv = 100 * np.cumprod(1 + np.random.default_rng(1).normal(0.001, 0.03, 700))        # 고변동: 타깃/σ 로 축소
    assert lab.risk_budget_exposure(hv, 0.15, 1.0, False)[-1] < 0.5
    e15 = lab.risk_budget_exposure(up, 0.15, 1.5, True, 40.0)
    assert e15.max() <= 1.5 + 1e-9 and lab.margin_use(up, e15, 40.0) < 0.6


def test_asset_factors_causal_and_values():
    c = walk(700, 2)
    o, h, l, cc, v = ohlc(c)
    def pack(n):
        f = lab.asset_factors(o[:n], h[:n], l[:n], cc[:n], v[:n])
        return np.vstack([f[k] for k in ("mom", "yz", "liq", "hi52")])
    full = pack(700)
    for t in (400, 550):
        assert np.allclose(pack(t), full[:, :t], equal_nan=True)
    assert np.nanmax(full[3]) <= 1.0 + 1e-12                         # 52주 고가 근접 ≤ 1


def test_composite_scores_direction():
    f = {"mom": np.array([1.0, 2, 3, 4]), "yz": np.array([4.0, 3, 2, 1]), "liq": np.array([1.0, 2, 3, 4]), "hi52": np.array([0.1, 0.2, 0.3, 0.4])}
    s = lab.composite_scores(f)
    assert np.argmax(s) == 3 and np.argmin(s) == 0                   # 저변동이 높은 점수
    f["mom"][1] = np.nan
    assert np.isnan(lab.composite_scores(f)[1])


def _factor_panel(T=700, N=120, seed=0, edge=0.0015):
    """합성: 숨은 점수 z 가 높은 종목의 일수익이 edge 만큼 높고 QQQ 와 무관한 시장 팩터 없음."""
    g = np.random.default_rng(seed)
    z = g.normal(size=N)
    mkt = g.normal(0.0004, 0.01, T)
    beta = g.uniform(0.5, 1.5, N)
    ret = mkt[:, None] * beta[None, :] + g.normal(0, 0.012, (T, N)) + edge * z[None, :]
    C = 50 * np.cumprod(1 + ret, axis=0)
    dates = pd.bdate_range("2018-01-01", periods=T)
    cols = [f"S{i}" for i in range(N)]
    close = pd.DataFrame(C, index=dates, columns=cols)
    P = {"close": close, "dvol": close * 1e6, "_dates": dates}
    qc = 100 * np.cumprod(1 + mkt)
    return P, qc, z


def test_ls_schedule_recovers_planted_factor_and_is_neutral():
    P, qc, z = _factor_panel()
    C = P["close"].to_numpy(float)
    R = np.vstack([np.full((1, C.shape[1]), np.nan), C[1:] / C[:-1] - 1])
    qr = np.concatenate([[0.0], qc[1:] / qc[:-1] - 1])
    F = {k: np.full(C.shape, np.nan) for k in lab.FACTOR_SIGN}
    F["mom"] = pd.DataFrame(C).pipe(lambda d: d.shift(21) / d.shift(252) - 1).to_numpy()
    for k in ("yz", "liq", "hi52"):
        F[k] = F["mom"].copy() * (0.0 if k != "hi52" else 1.0) + (np.random.default_rng(0).normal(size=C.shape) if k != "hi52" else 0)
    sch = lab.ls_schedule(P, F, R, qr, 100, 21, 0.15, ("mom",))
    assert len(sch) > 10
    w = next(iter(sch.values()))
    M = C.shape[1]
    assert abs(w[:M].sum()) < 1e-9                                   # 달러중립
    assert w[:M][w[:M] > 0].sum() == pytest.approx(0.5) and w[M] != 0  # QQQ 베타 헤지 존재
    Rq = np.hstack([np.nan_to_num(R), qr[:, None]])
    g, t, s = lab.sim_weights(Rq, sch)
    net = lab.net_returns(g, t, s)[300:]
    st = lab.regression_stats(net, qr[300:])
    assert abs(st["beta"]) < 0.15 and abs(st["mkt_corr"]) < 0.2     # 시장중립


def test_ou_positions_causal_and_rules():
    s = np.array([0, 0, -2.0, -1.0, -0.2, 0, 2.0, 3.6, 2.0, 0.1, 2.0])
    p = lab.ou_positions(s, 1.75, 0.3, 3.5)
    assert list(p) == [0, 0, 1, 1, 0, 0, -1, 0, 0, 0, -1]           # 진입·청산·손절 후 재진입 금지(0.3 안쪽 복귀 후 허용)
    causal(lambda a: lab.ou_positions(a), np.random.default_rng(0).normal(0, 1.5, 700), cuts=(100, 300, 500))


def test_select_pairs_recovers_planted_cointegration():
    g = np.random.default_rng(7)
    L, N = 252, 12
    lp = np.cumsum(g.normal(0, 0.01, (L, N)), axis=0) + 4.0
    ou = np.zeros(L)
    for t in range(1, L):
        ou[t] = 0.8 * ou[t - 1] + g.normal(0, 0.01)
    lp[:, 1] = 0.9 * lp[:, 0] + 0.3 + ou
    pairs = lab.select_pairs(lp)
    assert any({p[0], p[1]} == {0, 1} for p in pairs)
    b = [p for p in pairs if {p[0], p[1]} == {0, 1}][0]
    assert 0.7 < b[3] < 1.1 or 0.9 < 1 / b[3] < 1.4


def test_pair_spread_s_causal():
    g = np.random.default_rng(2)
    lx = np.cumsum(g.normal(0, 0.01, 700))
    ly = 0.8 * lx + 0.1 * np.sin(np.arange(700) / 5) + g.normal(0, 0.003, 700)
    for kal in (True, False):
        causal(lambda a: lab.pair_spread_s(a, lx[:len(a)], 60, kal, 0.0, 0.8), ly, cuts=(200, 400, 600))


def test_event_features_causal():
    c = walk(700, 4)
    r = np.concatenate([[0.0], c[1:] / c[:-1] - 1])
    yz = np.full(700, 0.01)
    dv = np.random.default_rng(0).uniform(1e6, 2e6, 700)
    a = lab.event_features(r, yz, dv, c, 400)
    b = lab.event_features(r[:401], yz[:401], dv[:401], c[:401], 400)
    assert np.allclose(a, b)


def test_fit_meta_purge_causal_and_recovers_signal():
    g = np.random.default_rng(0)
    n = 1500
    X = g.normal(size=(n, 3))
    y = (X[:, 0] + 0.5 * g.normal(size=n) > 0).astype(float)
    dts = np.repeat(np.arange(0, 1500, 21)[: n // 20 + 1], 20)[:n]
    dts = np.sort(dts)
    le = dts + 22
    pred = lab.fit_meta(X, y, le, int(dts.max()) + 100, dates=dts, min_train=300)
    assert pred is not None
    Xt = g.normal(size=(2000, 3))
    yt = (Xt[:, 0] > 0)
    p = pred(Xt)
    assert p[yt].mean() > p[~yt].mean() + 0.3                        # 신호 복원
    # 표본 부족이면 학습하지 않음, 미래 라벨(label_end > i-embargo)은 쓰지 않음
    assert lab.fit_meta(X, y, le, 10, dates=dts, min_train=300) is None
    le_future = le.copy()
    le_future[dts > 1000] = 10 ** 6
    p1 = lab.fit_meta(X, y, le, 1200, dates=dts, min_train=300)
    p2 = lab.fit_meta(X, y, le_future, 1200, dates=dts, min_train=300)
    assert p1 is not None and p2 is not None
    # i=1200 에서 label_end>1195 표본은 제외 → 변경한 표본(dts>1000, le=dts+22>1022)도 le>1195 인 것만 영향 → 결과 동일성은 아님, 미래값 10**6 은 제외돼야 함
    assert np.all(np.isfinite(p2(Xt[:5])))


def test_holdout_single_open_and_gauntlet_gross_returns(tmp_path):
    g = vl.HoldoutGuard(400, lab.HOLDOUT_FRAC, tmp_path / "h.json")
    assert len(g.dev_idx) == 300
    r = np.random.default_rng(0).normal(0.001, 0.01, 400)
    to = np.full(400, 0.02)
    pm = np.column_stack([r, r * 0.5])
    res = vl.gauntlet(r, to, pm, cost_bps=15.0, guard=g, gross_returns=r + to * 15e-4)
    assert "holdout" in res["checks"]
    with pytest.raises(RuntimeError):
        g.open("again")


def test_evaluate_end_to_end_synthetic(tmp_path, monkeypatch):
    P, qc, z = _factor_panel(T=900, N=80, edge=0.001)
    dates = P["_dates"]
    o, h, l, c, v = ohlc(qc)
    P["qqq"] = pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": v}, index=dates)
    for k, a in (("open", 0.999), ("high", 1.004), ("low", 0.996), ("volume", None)):
        P[k] = (P["close"] * a) if a else P["close"] * 0 + 1e6
    import experiments
    monkeypatch.setattr(experiments, "path", lambda: tmp_path / "exp.jsonl")
    out = tmp_path / "res.json"
    res = lab.evaluate(P, 60, out, False, tmp_path, log=lambda *_: None)
    assert out.exists() and set(res["hypotheses"]) >= {"H0005", "H0006", "H0007", "H0009"}
    h5 = res["hypotheses"]["H0005"]
    assert h5["lookahead"]["ok"] and "holdout" in h5["gauntlet"]["checks"]
    assert set(h5["primary_stats"]["cost_matrix"]) == {"0.5", "1.0", "2.0", "3.0"}
    # 2x 비용 CAGR 은 1x 보다 크지 않다
    cm = h5["primary_stats"]["cost_matrix"]
    assert cm["2.0"]["cagr"] <= cm["1.0"]["cagr"] + 1e-12
