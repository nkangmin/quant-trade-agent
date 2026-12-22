import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import llm_router as r  # noqa: E402


def snap(used=0.0, ag=80, gem=False, codex=False):
    return {"claude": {"five_hour": used, "seven_day": 0.1}, "antigravity": {"remaining_pct": ag},
            "gemini": {"cooldown": gem}, "codex": {"daily_limit": codex}}


@pytest.mark.parametrize("used,level", [(0.69, "normal"), (0.70, "compress"), (0.85, "halt_clerical"), (0.97, "winddown")])
def test_levels(used, level):
    p = r.dynamic_routing_policy(snap(used))
    assert p["level"] == level and p["winddown"] == (used >= 0.97) and "18_risk_guardian" in p["protected"]
    assert p == r.dynamic_routing_policy(snap(used))


def test_fallback_orders():
    assert r.dynamic_routing_policy(snap(ag=4))["translate"] == ["gemini", "claude:haiku"]
    assert r.dynamic_routing_policy(snap(ag=4, gem=True))["translate"] == ["claude:haiku"]
    assert r.dynamic_routing_policy(snap(codex=True))["clerical"] == ["antigravity", "claude:24_25"]
    assert r.dynamic_routing_policy(snap(0.9))["translate"] == ["antigravity", "gemini"]


@pytest.mark.parametrize("used", [0.0, 0.7, 0.85, 0.97])
def test_policy_only_narrows_and_never_touches_the_core(used):
    policy = r.dynamic_routing_policy(snap(used, ag=1))
    for task, chain in r.CHAINS.items():
        got = r.apply_policy(task, chain, policy)
        assert {f for f, _ in got} <= {f for f, _ in chain}
        if task in r.CORE_TASKS:
            assert got == chain
    if used >= 0.85:
        assert r.apply_policy("clerical", r.CHAINS["clerical"], policy) == []


def test_route_applies_the_live_snapshot(tmp_path, monkeypatch):
    import codex_team
    import handover
    monkeypatch.setattr(r.usage, "DATA", tmp_path)
    monkeypatch.setattr(handover, "DATA", tmp_path)
    monkeypatch.setattr(codex_team, "DATA", tmp_path)
    (tmp_path / "usage.json").write_text(json.dumps({"windows": {"five_hour": {"utilization": 0.9, "resetsAt": 9e9}}}))
    out = r.route("translate", "x", {"antigravity": lambda p, t: (_ for _ in ()).throw(TimeoutError()),
                                     "gemini": lambda p, t: (_ for _ in ()).throw(TimeoutError()),
                                     "claude": lambda p, t: pytest.fail("85% 이상에서 서류일에 Claude 금지")}, now=10.0)
    assert out["ok"] is False


@pytest.mark.parametrize("configured,used", [(0.9, 0.92), (0.6, 0.65)])
def test_winddown_level_follows_the_configured_threshold(monkeypatch, configured, used):
    monkeypatch.setattr(r.usage, "threshold", lambda: configured)
    p = r.dynamic_routing_policy(snap(used))
    assert p["level"] == "winddown" and p["winddown"] and p["halt_clerical"]


def test_router_antigravity_refuses_without_seatbelt(monkeypatch, tmp_path):
    import translator
    monkeypatch.setattr(r.subprocess, "run", lambda *a, **k: pytest.fail("격리 없이 실행 금지"))
    monkeypatch.setattr(translator, "SEATBELT", tmp_path / "none")
    with pytest.raises(RuntimeError):
        r._default_antigravity("x", "flash")
