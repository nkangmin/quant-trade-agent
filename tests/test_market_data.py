import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import learn  # noqa: E402
import market_data as md  # noqa: E402

LIST = ("Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares\n"
        "AAPL|Apple Inc.|Q|N|N|100|N|N\nQQQ|Invesco QQQ|G|N|N|100|Y|N\nZTEST|Test|Q|Y|N|100|N|N\nBAD/X|Bad|Q|N|N|100|N|N\n"
        "File Creation Time: 1127202618:00|||||||\n")


def frame(n=30, seed=1, drift=0.0):
    r = np.random.default_rng(seed)
    c = 50 * np.exp(np.cumsum(r.normal(drift, 0.02, n)))
    return pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": r.integers(5e5, 9e5, n)},
                        index=pd.bdate_range("2019-01-02", periods=n))


def test_symbol_list_and_resumable_storage(tmp_path):
    assert [x["symbol"] for x in md.parse_symbols(LIST)] == ["AAPL", "QQQ"]
    calls = []

    def batch(symbols, interval, period):
        calls.append(list(symbols))
        return {"AAPL": frame()}
    out = md.collect(["AAPL", "CON"], tmp_path, "1d", "10y", "%Y-%m-%d", batch=batch, sleep=lambda s: None, say=lambda *_: None)
    assert out["saved"] == 1 and out["failed"] == ["CON"] and md.symbols_on_disk(tmp_path) == ["AAPL"]
    first = md.path_for("AAPL", tmp_path).read_bytes()
    md.write("AAPL", frame(), tmp_path)
    assert md.path_for("AAPL", tmp_path).read_bytes() == first                    # 같은 자료는 같은 파일
    assert len(md.read("AAPL", tmp_path)) == 30
    md.collect(["AAPL"], tmp_path, "1d", "10y", "%Y-%m-%d", batch=batch, sleep=lambda s: None, say=lambda *_: None)
    assert len(calls) == 1                                                        # 받은 종목은 다시 받지 않는다


def test_features_do_not_use_the_future():
    d = frame(600).rename(columns=str.lower)
    full, cut = learn.symbol_panel(d), learn.symbol_panel(d.iloc[:450])
    a, b = full[learn.FEATURES].iloc[:450], cut[learn.FEATURES]
    assert np.allclose(a.fillna(0), b.fillna(0))
    assert np.isnan(cut["forward"].iloc[-1])


def test_learning_finds_a_planted_signal_and_rejects_noise():
    r = np.random.default_rng(0)
    dates = pd.bdate_range("2017-01-02", "2025-12-31")[::5]
    rows = []
    for d in dates:
        x = r.normal(size=(150, len(learn.FEATURES)))
        noise = r.normal(0, 0.03, 150)
        for i in range(150):
            rows.append({"date": d, "symbol": f"S{i}", **dict(zip(learn.FEATURES, x[i])), "forward": noise[i], "signal": 0.02 * x[i, 0] + noise[i]})
    panel = pd.DataFrame(rows)
    assert not learn.walk_forward(panel.drop(columns="signal"))["passed"]
    planted = learn.walk_forward(panel.assign(forward=panel["signal"]).drop(columns="signal"))
    assert planted["passed"] and planted["weights"]["momentum_12_1"] > 0.1
