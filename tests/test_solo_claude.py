"""SOLO_CLAUDE 기본값: 외부 AI 호출 0, 레드팀은 켈리를 늘리지 못한다."""
import json
import subprocess

import numpy as np
import pytest

import antigravity_team
import codex_team
import cognitive_round as cr
import gemini_client
import gemini_role
import handover
import llm_router
import usage
import usage_board

REAL_AGY, REAL_CODEX = antigravity_team.agy_binary, codex_team.binary      # conftest 가 바꾸기 전 원본


@pytest.fixture(autouse=True)
def _solo(monkeypatch, tmp_path):
    monkeypatch.setattr(usage, "family_file", lambda: tmp_path / "llm_usage.json")     # 실제 사용량 장부를 건드리지 않는다
    monkeypatch.setattr(antigravity_team, "agy_binary", REAL_AGY)
    monkeypatch.setattr(codex_team, "binary", REAL_CODEX)
    monkeypatch.setattr(antigravity_team, "SANDBOX", tmp_path / "box")
    monkeypatch.delenv("SOLO_CLAUDE", raising=False)      # conftest 의 2사 고정값을 지워 런타임 기본값으로


def test_no_external_ai_process_or_http(monkeypatch):
    calls = []

    def run(cmd, *a, **k):
        calls.append(str(cmd[0]))
        raise OSError("blocked")

    monkeypatch.setenv("GEMINI_API_KEY", "dummy")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr("requests.post", lambda *a, **k: pytest.fail("HTTP"))
    assert antigravity_team.agy_binary() is None and codex_team.binary() is None
    assert not gemini_client.available() and not gemini_role.enabled()
    with pytest.raises(gemini_client.GeminiError):
        gemini_client.generate("x")
    for fn in (llm_router._default_gemini, llm_router._default_antigravity):
        with pytest.raises(RuntimeError):
            fn("x", "pro")
    assert usage_board.ask_antigravity(run) == [] and usage_board.ask_codex() == [] and usage_board.ask_gemini() == []
    handover.translate_titles(["Stocks rise"], runner=run)
    assert not [c for c in calls if any(n in c for n in ("gemini", "agy", "codex", "sandbox-exec"))]


def test_router_ladder_is_claude_only(monkeypatch):
    seen = []

    def claude(prompt, tier):
        seen.append(tier)
        raise RuntimeError("down")

    monkeypatch.setattr(llm_router, "usage_snapshot", lambda now=None: {})
    monkeypatch.setattr(llm_router.usage, "family_available", lambda *a, **k: True)
    monkeypatch.setattr(llm_router.usage, "record_call", lambda *a, **k: None)
    res = llm_router.route("formalize", "x", {"claude": claude, "gemini": lambda *a: pytest.fail("gemini")})
    assert seen == ["opus", "sonnet", "haiku"] and not res["ok"]


def _belief(p, mu, **extra):
    return {"horizon_bars": 5, "expected_return_bps": mu, "return_std_bps": 2000, "tail_left_5pct_bps": -3000, "p_up": p,
            "epistemic_uncertainty": 0.2, "regime_posterior": {"BULL": 0.4, "SIDEWAYS": 0.3, "VOLATILE": 0.2, "CRASH": 0.1}, **extra}


def _round(tmp_path, red, prompts=None):
    def router(task, prompt, callers=None):
        if prompts is not None:
            prompts.append((task, prompt))
        if task.startswith("red_team"):
            body = red
        else:
            body = _belief(0.77, 120, agent_id="a", model_id="m", falsification_trigger="STRUCTURAL-THESIS")
        if body is None:
            return {"ok": False}
        return {"ok": True, "text": json.dumps(body), "family": "claude", "tier": "sonnet"}

    charts = {"NVDA": 100 * np.exp(np.cumsum(np.random.default_rng(3).normal(0.002, 0.03, 200)))}
    return cr.run_symbol("NVDA", charts=charts, router=router, news="", publish=False, debate_path=tmp_path / "d.json",
                         corpus_path=tmp_path / "c.json", pre_path=tmp_path / "p.json", calibration={})


def test_red_team_only_reduces(tmp_path):
    prompts = []
    agree = _round(tmp_path, _belief(0.99, 900), prompts)
    bear = _round(tmp_path, _belief(0.1, -300, penalties={"regime_fragility": 0.5}))
    veto = _round(tmp_path, _belief(0.99, 900, veto=True))
    missing = _round(tmp_path, None)
    base = missing["fused"]["size_multiplier"] / cr.UNCONFIGURED_SHRINK       # 레드팀 적용 전 크기
    assert all(r["fused"]["size_multiplier"] <= base + 1e-4 for r in (agree, bear, veto))
    assert all(r["fused"]["p_up"] == missing["fused"]["p_up"] for r in (agree, bear, veto))     # 방향 확신도 그대로
    assert 0 < bear["kelly"] < agree["kelly"] and veto["kelly"] == 0.0
    assert missing["kelly"] > 0 and missing["fused"]["red_team"]["status"] == "missing"
    assert missing["fused"]["families_missing"] == []
    red = [p for t, p in prompts if t.startswith("red_team")]
    assert len(red) == 1 and "STRUCTURAL-THESIS" not in red[0] and "0.77" not in red[0]
