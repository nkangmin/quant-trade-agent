import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import ta_engine as ta  # noqa: E402


def make(n=400, drift=0.0008, vol=0.012, seed=1):
    r = np.random.default_rng(seed)
    ret = r.normal(drift, vol, n)
    c = 100 * np.cumprod(1 + ret)
    o = np.r_[c[0], c[:-1]] * (1 + r.normal(0, 0.002, n))
    h = np.maximum(o, c) * (1 + np.abs(r.normal(0, 0.006, n)))
    l = np.minimum(o, c) * (1 - np.abs(r.normal(0, 0.006, n)))
    v = r.integers(1_000_000, 3_000_000, n).astype(float)
    return pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c, "Volume": v},
                        index=pd.bdate_range("2025-01-01", periods=n))


def test_rsi_bounds_and_trend():
    d = ta.clean(make())
    r = ta.rsi(d["close"]).dropna()
    assert ((r >= 0) & (r <= 100)).all()
    assert ta.rsi(pd.Series(np.arange(1, 60, dtype=float))).iloc[-1] == 100


def test_clean_rejects_missing_columns():
    try:
        ta.clean(pd.DataFrame({"close": [1, 2]}))
        assert False
    except ValueError:
        pass


def test_analyze_shape_and_short_data():
    a = ta.analyze(make(), mode="long", symbol="AAA")
    assert a["symbol"] == "AAA" and -100 <= a["score"] <= 100
    assert a["trend"]["stage"] in ta.STAGE_KO
    for s in a["setups"]:
        assert s["stop"] < s["entry"] < s["target"] and s["rr"] > 0
    assert "error" in ta.analyze(make(30))


def test_no_lookahead_signals():
    d = ta.clean(make(300))
    full = ta.signals(ta.features(d))
    cut = ta.signals(ta.features(d.iloc[:250]))
    for k in full:
        a = full[k]["sig"].iloc[:250].to_numpy()
        b = cut[k]["sig"].to_numpy()
        assert (a == b).all(), k


def test_simulate_stop_first_and_stats():
    d = ta.clean(make(300))
    idx = d.index
    sg = pd.DataFrame({"sig": False, "stop": d["close"] * 0.97, "target": d["close"] * 1.06}, index=idx)
    sg.iloc[100, 0] = True
    assert ta.simulate(d, sg, 5)["n"] == 1
    assert ta._edge_stats([])["verdict"] == "UNPROVEN"
    assert ta._edge_stats([1.0] * 5)["verdict"] == "UNPROVEN"
    assert ta._edge_stats([1.0, -0.5] * 10)["verdict"] == "VERIFIED"
    assert ta._edge_stats([0.1, -1.0] * 10)["verdict"] == "WEAK"


def test_candle_hammer_and_report_limit():
    d = ta.clean(make(120))
    a = [ta.analyze(make(300, seed=s), mode="scalp", symbol=f"S{s}") for s in range(12)]
    rep = ta.render_report(a, "scalp", max_chars=800)
    assert len(rep) <= 800 and rep.startswith("[차트분석")
