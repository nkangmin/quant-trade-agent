import numpy as np
import pandas as pd
import pytest

import alpha_combiner as ac
import common
import data_lake


def _panel(n=420, m=6, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2017-01-02", periods=n)
    close = pd.DataFrame(100 * np.exp(rng.normal(0, 0.01, (n, m)).cumsum(0)), idx, list("ABCDEF")[:m])
    return {"close": close, "open": close.shift(1).bfill() * np.exp(rng.normal(0, 0.003, (n, m)))}


def test_signals_do_not_look_ahead():
    p = _panel()
    full = ac.orthogonalize(ac.raw_signals(p))
    cut = ac.orthogonalize(ac.raw_signals({k: v.iloc[:350] for k, v in p.items()}))
    for name, df in cut.items():
        np.testing.assert_allclose(df.to_numpy(), full[name].iloc[:350].to_numpy(), atol=1e-9)


def test_orthogonalized_signals_are_uncorrelated_each_day():
    out = list(ac.orthogonalize(ac.raw_signals(_panel())).values())
    last = np.stack([df.iloc[-1].to_numpy() for df in out])
    gram = last @ last.T
    np.testing.assert_allclose(gram - np.diag(np.diag(gram)), 0, atol=1e-8)


def test_netting_never_trades_more_than_siloed():
    p = _panel()
    rets = p["close"].pct_change(fill_method=None)
    rep = ac.netting_report(ac.orthogonalize(ac.raw_signals(p)), ac.covariances(rets), rets.to_numpy())
    assert rep["netted_turnover_per_year"] <= rep["siloed_turnover_per_year"] + 1e-9
    assert 0 <= rep["turnover_saving"] <= 1


def test_simulate_fills_next_close_and_charges_cost():
    aim = np.zeros((4, 1))
    aim[0] = 0.2  # 0일 종가 신호
    r = np.array([[0.0], [0.5], [0.1], [0.0]])
    out = ac.simulate(aim, r, bps=10, overlay=False)
    w = 0.2 * ac.TRADE_RATE  # 1일 종가 체결
    assert out["net"][1] == -w * 10 / 1e4  # 1일의 +50% 는 받지 못한다
    assert out["net"][2] > w * 0.1 * 0.9


def test_weights_long_only_capped():
    p = _panel()
    rets = p["close"].pct_change(fill_method=None)
    w = ac.aim_weights(sum(ac.orthogonalize(ac.raw_signals(p)).values()), ac.covariances(rets))
    assert w.min() >= 0 and w.max() <= ac.MAX_WEIGHT + 1e-12 and w.sum(axis=1).max() <= 1 + 1e-9


def test_cot_uses_only_published_reports():
    weeks = pd.date_range("2017-01-03", periods=120, freq="7D")

    def series(name):
        v = np.arange(120.0) ** 2 if name.endswith("noncomm_long") else np.full(120, 1000.0)
        return pd.DataFrame({"date": weeks, "value": v, "available_at": weeks + pd.Timedelta(days=3)})

    idx = pd.DatetimeIndex([weeks[60] + pd.Timedelta(days=3), weeks[60] + pd.Timedelta(days=6)])
    before, after = ac.cot_signal(idx, ["SPY"], series)["SPY"]
    assert before != after  # 공개 당일에는 아직 직전 보고


def test_lake_dir_follows_data_override(monkeypatch, tmp_path):
    assert data_lake.lake_dir() == common.ROOT / "market_data" / "lake"
    monkeypatch.setattr(common, "DATA", tmp_path)
    assert data_lake.lake_dir() == tmp_path / "lake"


def test_netting_uses_filled_trades_not_aim_steps():
    p = _panel()
    rets = p["close"].pct_change(fill_method=None)
    orth = ac.orthogonalize(ac.raw_signals(p))
    covs, r = ac.covariances(rets), rets.to_numpy()
    k, years = len(orth), (len(r) - ac.WARMUP - 2) / 252
    sims = [ac.simulate(ac.aim_weights(df, covs), r, ac.HARSH_ONE_WAY_BPS) for df in orth.values()]
    assert len(sims) == k
    book = sum(s["nav"] for s in sims)
    fills = sum((s["turnover"] * s["nav"] / book)[ac.WARMUP + 2:].sum() for s in sims)
    assert ac.netting_report(orth, covs, r)["siloed_turnover_per_year"] == pytest.approx(fills / years)


def test_netting_weights_sleeves_by_drifted_capital(monkeypatch):
    n = ac.WARMUP + 2 + 252  # 평가 구간 1년
    trades = np.zeros((n, 1))
    trades[-1] = 0.1
    sims = iter([{"trades": trades, "nav": np.full(n, 3.0)}, {"trades": -trades, "nav": np.full(n, 1.0)}])
    monkeypatch.setattr(ac, "simulate", lambda *a, **kw: next(sims))
    monkeypatch.setattr(ac, "aim_weights", lambda *a: None)
    rep = ac.netting_report({"a": None, "b": None}, [], np.zeros((n, 1)))
    assert rep["siloed_turnover_per_year"] == pytest.approx(0.1)
    assert rep["netted_turnover_per_year"] == pytest.approx(0.05)  # 0.75*0.1 - 0.25*0.1 (균등 자본이면 0)
