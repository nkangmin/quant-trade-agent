"""알파 팩토리 생명주기·보존·룩어헤드·승격 관문. LLM 은 주입한 가짜만 쓴다."""
import numpy as np
import pytest

import alpha_factory as af
import common
import experiments
import usage
from quant_core import validation_lab


@pytest.fixture(autouse=True)
def _iso(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(usage, "DATA", tmp_path)


def fake_router(text="def signal(x): return x"):
    calls = []

    def r(task, prompt):
        calls.append(task)
        return {"ok": True, "text": text, "family": "gemini", "tier": "pro"}
    r.calls = calls
    return r


def causal(x):
    return np.convolve(x, np.ones(3) / 3)[: len(x)]          # 과거 3개 평균(인과)


def leaky(x):
    return np.roll(x, -1)                                     # 내일 값을 본다


PRICES = np.cumsum(np.random.default_rng(1).normal(0, 1, 120)) + 100


def test_propose_persists_and_blocks_duplicates():
    h = af.propose("RSI 가 낮으면 반등한다", "human")
    assert h["id"] == "H0001" and h["status"] == "proposed"
    with pytest.raises(af.DuplicateHypothesis):
        af.propose("rsi가  낮으면 반등한다!", "claude")
    assert len(af.load()) == 1
    with pytest.raises(ValueError):
        af.propose("x", "robot")


def test_propose_via_router_and_failed_router():
    r = fake_router("거래량 급증 뒤 다음날 평균회귀")
    h = af.propose(None, "gemini", router=r)
    assert h["statement"].startswith("거래량") and r.calls == ["hypothesis"]
    assert af.propose(None, "gemini", router=lambda t, p: {"ok": False}) is None


def test_lifecycle_full_path_to_paper_promotion(monkeypatch):
    monkeypatch.setattr(validation_lab, "gauntlet", lambda *a, **k: {"passed": True, "reasons": [], "n_trials": 5, "checks": {}})
    h = af.propose("가설 A", "human")
    af.formalize(h, fake_router())
    assert h["status"] == "specified" and h["spec"]["executed"] is False and "def signal" in h["spec"]["code"]
    assert af.lookahead_test(causal, PRICES, h)["ok"] and h["status"] == "lookahead_tested"
    af.run_gauntlet(h, np.zeros(100), np.zeros(100), np.zeros((100, 4)))
    assert h["status"] == "gauntlet"
    af.to_shadow(h)
    assert h["status"] == "shadow"
    res = af.check_scorecard(h, {"days": 70, "total": 0.05}, {"qqq": 0.03, "rules": 0.02})
    assert res["ok"] and h["status"] == "scorecard"
    af.promote_paper(h)
    assert h["status"] == "promoted_paper" and h["paper_only"] is True
    assert [x["status"] for x in af.get(h["id"])["history"]] == ["proposed", "specified", "lookahead_tested", "gauntlet", "shadow", "scorecard", "promoted_paper"]
    assert experiments.summary()["runs"] == 1


def test_invalid_transition_rejected():
    h = af.propose("가설 B", "human")
    with pytest.raises(ValueError):
        af.promote_paper(h)
    with pytest.raises(ValueError):
        af.to_shadow(h)


def test_lookahead_catches_future_reference_and_passes_causal():
    assert af.lookahead_test(causal, PRICES)["ok"]
    bad = af.lookahead_test(leaky, PRICES)
    assert not bad["ok"] and bad["violations"]
    assert not af.lookahead_test(lambda x: x[:-1], PRICES)["ok"]
    assert not af.lookahead_test(lambda x: 1 / 0, PRICES)["ok"]


def test_rejected_is_kept_with_reason_and_stage_and_blocks_repropose():
    h = af.propose("미래 참조 가설", "claude")
    h["status"] = "specified"
    af._upsert(h)
    af.lookahead_test(leaky, PRICES, h)
    saved = af.get(h["id"])
    assert saved["status"] == "rejected" and saved["stage"] == "lookahead_tested" and saved["reason"]
    with pytest.raises(af.DuplicateHypothesis):
        af.propose("미래 참조 가설", "gemini")
    with pytest.raises(ValueError):
        af._save([])                                          # 삭제 금지
    assert len(af.load()) == 1


def test_real_gauntlet_rejects_noise_with_reasons():
    rng = np.random.default_rng(3)
    h = af.propose("노이즈 가설", "human")
    h["status"] = "lookahead_tested"
    af._upsert(h)
    res = af.run_gauntlet(h, rng.normal(0, 0.01, 300), np.full(300, 0.5), rng.normal(0, 0.01, (300, 6)))
    assert not res["passed"] and h["status"] == "rejected" and h["stage"] == "gauntlet" and h["reason"]
    assert experiments.summary()["tried"] == 6


def test_scorecard_blocks_small_sample_and_requires_both_benchmarks():
    h = af.propose("가설 C", "human")
    h["status"] = "shadow"
    af._upsert(h)
    r = af.check_scorecard(h, {"days": 59, "total": 0.5}, {"qqq": 0.0, "rules": 0.0})
    assert not r["ok"] and r["reason"] == "표본부족" and h["status"] == "shadow"
    with pytest.raises(ValueError):
        af.promote_paper(h)
    assert not af.check_scorecard(h, {"days": 80, "total": 0.05}, {"qqq": 0.04, "rules": 0.06})["ok"]
    assert h["status"] == "rejected" and h["stage"] == "scorecard"


def test_scorecard_accepts_scorecard_summary_shape():
    h = af.propose("가설 D", "human")
    h["status"] = "shadow"
    af._upsert(h)
    s = {"days": 61, "agents": {"total": 0.06}, "qqq": {"total": 0.02}, "rules": {"total": 0.03}}
    assert af.check_scorecard(h, s)["ok"] and h["status"] == "scorecard"


def test_step_orchestration_stops_without_inputs_then_advances(monkeypatch):
    monkeypatch.setattr(validation_lab, "gauntlet", lambda *a, **k: {"passed": True, "reasons": [], "n_trials": 1, "checks": {}})
    h = af.propose("가설 E", "human")
    af.step(h)
    assert h["status"] == "proposed"
    af.step(h, router=fake_router(), signal_fn=causal, prices=PRICES)
    assert h["status"] == "lookahead_tested"
    af.step(h, returns=np.zeros(50), turnover=np.zeros(50), perf_matrix=np.zeros((50, 2)), shadow_summary={"days": 10, "total": 1}, benchmark={"qqq": 0, "rules": 0})
    assert h["status"] == "shadow"                            # 표본부족으로 멈춤
    af.step(h, shadow_summary={"days": 90, "total": 0.1}, benchmark={"qqq": 0.0, "rules": 0.0})
    assert h["status"] == "promoted_paper"
