import os, sys; sys.path.insert(0, "scripts")
import dashboard as d
import run_state as rs

def test_cycle_follows_run_state_not_date(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "DATA", tmp_path)
    p = tmp_path / "run_state.json"
    rs.start("replay", "beast", "AMZN", ["11", "19"], market_time="2099-01-02 뉴욕 09:34", path=p, pid=os.getpid())
    rs.agent("11", "RUNNING", p)
    c = d.build_chat({}, {})[1]
    assert c["running"] and c["next_agent"] == "11" and c["run"]["active"] == ["11"]
    rs.finish("completed", p)
    c = d.build_chat({}, {})[1]
    assert not c["running"] and c["next_agent"] is None and c["complete"]

def test_dead_run_is_stale_not_running(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "DATA", tmp_path)
    p = tmp_path / "run_state.json"
    rs.start("replay", "beast", "AMZN", ["11"], path=p, pid=2**22 + 999)
    rs.agent("11", "RUNNING", p)
    c = d.build_chat({}, {})[1]
    assert not c["running"] and c["run"]["status"] == "stale" and c["run"]["agents"][0]["state"] == "UNKNOWN"
