"""실데이터 평가 함수 검증. 합성 소형 패널·tmp_path 만 사용(140MB 실데이터는 읽지 않는다)."""
import gzip
import json

import numpy as np
import pandas as pd
import pytest

import quant_real_eval as q
from quant_core import validation_lab as vl


def _panel(T=420, N=30, seed=0):
    rng = np.random.default_rng(seed)
    r = rng.normal(0.0004, 0.012, (T, N))
    r[0] = 0
    close = 50 * np.cumprod(1 + r, axis=0)
    idx = pd.bdate_range("2020-01-01", periods=T)
    return pd.DataFrame(close, index=idx, columns=[f"S{i}" for i in range(N)]), rng


def test_cost_matrix_monotone():
    rng = np.random.default_rng(1)
    g = rng.normal(0.0005, 0.01, 500)
    to = np.abs(rng.normal(0.05, 0.02, 500))
    m = q.cost_matrix(g, to)
    keys = sorted(m, key=float)
    tot = [m[k]["total"] for k in keys]
    sh = [m[k]["sharpe"] for k in keys]
    assert all(a > b for a, b in zip(tot, tot[1:]))
    assert all(a > b for a, b in zip(sh, sh[1:]))
    assert set(keys) == {"0.5", "1.0", "2.0", "3.0"}


def test_simulate_causal_and_cost_turnover():
    close, rng = _panel()
    R = np.vstack([np.full((1, 30), np.nan), close.to_numpy()[1:] / close.to_numpy()[:-1] - 1])
    w = np.zeros(30)
    w[:5] = 0.2
    g, to = q.simulate(R, {260: w})
    assert g[:261 + q.LAG].sum() == 0 and to[:261 + q.LAG].sum() == 0     # 결정일 이전·체결일 이전엔 수익 없음
    assert to[260 + 1 + q.LAG] == pytest.approx(1.0)
    # 결정일 이후 가격을 바꿔도 결정 시점 이전 구간 결과는 같다
    R2 = R.copy()
    R2[300:] *= 3
    g2, _ = q.simulate(R2, {260: w})
    assert np.allclose(g[:300], g2[:300])


def test_weights_use_only_past_data():
    close, _ = _panel(T=420)
    dvol = close * 1e6
    sch, _ = q.build_schedule(close, dvol, 25, q.w_eq, start=300, step=21)
    close2 = close.copy()
    close2.iloc[330:] *= 1.7                          # 미래 변경
    dvol2 = close2 * 1e6
    sch2, _ = q.build_schedule(close2, dvol2, 25, q.w_eq, start=300, step=21)
    for i in sch:
        if i < 330:
            assert np.allclose(sch[i], sch2[i])
    assert all(abs(w.sum() - 1) < 1e-9 for w in sch.values())


def test_market_signals_causal():
    rng = np.random.default_rng(3)
    x = 100 * np.cumprod(1 + rng.normal(0.0003, 0.01, 420))
    full = q.exposure_from_signals(q.market_signals(x), True, True, True)
    part = q.exposure_from_signals(q.market_signals(x[:350]), True, True, True)
    assert np.allclose(full[:350], part)
    assert full.min() >= 0.2 and full.max() <= 1.0


def test_vol_target_and_overlay_lag():
    rng = np.random.default_rng(4)
    g = rng.normal(0, 0.02, 300)
    e = q.vol_target_exposure(g, 0.10)
    assert e.max() <= 1.0 and e.min() >= 0.2
    g2 = g.copy()
    g2[200:] *= 5
    assert np.allclose(q.vol_target_exposure(g2, 0.10)[:201], e[:201])        # 시차 1: t 값은 g[:t] 만 사용
    gg, tt = q.apply_exposure(g, np.full(300, 0.1), np.full(300, 0.5))
    assert gg[5] == pytest.approx(0.5 * g[5]) and gg[0] == pytest.approx(g[0])  # 초기 delay 구간은 노출 1


def test_sealed_holdout_opens_once(tmp_path):
    rng = np.random.default_rng(5)
    n = 400
    r = rng.normal(0.001, 0.01, n)
    to = np.full(n, 0.02)
    pm = rng.normal(0.0005, 0.01, (n, 4))
    log = tmp_path / "hold.json"
    res = q.sealed_gauntlet({"id": "X", "statement": "t"}, r, to, pm, pm, log, False, None)
    assert "holdout" in res["checks"]
    assert len(json.loads(log.read_text())) == 1
    res2 = q.sealed_gauntlet({"id": "X", "statement": "t"}, r, to, pm, pm, log, False, None)   # 재열람
    assert res2["passed"] is False and res2.get("error") is True
    assert len(json.loads(log.read_text())) == 1


def test_load_panel_and_schema(tmp_path):
    d = tmp_path / "daily"
    d.mkdir()
    idx = pd.bdate_range("2020-01-01", periods=400)

    def write(sym, drift):
        rng = np.random.default_rng(abs(hash(sym)) % 1000)
        c = 20 * np.cumprod(1 + rng.normal(drift, 0.01, 400))
        df = pd.DataFrame({"time": idx.strftime("%Y-%m-%d"), "open": c, "high": c, "low": c, "close": c, "volume": 1_000_000})
        with gzip.open(d / f"{sym}_.csv.gz", "wt") as f:
            df.to_csv(f, index=False)
    for s in ["QQQ", "AAA", "BBB", "ETFX"]:
        write(s, 0.0004)
    sym = tmp_path / "symbols.csv"
    sym.write_text("symbol,name,etf,status\nAAA,a,False,N\nBBB,b,False,N\nETFX,e,True,N\nQQQ,q,True,N\n")
    close, dvol, qqq = q.load_panel(d, sym)
    assert list(close.columns) == ["AAA", "BBB"] and len(qqq) == 400 and close.shape == dvol.shape
    st = q.perf_stats(np.full(252, 0.001))
    assert set(st) >= {"cagr", "vol", "sharpe", "mdd", "total"} and st["mdd"] == 0.0
    y = q.yearly_returns(np.full(400, 0.0005), idx)
    assert set(y) == {"2020", "2021"}


def test_universe_and_cap():
    rng = np.random.default_rng(6)
    win = rng.normal(0, 0.01, (252, 10))
    win[5, 3] = np.nan                                  # 결측 종목 제외
    u = q.pick_universe(win, np.full(10, 20.0), np.arange(10, dtype=float), 4)
    assert 3 not in u and len(u) == 4 and 9 in u
    w = q._cap(np.array([10.0, 1, 1, 1, 1, 1, 1, 1, 1, 1] * 3), 0.1)
    assert w.max() <= 0.1 + 1e-9 and w.sum() == pytest.approx(1)
