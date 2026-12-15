"""M11b: VIX dict, 서사 숫자 가드 정책, research_view 소문자 상태, register_spec, gauntlet 비용 정확성."""
import json

import numpy as np
import pytest

import alpha_factory as af
import common
import institutional_report as ir
import research_view
import usage
from quant_core import validation_lab as vl


def test_vix_float_dict_none():
    assert "18.50" in ir._vix_text(18.5)
    t = ir._vix_text({"close": 21.3, "avg20": 19.0, "percentile_1y": 0.72})
    assert "21.30" in t and "19.00" in t and "72%" in t
    assert ir._vix_text(None) == ir.NA and ir._vix_text({"close": None}) == ir.NA


def test_narrative_harmless_prose_passes():
    ok, off = ir.verify_narrative_numbers("1차 점검과 2단계 검토, 3가지 요인. 60거래일 표본. 일일 손실 한도 2.8% 와 정리 기준 2.5% 를 지켰습니다.", {})
    assert ok, off


@pytest.mark.parametrize("txt", ["수익률 2.8% 를 기록", "Sharpe 1.7 달성", "하루 $1,234 이익", "초과수익 35bps", "승률 73%", "Brier 0.21", "연 수익률 60%"])
def test_narrative_hallucinated_blocked(txt):
    ok, off = ir.verify_narrative_numbers(txt, {})
    assert not ok and off


def test_narrative_grounded_passes():
    assert ir.verify_narrative_numbers("수익률 2.8%", {"ret": 0.028})[0]


def test_research_view_lowercase(tmp_path):
    d = tmp_path / "data" / "research"
    d.mkdir(parents=True)
    hs = [{"id": "H1", "statement": "가설 하나", "source": "gemini", "status": "rejected", "stage": "gauntlet",
           "gauntlet": {"passed": False, "reasons": ["DSR 미달"]}},
          {"id": "H2", "statement": "둘", "source": "human", "status": "promoted_paper"},
          {"id": "H3", "statement": "셋", "source": "claude", "status": "shadow"},
          {"id": "H4", "name": "n", "status": "PASS"}]
    (d / "hypotheses.json").write_text(json.dumps(hs), encoding="utf-8")
    out = research_view.build(tmp_path)["hypotheses"]
    assert [h["status"] for h in out] == ["REJECTED", "PASS", "HOLD", "PASS"]
    assert out[0]["name"] == "가설 하나" and out[0]["mechanism"] == "[gemini] gauntlet" and "DSR 미달" in out[0]["net"]


def test_register_spec(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(usage, "DATA", tmp_path)
    h = af.propose("테스트 가설 문장", "human")
    h = af.register_spec(h, "def signal(x): return x")
    assert h["status"] == "specified" and h["spec"]["by"] == "human" and h["spec"]["executed"] is False
    with pytest.raises(ValueError):
        af.register_spec(h, "again")


def test_gauntlet_cost_exact():
    n, cost = 200, 10.0
    rng = np.random.default_rng(1)
    gross = rng.normal(0.002, 0.01, n)
    to = np.full(n, 0.5)
    net1 = gross - to * cost / 1e4
    pm = rng.normal(0, 0.01, (n, 4))
    res = vl.gauntlet(net1, to, pm, cost_bps=cost, n_trials=4, n_boot=20, gross_returns=gross)
    assert res["checks"]["cost2x"]["value"] == pytest.approx(vl.sharpe(gross - 2 * to * cost / 1e4))
    cs = vl.cost_stress(gross, to, cost, mults=(1, 2, 3))
    assert cs[1]["sharpe"] == pytest.approx(vl.sharpe(net1))
    assert cs[2]["sharpe"] != pytest.approx(cs[3]["sharpe"])
    # gross 미제공(하위호환): returns 를 gross 로 간주
    res2 = vl.gauntlet(gross, to, pm, cost_bps=cost, n_trials=4, n_boot=20)
    assert res2["checks"]["cost2x"]["value"] == pytest.approx(res["checks"]["cost2x"]["value"])
