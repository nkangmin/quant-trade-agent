import os, sys; sys.path.insert(0, "scripts")
import run_state as rs

def test_lifecycle_and_single_running(tmp_path):
    p = tmp_path / "rs.json"
    s = rs.start("replay", "beast", "AMZN", ["01", "02", "19"], path=p)
    assert s["agents"]["01"]["state"] == "QUEUED"
    rs.agent("01", "RUNNING", p); rs.agent("02", "RUNNING", p)
    v = rs.view(p)
    assert v["active"] == ["02"] and v["agents"]["01"]["state"] == "COMPLETED" and v["alive"]
    rs.finish("completed", p)
    v = rs.view(p)
    assert v["status"] == "completed" and v["active"] == [] and not v["alive"]

def test_dead_pid_or_old_update_is_stale(tmp_path):
    p = tmp_path / "rs.json"
    rs.start("replay", "beast", "AMZN", ["01"], path=p, pid=2**22 + 12345)
    rs.agent("01", "RUNNING", p)
    v = rs.view(p)
    assert v["status"] == "stale" and v["active"] == [] and v["agents"]["01"]["state"] == "UNKNOWN"
    rs.start("replay", "beast", "AMZN", ["01"], path=p, pid=os.getpid())
    assert rs.view(p, now=rs.load(p)["updated"] + 1000)["status"] == "stale"
    assert rs.view(p)["status"] == "running"

def test_replay_date_independent_of_today(tmp_path):
    p = tmp_path / "rs.json"
    rs.start("replay", "beast", "AMZN", ["01"], market_time="2026-12-11 09:34 ET", path=p)
    assert rs.view(p)["alive"]
