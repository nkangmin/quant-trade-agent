import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import execute_order  # noqa: E402
import insights  # noqa: E402
import loss_guard  # noqa: E402
import telegram_bot_listener as tbl  # noqa: E402


def sell(t, pnl):
    return {"ticker": t, "side": "SELL", "status": "체결", "book": "모의", "realized_pnl": pnl}


def chart(folder, name, closes):
    (folder / f"{name}.json").write_text(json.dumps({"daily": [[f"2026-{i // 28 + 1:02d}-{i % 28 + 1:02d}", c, c, c, c, 1]
                                                               for i, c in enumerate(closes)]}))


def buy(t):
    return [{"ticker": t, "side": "BUY", "qty": 1, "limit_price": 10}]


def test_no_revenge_trade_and_losing_streak(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_TRADING", "True")
    rows = [sell("AAA", -3)]
    assert "다시 사지 않습니다" in loss_guard.violations(buy("AAA"), {}, "beast", rows, tmp_path)[0]
    assert loss_guard.violations(buy("BBB"), {}, "beast", rows, tmp_path) == []
    rows += [sell("CCC", -1), sell("DDD", -1)]
    assert "3번 연속" in loss_guard.violations(buy("BBB"), {}, "beast", rows, tmp_path)[0]
    assert loss_guard.violations(buy("BBB"), {}, "beast", rows + [sell("E", 2)], tmp_path) == []
    assert loss_guard.violations([{"ticker": "AAA", "side": "SELL"}], {}, "beast", rows, tmp_path) == []   # 매도는 막지 않는다


def test_weak_stocks_and_crowding_are_blocked(tmp_path):
    up = [100 * (1 + 0.004 * i + 0.01 * (i % 3)) for i in range(61)]
    chart(tmp_path, "QQQ", [100 + i * 0.1 for i in range(61)])
    chart(tmp_path, "WEAK", [100 - i * 0.1 for i in range(61)])
    for n in ("NEW", "H1", "H2"):
        chart(tmp_path, n, up)
    held = {"positions": {"H1": {}, "H2": {}}}
    assert any("약한" in v for v in loss_guard.violations(buy("WEAK"), {}, "long", [], tmp_path))
    assert any("약한" in v for v in loss_guard.violations(buy("WEAK"), {}, "beast", [], tmp_path))   # 옛 태그도 단일 규칙
    assert any("쏠림" in v for v in loss_guard.violations(buy("NEW"), held, "long", [], tmp_path))
    assert loss_guard.violations(buy("NODATA"), held, "long", [], tmp_path) == []


def test_paper_fill_follows_the_market():
    def fill(side, limit):
        return execute_order.realistic({"ticker": "X", "side": side, "limit_price": limit}, {"X": 100.0})
    assert "미체결" in fill("BUY", 90)[1] and "미체결" in fill("SELL", 110)[1]           # 유리한 가격으로 체결된 척하지 않는다
    assert fill("BUY", 105)[0]["limit_price"] <= 100.1 and fill("SELL", 95)[0]["limit_price"] >= 99.9
    assert execute_order.realistic({"ticker": "Y", "side": "BUY", "limit_price": 5}, {})[1] is None


def test_old_commands_are_not_executed_on_restart():
    old, new = 1000.0, 100000.0
    for cmd in ("/start", "/1", "/panic_sell", "/resume", "/start 2"):
        assert "실행하지 않았습니다" in tbl.stale_command({"text": cmd, "date": old}, now=new)
    for cmd in ("/pause", "/stop", "/help"):
        assert tbl.stale_command({"text": cmd, "date": old}, now=new) is None
    assert tbl.stale_command({"text": "/start", "date": new - 5}, now=new) is None


def test_performance_shows_streak_and_honest_backtest(tmp_path):
    p = tmp_path / "b.json"
    p.write_text(json.dumps({"from": "a", "to": "b", "split": "c", "stats": {"scalp|기본|앞": {"n": 3, "avg_r": -0.13}}}))
    rows = insights.backtest_summary(p)["rows"]
    assert any(r["before"] == -0.13 for r in rows) and insights.backtest_summary(tmp_path / "none.json") is None
    d = insights.performance({"cash_usd": 100, "positions": {}}, [sell("A", -1), sell("B", -1), sell("C", 4)])
    assert d["worst_streak"] == 2 and d["expectancy"] == 0.67


def test_paper_fill_never_better_than_market():
    for side, limit in (("BUY", 99.9), ("BUY", 100.0), ("SELL", 100.1), ("SELL", 100.0)):
        got = execute_order.realistic({"ticker": "X", "side": side, "limit_price": limit}, {"X": 100.0})[0]["limit_price"]
        assert got == execute_order.fees.slipped(side, 100.0)
