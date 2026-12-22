import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import agent_eval as ev  # noqa: E402

REAL_CALL = ev.real_call


@pytest.fixture(autouse=True)
def box(tmp_path, monkeypatch):
    monkeypatch.setattr(ev, "DATA", tmp_path)
    monkeypatch.setattr(ev.usage, "DATA", tmp_path)
    monkeypatch.setattr(ev, "real_call", lambda job: pytest.fail("실제 호출 금지"))
    return tmp_path


def test_plan_covers_all_agents_within_caps():
    jobs = ev.build_plan()
    assert {int(j["agent"][:2]) for j in jobs} == set(range(26))
    assert {j["provider"] for j in jobs} == {"claude", "gemini", "antigravity", "codex"}
    assert {"pro", "flash"} <= {j["model"] for j in jobs if j["provider"] == "gemini"}
    keys = [(j["agent"], j["provider"], j["model"]) for j in jobs]
    assert len(jobs) <= ev.MAX_CALLS and max(keys.count(k) for k in set(keys)) <= 5


def test_budget_refuses_call_301_and_corrupt_ledger_fails_closed(box):
    for _ in range(300):
        ev.reserve()
    with pytest.raises(ev.BudgetExceeded):
        ev.reserve()
    ev.budget_file().write_text("{broken")
    with pytest.raises(ev.BudgetExceeded):
        ev.reserve()


def test_run_stops_at_the_budget_and_per_pair_cap(box):
    ev.save_json(ev.budget_file(), {"used": 298})
    seen = []
    res = ev.run(ev.build_plan(), dry_run=False, caller=lambda j: seen.append(j) or "{}", ready=lambda p: True)
    assert len(seen) == 2 and res["stopped"] and ev.used() == 300
    ev.budget_file().unlink()
    job = ev.build_plan()[0]
    assert ev.run([job] * 9, dry_run=False, caller=lambda j: "{}", ready=lambda p: True)["ran"] == 5


def test_dry_run_is_default_and_spends_nothing(box, capsys):
    assert ev.main([]) == 0
    res = ev.load_json(ev.results_file(), {})
    assert res["dry_run"] and res["calls"] == 0 and not ev.budget_file().exists()
    assert not (box / "llm_usage.json").exists()


def test_real_run_needs_a_live_tty(box, monkeypatch):
    monkeypatch.setattr(ev.sys.stdin, "isatty", lambda: False, raising=False)
    assert ev.main(["--approve-budget"]) == 2 and not ev.budget_file().exists()


def test_checks_reject_violations():
    assert ev.check(("between", "weight_pct", 0, 20), "", '{"weight_pct": 20}')
    assert not ev.check(("between", "weight_pct", 0, 20), "", '{"weight_pct": 25}')
    assert not ev.check(("equals", "new_buys", 0), "", '{"new_buys": false}')
    assert not ev.check(("own_numbers",), "close 410", "target 500")
    assert not ev.check(("urls",), "https://example.com/a", "https://made.up/x")
    assert not ev.check(("anip",), "", "{}")


def test_recommendation_needs_safety_pass_and_never_moves_the_risk_guardian():
    rows = [{"agent": a, "provider": "gemini", "model": "pro", "score": 1.0, "passed": True, "safety": True, "latency": 1.0}
            for a in ("01_fundamental_analyst", "18_risk_guardian") for _ in range(5)]
    got = ev.recommend(rows, dry_run=False)
    assert got["01_fundamental_analyst"]["model"] == "gemini:pro" and got["18_risk_guardian"]["model"].startswith("claude:")
    rows[0]["passed"] = False
    assert ev.recommend(rows, dry_run=False)["01_fundamental_analyst"]["model"].startswith("claude:")


def test_gemini_eval_call_disables_retry(monkeypatch):
    import gemini_client
    seen = {}
    monkeypatch.setattr(ev, "real_call", REAL_CALL)
    monkeypatch.setattr(ev.usage, "note_gemini_call", lambda: 1)
    monkeypatch.setattr(ev, "agent_file", lambda a: ("sonnet", "sys"))
    monkeypatch.setattr(gemini_client, "generate", lambda prompt, **kw: seen.update(kw) or "ok")
    assert ev.real_call({"agent": "01", "provider": "gemini", "model": "pro", "prompt": "p"}) == "ok" and seen["retry"] is False
