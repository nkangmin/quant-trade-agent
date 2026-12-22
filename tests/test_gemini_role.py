import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cognitive_round  # noqa: E402
import gemini_role  # noqa: E402

GOOD = {"symbol": "NVDA", "horizon_bars": 5, "expected_return_bps": 10, "return_std_bps": 200, "tail_left_5pct_bps": -300,
        "p_up": 0.55, "epistemic_uncertainty": 0.5, "regime_posterior": {"BULL": 0.25, "SIDEWAYS": 0.25, "VOLATILE": 0.25, "CRASH": 0.25},
        "signal_lineage": ["ta"], "falsification_trigger": "20일선 이탈", "model_family": "claude"}


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(gemini_role.usage, "record_call", lambda *a, **k: None)
    monkeypatch.setattr(gemini_role.usage, "family_available", lambda *a, **k: True)
    monkeypatch.setattr(gemini_role, "enabled", lambda: True)


@pytest.mark.parametrize("agent", ["00", "05", "11", "18", "19", "1", "01_fundamental_analyst"])
def test_only_allowlisted_roles(agent, tmp_path):
    def caller(*a):
        raise AssertionError("부르면 안 됨")
    with pytest.raises(PermissionError):
        gemini_role.run(agent, ["NVDA"], tmp_path / "d.json", caller)


@pytest.mark.parametrize("reply", ["", "not json", '{"beliefs":[]}', json.dumps({"beliefs": [{**GOOD, "p_up": 2}]})])
def test_bad_reply_writes_nothing(reply, tmp_path):
    with pytest.raises(ValueError):
        gemini_role.run("02", ["NVDA"], tmp_path / "d.json", lambda *a: reply)
    assert not (tmp_path / "d.json").exists()


def test_call_failure_exits_nonzero(monkeypatch, capsys):
    def boom(*a):
        raise RuntimeError("agy 를 격리해 실행할 수 없음")
    monkeypatch.setattr(gemini_role.llm_router, "_default_antigravity", boom)
    assert gemini_role.main(["02", "--symbols", "NVDA"]) == 1
    assert "실패" in capsys.readouterr().err


def test_labelled_gemini_and_not_read_as_claude(tmp_path):
    p = tmp_path / "d.json"
    for agent in ("01", "02"):
        gemini_role.run(agent, ["NVDA"], p, lambda *a: json.dumps({"beliefs": [GOOD]}))
    assert set(json.loads(p.read_text())["trade_mode"]["steps"]) == {"01", "02"}
    assert cognitive_round._debate_beliefs("NVDA", p) == []
    assert [b["model_family"] for b in cognitive_round._debate_beliefs("NVDA", p, "gemini")] == ["gemini", "gemini"]


def _write(path, family, p_up, mu, date=None, at=None):
    from datetime import date as day, datetime
    b = {**GOOD, "agent_id": "x", "model_id": "m", "model_family": family, "p_up": p_up, "expected_return_bps": mu, "return_std_bps": 50}
    path.write_text(json.dumps({"trade_mode": {"date": date or day.today().isoformat(), "times": {"02": at or datetime.now().isoformat()},
                                               "steps": {"02": {"anip": [b]}}}}))


@pytest.mark.parametrize("pre", [None, (0.6, 30), (0.3, -40)])
@pytest.mark.parametrize("p_up,mu", [(0.01, 900), (0.99, 900), (0.01, -900), (0.55, 10)])
def test_role_belief_never_increases_size(pre, p_up, mu, tmp_path):
    pre_file = tmp_path / "pre.json"
    g = {**GOOD, "agent_id": "g", "model_id": "m", "model_family": "gemini"}
    pre_file.write_text(json.dumps({"NVDA": [{**g, "p_up": pre[0], "expected_return_bps": pre[1]}] if pre else []}))
    d = tmp_path / "d.json"

    def run():
        return cognitive_round.run_symbol("NVDA", {}, news="x", debate_path=d, pre_path=pre_file, phase="fuse", publish=False,
                                          calibration={}, router=lambda *a, **k: {"ok": False})
    d.write_text("{}")
    base = run()
    _write(d, "gemini", p_up, mu)
    got = run()
    for r in (base, got):
        assert r["ok"]
    assert got["kelly"] <= base["kelly"] and got["stress_multiplier"] <= base["stress_multiplier"]
    for k in ("size_multiplier", "short_kelly"):
        assert got["fused"][k] <= base["fused"][k]
    assert abs(got["fused"]["p_up"] - 0.5) <= abs(base["fused"]["p_up"] - 0.5) + 1e-9
    assert got["fused"]["direction"] in (base["fused"]["direction"], "FLAT")


def test_stale_date_and_earlier_round_ignored(tmp_path):
    d, pre = tmp_path / "d.json", tmp_path / "pre.json"
    _write(d, "claude", 0.6, 10, date="2000-01-01")
    assert cognitive_round._debate_beliefs("NVDA", d) == []
    pre.write_text("{}")
    _write(d, "claude", 0.6, 10, at="2000-01-01T00:00:00")
    assert cognitive_round._debate_beliefs("NVDA", d, pre_file=pre) == []


@pytest.mark.parametrize("w", [{"SGOV": 0.6, "GLD": 0.5, "TLT": 0}, {"SGOV": -0.1, "GLD": 0, "TLT": 0},
                               {"SGOV": 0.1, "GLD": 0, "QQQ": 0}, {"SGOV": True, "GLD": 0, "TLT": 0}])
def test_bad_defense_weights(w):
    with pytest.raises(ValueError):
        gemini_role.parse_reply("12", json.dumps({"defense_weights": w, "hedge_trigger": "a", "reason": "b"}), [])


def test_resets_take_the_lock(tmp_path, monkeypatch):
    import inspect

    import blind_replay
    import log_step
    seen = []
    real = log_step.debate_lock
    monkeypatch.setattr(log_step, "debate_lock", lambda p: seen.append(p) or real(p))
    log_step.new_cycle("T", tmp_path / "d.json")
    assert seen == [tmp_path / "d.json"]
    assert "with log_step.debate_lock(log_step.DEBATE)" in inspect.getsource(blind_replay)


def test_six_symbols_fit_and_rejection_is_failure(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(gemini_role.usage, "record_call", lambda f, m, ok, kind="", **k: calls.append((ok, kind)))
    syms = ["NVDA", "AAPL", "MSFT", "META", "AMZN", "TSLA"]
    big = {**GOOD, "signal_lineage": ["x" * 300] * 30, "falsification_trigger": "y" * 900}
    gemini_role.run("02", syms, tmp_path / "d.json", lambda *a: json.dumps({"beliefs": [{**big, "symbol": s} for s in syms]}))
    with pytest.raises(ValueError):
        gemini_role.run("02", syms, tmp_path / "d.json", lambda *a: "nope")
    assert calls == [(True, ""), (False, "parse")]
