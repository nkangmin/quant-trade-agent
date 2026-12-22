import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import log_step  # noqa: E402
import screener  # noqa: E402
import wait_for_trigger as w  # noqa: E402
from test_ta_engine import make  # noqa: E402


def test_wait_codes():
    t = [0.0]
    clock = lambda: t[0]
    sleep = lambda s: t.__setitem__(0, t[0] + s)
    assert w.wait(lambda: True, 10, sleep=sleep, clock=clock, abort=lambda: None)[0] == 0
    assert w.wait(lambda: False, 20, poll=5, sleep=sleep, clock=clock, abort=lambda: None)[0] == 10
    assert w.wait(lambda: False, 20, sleep=sleep, clock=clock, abort=lambda: "stop")[0] == 20
    assert w.should_abort({"emergency_halt": True}) and not w.should_abort({"emergency_halt": False}) or w.STOP_FLAG.exists()


def test_log_step(tmp_path):
    p = tmp_path / "c.json"
    for i in range(450):
        log_step.say("5", "x" * 600, path=p)
    rows = log_step._load(p)
    assert len(rows) == log_step.KEEP and len(rows[0]["text"]) == log_step.MAXLEN and rows[0]["agent"] == "05"
    for bad in (("21", "trade"), ("05", "x")):
        try:
            log_step.say(bad[0], "hi", ch=bad[1], path=p)
            assert False
        except ValueError:
            pass


def test_screener_ranks_and_saves(tmp_path):
    def dl(syms):
        out = {}
        for i, s in enumerate(syms):
            d = make(120, vol=0.03 if i % 2 else 0.008, seed=i)
            d["Volume"] = d["Volume"] * 50
            out[s] = d
        return out
    rec = screener.build(dl, with_earnings=False, path=tmp_path / "u.json")
    assert (tmp_path / "u.json").exists()
    for m, v in rec["symbols"].items():
        assert len(v) <= screener.TOP_N[m]
    assert not set(rec["symbols"]["scalp"]) & screener.modes.LEVERAGED


def test_step_and_newcycle(tmp_path):
    p = tmp_path / "d.json"
    p.write_text('{"dev_mode": {"date": "x"}}')
    log_step.new_cycle("YFINANCE", p)
    log_step.record_step("5", {"agent": "05", "top_picks": ["A"]}, p)
    d = __import__("json").loads(p.read_text())
    assert d["dev_mode"] == {"date": "x"} and d["trade_mode"]["steps"]["05"]["top_picks"] == ["A"] and d["trade_mode"]["data_source"] == "YFINANCE"
    for bad in (("99", {}), ("05", [1]), ("05", {"x": "y" * 7000})):
        try:
            log_step.record_step(bad[0], bad[1], p)
            assert False
        except ValueError:
            pass


def test_positions_review_flags():
    import positions_review as pr
    from datetime import date
    st = {"positions": {
        "AAA": {"qty": 2, "avg_price": 100, "stop_loss": 95, "target": 110, "mode": "beast", "opened": "2026-11-20"},
        "BBB": {"qty": 1, "avg_price": 50, "stop_loss": None},
        "SGOV": {"qty": 5, "avg_price": 100}}, "last_prices": {}}
    lines = pr.review(st, {"AAA": 111, "BBB": 50}, today=date(2026, 11, 26))
    assert len(lines) == 2 and "목표 도달" in lines[0] and "6일째" in lines[0] and "초과" not in lines[0] and "손절가 없음" in lines[1]


def test_dashboard_no_login_needs_loopback_host():
    import dashboard

    class H(dashboard.Handler):
        def __init__(self, host):
            self.headers = {"Host": host} if host else {}
            self.server = type("S", (), {"auth_required": False, "sessions": type("X", (), {"get": lambda s, t: None})()})()

    assert H("127.0.0.1:8501")._user() == "dev"
    assert H("evil.example.com")._user() is None and H(None)._user() is None
