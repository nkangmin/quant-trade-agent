import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import common  # noqa: E402
import replay  # noqa: E402
import trade_journal as tj  # noqa: E402

CUT = replay.parse_cutoff("2026-11-25 23:31")


def test_cutoff_never_includes_later_bars_or_items():
    t = CUT.timestamp()
    rows = [[t - 120, 1, 1, 1, 1, 1], [t - 60, 2, 2, 2, 2, 1], [t - 59, 3, 3, 3, 3, 1], [t, 4, 4, 4, 4, 1]]
    assert [r[4] for r in replay.bars_before(rows, t)] == [1, 2]
    items = [{"ts": t}, {"ts": t + 1}, {"ts": 0}, {"ts": t - 48 * 3600}]
    assert replay.items_before(items, t) == [{"ts": t}]


def test_execute_fills_at_cutoff_price_with_sim_time(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(replay, "DATA", tmp_path)
    monkeypatch.setattr(replay, "FLAG", tmp_path / "flag.json")
    monkeypatch.setattr(replay.common, "load_env", lambda: None)
    monkeypatch.setenv("PAPER_TRADING", "True")
    meta = {"regime": "SIDEWAYS", "prices": {"SGOV": 100.0}, "earnings": {}}
    monkeypatch.setattr(replay.risk_calculator, "load_market_meta", lambda: meta)
    (tmp_path / "flag.json").write_text(json.dumps({"ts": CUT.timestamp(), "ny_day": "2026-11-25", "cutoff_kst": "2026-11-25 23:31"}))
    monkeypatch.setattr(replay, "SIM", tmp_path / "sim.json")
    common.save_state(common.default_state(1000), replay.SIM)
    order = {"ticker": "SGOV", "side": "BUY", "qty": 1, "limit_price": 50.0, "stop_loss": 99.0, "target": 102.0}
    (tmp_path / "proposal.json").write_text(json.dumps({"orders": [order]}))
    out = replay.execute()
    assert out["executed"], out["verdict"]
    assert out["results"][0]["avg_price"] == 100.0                    # 제안가 50 이 아니라 컷오프 가격
    row = tj.load("2026-11-25")[0]
    assert row["time_kst"] == "2026-11-25 23:31:01" and row["time_ny"] == "2026-11-25 09:31:01" and row["book"] == "모의(재현)"


def test_play_applies_stop_target_and_fees(tmp_path, monkeypatch):
    import fees
    monkeypatch.setattr(fees, "rates", lambda: dict(fees.DEFAULTS))
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(replay, "DATA", tmp_path)
    monkeypatch.setattr(replay, "FLAG", tmp_path / "flag.json")
    monkeypatch.setattr(replay, "SIM", tmp_path / "sim.json")
    monkeypatch.setenv("PAPER_TRADING", "True")
    (tmp_path / "flag.json").write_text(json.dumps({"ts": CUT.timestamp(), "ny_day": "2026-11-25"}))
    state = common.default_state(1000)
    for sym, stop, target in (("AAA", 95, 120), ("BBB", 90, 105), ("CCC", 50, 200)):
        replay.execute_order.paper_fill(state, {"ticker": sym, "side": "BUY", "qty": 1, "limit_price": 100, "stop_loss": stop, "target": target})
    assert state["cash_usd"] < 700                                    # 매수 수수료가 빠진다
    common.save_state(state, replay.SIM)
    t = CUT.timestamp()
    bars = {"AAA": [[t, 100, 101, 94, 96, 1]], "BBB": [[t, 108, 109, 107, 108, 1]], "CCC": [[t, 100, 111, 99, 110, 1]]}
    out = replay.play(seconds=1, sleep=lambda s: None, bars=bars)
    why = {e["symbol"]: e for e in out["events"]}
    assert why["AAA"]["why"] == "손절" and why["AAA"]["pnl"] < -5
    assert why["BBB"]["why"] == "목표 도달" and why["BBB"]["price"] > 107          # 갭 상승이면 시가 부근
    assert why["CCC"]["why"] == "장 마감 청산" and 9 < why["CCC"]["pnl"] < 10
    final = common.load_state(replay.SIM)
    assert not final["positions"] and round(final["cash_usd"], 2) == out["final_equity"]
    assert all(r["fee"] > 0 for r in tj.load("2026-11-25"))
