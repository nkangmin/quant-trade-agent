import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import market_feed as mf  # noqa: E402
from test_ta_engine import make  # noqa: E402


def fake_dl(symbols, interval, period):
    return {s: mf.ta_engine.clean(make(300 if interval == "1d" else 120, seed=hash(s) % 50)) for s in symbols if s != "BAD"}


def test_candles_and_analysis(tmp_path):
    cd, td = tmp_path / "c", tmp_path / "t"
    ok = mf.refresh_candles(["QQQ", "AAA", "BAD"], dl=fake_dl, chart_dir=cd)
    assert ok == {"QQQ": True, "AAA": True, "BAD": False}
    j = mf.load_json(cd / "AAA.json", None)
    assert len(j["daily"][0]) == 6 and len(j["m5"]) == 120
    rep = tmp_path / "r.md"
    text = mf.run_analysis(["QQQ", "AAA", "BAD"], "scalp", chart_dir=cd, ta_dir=td, report=rep, with_edge=False)
    assert rep.read_text(encoding="utf-8") == text and (td / "AAA.json").exists() and not (td / "BAD.json").exists()


def test_orderbook_normalize_and_failure(tmp_path):
    raw = {"asks": [{"price": "101.2", "volume": "5"}, {"price": "101.1", "volume": "3"}, {"price": "x"}],
           "bids": [{"price": "100.9", "volume": "4"}, {"price": "101.0", "volume": "9"}], "timestamp": "t"}
    b = mf.normalize_book(raw, "AAA")
    assert b["asks"][0]["price"] == 101.1 and b["bids"][0]["price"] == 101.0 and b["spread"] == 0.1

    class C:
        def request(self, m, p, params=None):
            if params["symbol"] == "BAD":
                raise RuntimeError("boom")
            return raw
    r = mf.refresh_orderbook(C(), ["AAA", "BAD"], book_dir=tmp_path)
    assert r["AAA"] == "ok" and r["BAD"].startswith("fail") and (tmp_path / "AAA.json").exists()
