import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import session  # noqa: E402


class Blocked:
    def get_prices(self, symbols):
        raise RuntimeError("[HTTP 403] 접근 거부")


def test_paper_stops_keep_working_when_toss_is_blocked(monkeypatch):
    monkeypatch.setenv("PAPER_TRADING", "True")
    told, calls = [], []
    monkeypatch.setattr(session, "notify", told.append)
    session.write(active=True, mode="beast", price_fallback=False)

    def backup(symbols):
        calls.append(list(symbols))
        return {s: 90.0 for s in symbols}
    assert session.fetch_prices(["A", "B"], Blocked(), backup, now=1000) == {"A": 90.0, "B": 90.0}
    assert session.fetch_prices(["A", "B"], Blocked(), backup, now=1005) == {"A": 90.0, "B": 90.0}
    assert len(calls) == 1 and len(told) == 1 and "야후" in told[0]             # 20초 안에는 다시 묻지 않고, 알림은 한 번
    pos = {"mode": "beast", "avg_price": 100, "stop_loss": 95, "target": 110}
    from datetime import date
    assert session.exit_reason(pos, 90.0, 100.0, 200, date(2026, 11, 30)) == "손절"
    assert session.fetch_prices(["A"], Blocked(), lambda s: {}, now=2000) == {}   # 오래된 값은 쓰지 않는다


def test_live_trading_never_uses_the_backup_prices(monkeypatch):
    monkeypatch.setenv("PAPER_TRADING", "False")
    assert session.fetch_prices(["A"], Blocked(), lambda s: {"A": 1.0}) == {}


def test_working_toss_prices_are_preferred(monkeypatch):
    monkeypatch.setenv("PAPER_TRADING", "True")
    ok = type("T", (), {"get_prices": lambda self, s: {"A": "101"}})()
    assert session.fetch_prices(["A"], ok, lambda s: {"A": 1.0}) == {"A": 101.0}
    tick = lambda s: type("X", (), {"fast_info": {"last_price": 12.5}})()      # noqa: E731
    assert session.yahoo_prices(["Z"], tick) == {"Z": 12.5}
