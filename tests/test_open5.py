import sys; sys.path.insert(0, "scripts")
import pandas as pd
import open5_replay as o

def test_estimate_book_shape():
    b = o.estimate_book(pd.Series({"close": 250.0, "high": 250.5, "low": 249.5, "volume": 120000}))
    assert b["estimated"] and len(b["asks"]) == len(b["bids"]) == 10
    assert b["asks"][0]["price"] > b["bids"][0]["price"] and b["spread"] >= 0.01
