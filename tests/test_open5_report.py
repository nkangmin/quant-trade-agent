import io, sys, zipfile; sys.path.insert(0, "scripts")
import pandas as pd
import open5_report as r
import common

BARS = pd.DataFrame({"open": [252, 253, 253, 253, 253.2], "high": [254, 254, 253.5, 253.6, 253.4],
                     "low": [251.9, 252.5, 252.6, 252.9, 252.7], "close": [252.26, 253.46, 252.99, 253.23, 252.8],
                     "volume": [1222668, 167520, 146593, 143084, 133567]})
FILLS = [{"at": "09:31", "side": "BUY", "qty": 0.39, "px": 253.46, "stop": 251.69, "target": 256.75},
         {"at": "09:34", "side": "SELL", "qty": 0.39, "px": 252.8}]

def _order(px=253.46, stop=0.007, tgt=0.013, alloc=0.10):
    st = common.default_state(1000.0)
    return st, {"ticker": "AMZN", "side": "BUY", "qty": round(alloc * st["cash_usd"] / px, 2), "limit_price": px,
                "stop_loss": round(px * (1 - stop), 2), "target": round(px * (1 + tgt), 2)}

def test_designed_order_is_approved_and_old_one_vetoed():
    st, o = _order()
    assert r.risk_check("AMZN", o, 1000, st)["verdict"] == "APPROVED"
    st, bad = _order(stop=0.003, tgt=0.005, alloc=0.3)
    v = r.risk_check("AMZN", bad, 1000, st)
    assert v["verdict"] == "VETO" and v["violations"]

def test_message_lists_every_agent_with_status_and_reason():
    ind = r.analyze(BARS)
    ro = r.build_roster()
    m = r.build_message("2026-12-11", "AMZN", FILLS, ind, {"verdict": "APPROVED", "violations": [], "regime": "SIDEWAYS"}, ro, "x.xlsx")
    assert len(ro) == 26 and all(a["reason"] for a in ro)
    for a in ro:
        assert a["name"] in m
    assert "미호출" in m and "손익 -0.26" in m

def test_veto_message_says_no_trade_and_xlsx_is_valid():
    ind = r.analyze(BARS)
    risk = {"verdict": "VETO", "violations": ["손절폭 너무 좁음"], "regime": "BEAR_CRASH"}
    m = r.build_message("2026-12-11", "AMZN", [], ind, risk, r.build_roster(), "x.xlsx")
    assert "매수 없음" in m and "손절폭 너무 좁음" in m
    x = r.build_xlsx("2026-12-11", "AMZN", FILLS, ind, risk, r.build_roster())
    z = zipfile.ZipFile(io.BytesIO(x))
    assert z.testzip() is None and any("sheet" in n for n in z.namelist())
