import sys; sys.path.insert(0, "scripts")
from datetime import date
import common, futures_book as b, futures_report as r

def _st():
    st = common.default_state(100000.0)
    b.open_position(st, {"symbol": "MNQ", "side": "BUY", "qty": 2, "limit_price": 26400.0, "stop_loss": 26300.0,
                         "target": 26600.0, "expiry": "2027-03-19"}, date(2026, 12, 15))
    st["futures_prices"]["MNQ"] = 26450.0
    return st

def test_sheet_and_message_with_position():
    st = _st()
    sh = r.sheet(st)
    assert sh["name"] == "선물" and sh["rows"][1][0] == "MNQ" and sh["rows"][1][8] == 200.0
    m = r.message(st)
    assert "MNQ 매수 2계약" in m and "$200.00" in m and "모의 전용" in m

def test_empty_book_and_xlsx_builds():
    st = common.default_state(100000.0)
    sh = r.sheet(st)
    assert sh["rows"][1][0] == "보유 없음"
    import xlsx_writer
    assert xlsx_writer.build([sh])[:2] == b"PK"

def test_dashboard_futures_api_shape(monkeypatch):
    import dashboard
    st = _st()
    monkeypatch.setattr(dashboard, "active_state", lambda view: st)
    d = dashboard.build_futures("paper")
    assert d["paper_only"] and d["rows"][0]["pnl"] == 200.0 and d["positions"] == 1


def test_open5_report_adds_futures_sheet_only_when_held(monkeypatch):
    import open5_report, common, futures_report
    monkeypatch.setattr(common, "load_state", lambda *a, **k: {})
    assert open5_report._futures_parts() == (None, "")
    st = _st()
    monkeypatch.setattr(common, "load_state", lambda *a, **k: st)
    sh, txt = open5_report._futures_parts()
    assert sh["name"] and "선물" in txt
