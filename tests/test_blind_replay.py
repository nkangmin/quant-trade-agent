import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import blind_replay as br  # noqa: E402

DAY = "2026-11-27"


def market(seed, future_shift=0.0):
    r = np.random.default_rng(seed)
    frames = []
    for d in pd.bdate_range("2026-11-02", "2026-11-27"):
        idx = pd.date_range(f"{d.date()} 09:30", periods=42, freq="5min", tz="America/New_York")
        c = 100 + np.cumsum(r.normal(0.05, 0.2, 42))
        if str(d.date()) == DAY:
            c[20:] += future_shift                          # 11:10 이후만 바꾼다
        frames.append(pd.DataFrame({"open": c - 0.05, "high": c + 0.2, "low": c - 0.2, "close": c, "volume": r.integers(100, 300, 42)}, index=idx))
    di = pd.bdate_range("2025-10-01", "2026-11-27")
    dc = np.linspace(80, 100, len(di))
    daily = pd.DataFrame({"open": dc, "high": dc + 1, "low": dc - 1, "close": dc, "volume": 1}, index=di)
    return pd.concat(frames), daily


def build(shift=0.0):
    intra, daily = {}, {}
    for k, s in enumerate(("AAA", "BBB", "QQQ")):
        intra[s], daily[s] = market(k, shift)
    return intra, daily


def test_decisions_before_a_moment_do_not_depend_on_the_future():
    seen = []

    def agent(role, task, payload):
        seen.append(payload)
        return {"symbol": "AAA", "action": "BUY" if "지금 살지" in task else "HOLD"}
    a = br.run_day(DAY, *build(0.0), agent=agent)
    first = list(seen)
    seen.clear()
    b = br.run_day(DAY, *build(30.0), agent=agent)          # 11:10 이후의 미래만 다른 시장
    early = lambda log: [x for x in log if x[:5] < "11:10"]   # noqa: E731
    assert early(a["log"]) == early(b["log"]) and a["candidates"] == b["candidates"]
    for p, q in zip(first, seen):
        if "bars" in p and p["bars"][-1][:5] < "11:05":
            assert p == q
    assert all(DAY not in str(p) for p in first)             # 날짜도 알려주지 않는다


def test_order_size_respects_loss_limit_and_early_close():
    p = br.plan_order(100.0, 90.0)
    assert p["stop"] == 95.0 and p["qty"] * (100 - p["stop"]) <= 5.0 + 1e-9 and p["qty"] * 100 <= 150.0
    assert br.close_hhmm("2026-11-27") == ("12:00", "12:50") and br.close_hhmm("2026-11-30") == ("15:00", "15:50")


def test_practice_mode_always_buys_and_sells_and_random_day_skips_seen_days():
    wait = lambda role, task, payload: {"symbol": "AAA", "action": "WAIT"}    # noqa: E731
    r = br.run_day(DAY.replace("27", "20"), *build(), agent=wait, practice=True)
    assert r["traded"] and r["forced"] and r["buy_ts"] < r["sell_ts"] and any("연습 규칙" in x for x in r["log"])
    assert not br.run_day(DAY.replace("27", "20"), *build(), agent=wait)["traded"]
    days = [str(d.date()) for d in pd.bdate_range("2026-09-01", "2026-11-27")]
    assert br.random_day(days, pick=lambda ok: ok[-1]) < "2026-11-25" and br.random_day(days, pick=lambda ok: ok[0]) >= days[15]


def test_publish_writes_replay_view_without_touching_real_files(tmp_path, monkeypatch):
    import common
    import log_step
    import replay
    intra, daily = build()
    day = DAY.replace("27", "20")
    wait = lambda role, task, payload: {"symbol": "AAA", "action": "HOLD"}    # noqa: E731
    r = br.run_day(day, intra, daily, agent=wait, practice=True)
    r["log"].append("12:05 [21 감시] HOLD · 유지")
    monkeypatch.setattr(br, "DATA", tmp_path)
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(replay, "DATA", tmp_path)
    monkeypatch.setattr(replay, "FLAG", tmp_path / "replay_active.json")
    monkeypatch.setattr(replay, "SIM", tmp_path / "sim_state.json")
    monkeypatch.setattr(replay, "archive_live", lambda dest: None)
    for name in ("CHAT", "STAGE", "DEBATE"):
        monkeypatch.setattr(log_step, name, tmp_path / f"{name}.json")
    br.publish(r, intra, daily)
    import json
    chat = json.loads((tmp_path / "CHAT.json").read_text())
    assert any("감시" in c["text"] for c in chat)
    sides = [x["side"] for x in json.loads((tmp_path / "executions.json").read_text())["results"]]
    assert sides == ["BUY", "SELL"] and (tmp_path / "toss" / "AAA.json").exists()


def test_live_screen_reveals_one_bar_at_a_time(tmp_path, monkeypatch):
    import json

    import common
    import log_step
    import replay
    intra, daily = build()
    day = DAY.replace("27", "20")
    monkeypatch.setattr(br, "DATA", tmp_path)
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(replay, "DATA", tmp_path)
    monkeypatch.setattr(replay, "FLAG", tmp_path / "replay_active.json")
    monkeypatch.setattr(replay, "SIM", tmp_path / "sim_state.json")
    monkeypatch.setattr(replay, "archive_live", lambda dest: None)
    for name in ("CHAT", "STAGE", "DEBATE"):
        monkeypatch.setattr(log_step, name, tmp_path / f"{name}.json")
    seen, screen = [], br.Screen(day, daily)

    def watch(sym, bars, log, pos):
        screen.watch(sym, bars, log, pos)
        seen.append(len(json.loads((tmp_path / "toss" / f"{sym}.json").read_text())["m1"]))
    wait = lambda role, task, payload: {"symbol": "AAA", "action": "HOLD"}    # noqa: E731
    r = br.run_day(day, intra, daily, agent=wait, practice=True, watch=watch)
    screen.finish(r, intra)
    assert seen[:4] == [1, 2, 3, 4]                       # 화면에도 지금까지의 봉만 있다
    import dashboard
    monkeypatch.setattr(dashboard, "DATA", tmp_path)
    assert dashboard.build_status()["replay_symbol"] == "AAA"
    sides = [x["side"] for x in json.loads((tmp_path / "executions.json").read_text())["results"]]
    assert sides == ["BUY", "SELL"]


def test_work_status_shows_on_site(tmp_path, monkeypatch):
    import dashboard
    import worklog
    monkeypatch.setattr(worklog, "path", lambda: tmp_path / "work_log.json")
    monkeypatch.setattr(dashboard, "DATA", tmp_path)
    worklog.add("수정 중")
    ok = type("R", (), {"returncode": 0, "stdout": "211 passed in 1s"})()
    assert worklog.run_tests(runner=lambda *a, **k: ok) == 0
    rows = dashboard.build_snapshot()["work"]
    assert [x["status"] for x in rows] == ["run", "run", "done"] and "211 passed" in rows[-1]["text"]
