"""Gemini 상위 모델 배선: pro 는 안티그래비티 상위 모델, 실패하면 API. 평가 계획은 300회 한도 안."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_eval  # noqa: E402
import llm_router  # noqa: E402


def test_pro_uses_antigravity_then_api(monkeypatch):
    monkeypatch.setattr(llm_router.gemini_client, "generate", lambda p, tier: f"api:{tier}")
    monkeypatch.setattr(llm_router, "_default_antigravity", lambda p, tier: f"agy:{tier}")
    assert llm_router._default_gemini("x", "pro") == "agy:pro"
    assert llm_router._default_gemini("x", "flash") == "api:flash"

    def boom(p, tier):
        raise RuntimeError("quota")

    monkeypatch.setattr(llm_router, "_default_antigravity", boom)
    assert llm_router._default_gemini("x", "pro") == "api:pro"


def test_gemini_top_plan_covers_all_agents_within_budget():
    jobs = agent_eval.build_plan(gemini_top=True)
    agents = {p.stem for p in agent_eval.AGENTS.glob("*.md")}
    assert {j["agent"] for j in jobs} == agents
    assert {j["model"] for j in jobs if j["provider"] == "antigravity"} == {agent_eval.ag.TOP_MODEL}
    assert len(jobs) <= agent_eval.MAX_CALLS
