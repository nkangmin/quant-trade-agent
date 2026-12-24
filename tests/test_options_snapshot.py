import gzip
import json
from datetime import datetime, timezone

import pytest

import options_snapshot as os_

NOW = datetime(2026, 12, 24, 15, 0, tzinfo=timezone.utc)
ROW = {"expiry": "2027-01-15", "kind": "call", "strike": 500, "bid": 1.5, "ask": float("nan"),
       "volume": 10, "open_interest": 3, "iv": 0.2}


def read(p):
    return json.loads(gzip.decompress(p.read_bytes()))


def test_writes_snapshot_and_never_overwrites(tmp_path):
    p = os_.snapshot("spy", lambda s: [ROW], tmp_path, NOW)
    d = read(p)
    assert p.parent == tmp_path / "SPY" / "2026-12-24"
    assert d["symbol"] == "SPY" and d["rows"][0]["ask"] is None and d["rows"][0]["last"] is None
    before = p.read_bytes()
    with pytest.raises(FileExistsError):
        os_.snapshot("SPY", lambda s: [ROW | {"bid": 9}], tmp_path, NOW)
    assert p.read_bytes() == before
    os_.snapshot("SPY", lambda s: [ROW], tmp_path, NOW.replace(minute=1))
    assert len(list(tmp_path.rglob("*.json.gz"))) == 2


@pytest.mark.parametrize("symbol,rows", [
    ("SPY", []), ("SPY", [ROW | {"kind": "x"}]), ("SPY", [ROW | {"strike": float("nan")}]),
    ("../x", [ROW]), ("", [ROW]),
])
def test_bad_input_writes_nothing(tmp_path, symbol, rows):
    with pytest.raises(ValueError):
        os_.snapshot(symbol, lambda s: rows, tmp_path, NOW)
    assert not list(tmp_path.rglob("*.gz"))


def test_default_fetcher_maps_yfinance_columns_offline(monkeypatch):
    import sys
    import types

    import pandas as pd

    frame = pd.DataFrame([{"strike": 1.0, "lastPrice": 2.0, "openInterest": 3, "impliedVolatility": 0.4}])
    chain = types.SimpleNamespace(calls=frame, puts=frame)
    fake = types.SimpleNamespace(Ticker=lambda s: types.SimpleNamespace(
        options=("2027-01-15",), option_chain=lambda e: chain))
    monkeypatch.setitem(sys.modules, "yfinance", fake)
    rows = os_.yfinance_fetcher("SPY")
    assert [r["kind"] for r in rows] == ["call", "put"]
    assert rows[0]["last"] == 2.0 and rows[0]["open_interest"] == 3 and rows[0]["iv"] == 0.4


def test_cli_continues_after_failure(monkeypatch):
    seen = []
    monkeypatch.setattr(os_, "snapshot", lambda s, f: (_ for _ in ()).throw(OSError()) if s == "A" else seen.append(s))
    assert os_.main(["A", "B"], fetcher=lambda s: []) == 1
    assert seen == ["B"]
