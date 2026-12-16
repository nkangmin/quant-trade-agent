"""V5 F2: 양방향 ANIP. SHORT 는 참고 값이며 현물 켈리(주문 게이트)는 롱 전용으로 남는다."""
from datetime import datetime, timedelta, timezone

import pytest

import belief_fusion as bf
import cognitive_round as cr
import common
import microstructure


def fused(mu, p, regime=None):
    return {"symbol": "NVDA", "expected_return_bps": mu, "p_up": p, "return_std_bps": 100.0, "epistemic_uncertainty": 0.2,
            "size_multiplier": 1.0, "regime_posterior": regime or {"BULL": 0.6, "SIDEWAYS": 0.3, "VOLATILE": 0.0, "CRASH": 0.1}}


@pytest.mark.parametrize("mu,p,want", [(40, 0.6, "LONG"), (-40, 0.4, "SHORT"), (-40, 0.6, "FLAT"), (40, 0.4, "FLAT"), (0, 0.5, "FLAT")])
def test_direction(mu, p, want):
    assert bf.direction(fused(mu, p)) == want


def test_short_view_never_gives_long_kelly():
    f = fused(-40, 0.4)
    assert bf.kelly_fraction(f) == 0.0
    assert bf.kelly_fraction(f, side="SHORT") == bf.kelly_fraction(fused(40, 0.6)) > 0


def test_regime_fragility_follows_side():
    f = fused(-40, 0.4)
    assert bf.deterministic_stress(f)["penalties"]["regime_fragility"] == pytest.approx(0.1)
    assert bf.deterministic_stress(f, side="SHORT")["penalties"]["regime_fragility"] == pytest.approx(0.6)


@pytest.mark.parametrize("feats,want", [({}, 0.0), ({"spread_bps": 20}, 0.2), ({"liquidity_cliff": 1.0}, 0.5), ({"vpin": 0.9}, 0.4),
                                        ({"vpin": 0.3, "liquidity_cliff": 0.0}, 0.0)])
def test_liquidity_penalty(feats, want):
    assert bf.deterministic_stress(fused(40, 0.6), feats)["penalties"]["liquidity_cliff"] == pytest.approx(want)


def test_micro_feats_drops_stale(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    now = datetime.now(timezone.utc)
    old = (now - timedelta(hours=2)).isoformat()
    common.save_json(tmp_path / "microstructure" / "NVDA.json",
                     {"spread_bps": 60.0, "liquidity_cliff": True, "vpin": 0.9, "book_ts": now.isoformat(), "trade_ts": old})
    assert cr._micro_feats("NVDA") == {"spread_bps": 60.0, "liquidity_cliff": 1.0}
    assert cr._micro_feats("AAPL") == {}
    assert microstructure.load("NVDA", tmp_path)


def test_round_reports_direction(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    bars = [[i, p, p * 1.01, p * 0.99, p, 1e6] for i, p in enumerate(200 * 0.996 ** n for n in range(200))]
    res = cr.run_symbol("NVDA", charts={"NVDA": {"daily": bars}}, use_llm=False, publish=False)
    row = cr.brief_row(res)
    assert row["direction"] == res["fused"]["direction"] == bf.direction(res["fused"])
    if row["direction"] == "SHORT":
        assert row["kelly"] == 0.0 and row["short_kelly"] >= 0
    else:
        assert row["short_kelly"] == 0.0
