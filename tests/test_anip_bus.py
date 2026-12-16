"""ANIP 버스·텔레메트리·PIT 어댑터. 네트워크·LLM 호출 없음."""
import json
from datetime import date

import numpy as np
import pytest

import alpha_factory
import anip_bus
import belief_fusion as bf
import common
import experiments
import pit_data
import telemetry
import usage


@pytest.fixture(autouse=True)
def _iso(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(usage, "DATA", tmp_path)


def belief(fam, p, sym="NVDA"):
    return dict(agent_id=f"a-{fam}", model_family=fam, model_id="m", symbol=sym, horizon_bars=78, expected_return_bps=40.0, return_std_bps=100.0,
                tail_left_5pct_bps=-200.0, p_up=p, epistemic_uncertainty=0.2,
                regime_posterior={"BULL": 0.5, "SIDEWAYS": 0.3, "VOLATILE": 0.15, "CRASH": 0.05},
                signal_lineage=["x"], falsification_trigger="VIX>30", information_gain_kl=0.01)


def _publish(sym="NVDA"):
    bs = [belief("claude", 0.6, sym), belief("gemini", 0.55, sym)]
    return anip_bus.publish(sym, bs, bf.fuse(bs), [])


def test_bus_roundtrip_and_history(tmp_path):
    assert anip_bus.latest() == {"ts": None, "symbols": {}}
    _publish("NVDA")
    _publish("AAPL")
    d = anip_bus.latest()
    assert set(d["symbols"]) == {"NVDA", "AAPL"} and d["ts"]
    e = d["symbols"]["NVDA"]
    assert set(e) == {"beliefs", "fused", "stress", "stress_multiplier", "kelly"}
    assert e["fused"]["ok"] and len(e["beliefs"]) == 2 and e["stress_multiplier"] == 1.0 and 0 <= e["kelly"] <= 1
    lines = (tmp_path / "anip_bus" / "history.jsonl").read_text().splitlines()
    assert len(lines) == 2 and json.loads(lines[0])["symbol"] == "NVDA"


def test_bus_history_is_trimmed(monkeypatch):
    monkeypatch.setattr(anip_bus, "HISTORY_KEEP", 3)
    for _ in range(5):
        _publish()
    assert len((common.DATA / "anip_bus" / "history.jsonl").read_text().splitlines()) == 3


def test_bus_custom_path_and_corrupt_file(tmp_path):
    p = tmp_path / "x" / "l.json"
    anip_bus.publish("A", [], {"ok": False}, [], path=p)
    assert "A" in anip_bus.latest(p)["symbols"]
    p.write_text("{broken")
    assert anip_bus.latest(p)["symbols"] == {}


def test_telemetry_schema_and_determinism(tmp_path):
    _publish("NVDA")
    rng = np.random.default_rng(0)
    mat = rng.normal(0, 0.01, (120, 5))
    doc = telemetry.build(returns=rng.normal(0, 0.01, 200), returns_matrix=mat)
    assert set(doc) == {"ts", "regime_posterior", "jsd_mean", "jsd_by_symbol", "rmt", "hypotheses", "model_scores", "llm_usage", "vetoes_today",
                        "by_pod", "by_model_family", "tca_summary", "microstructure_summary", "alpha_dsl_stats", "watchdog_alerts"}
    assert set(doc["regime_posterior"]) == {"BULL", "SIDEWAYS", "VOLATILE", "CRASH"}
    assert abs(sum(doc["regime_posterior"].values()) - 1) < 1e-3
    assert set(doc["rmt"]) == {"absorption_ratio", "effective_rank"} and 1 <= doc["rmt"]["effective_rank"] <= 5
    assert set(doc["hypotheses"]) == {"generated", "rejected", "passed", "shadow", "promoted"}
    assert "NVDA" in doc["jsd_by_symbol"] and doc["vetoes_today"] == []
    assert json.loads((tmp_path / "telemetry.json").read_text())["jsd_mean"] == doc["jsd_mean"]


def test_telemetry_fallback_to_fused_and_hypothesis_counts():
    _publish("NVDA")
    alpha_factory.propose("가설 하나", "human")
    h = alpha_factory.propose("가설 둘", "human")
    alpha_factory.reject(h, "x", "gauntlet")
    doc = telemetry.build()
    assert doc["regime_posterior"]["BULL"] == pytest.approx(0.5, abs=1e-3)
    assert doc["rmt"] == {"absorption_ratio": None, "effective_rank": None}
    assert doc["hypotheses"]["generated"] == 2 and doc["hypotheses"]["rejected"] == 1


def test_telemetry_vetoes_today(tmp_path):
    (tmp_path / "proposal.json").write_text(json.dumps({"date": "2026-12-16", "risk_result": {"verdict": "VETO", "violations": ["손절 없음"]}}))
    assert telemetry.build(today="2026-12-16")["vetoes_today"] == ["손절 없음"]
    assert telemetry.build(today="2026-12-17")["vetoes_today"] == []


# ── PIT ─────────────────────────────────────────────────────────────────────
def _mem():
    return pit_data.InMemoryPitProvider(
        {"AAA": ("2010-01-01", None), "DEAD": ("2012-01-01", "2020-06-01"), "NEW": ("2021-01-01", None)},
        {"DEAD": [("2020-05-01", 5.0), ("2020-05-04", 4.0, "2020-05-10")], "AAA": [("2020-05-01", 10.0)]})


def test_pit_universe_includes_delisted_before_delisting_date():
    p = _mem()
    assert p.universe_asof("2020-05-01") == ["AAA", "DEAD"]            # 폐지 전이므로 포함(생존편향 완화)
    assert p.universe_asof("2020-06-01") == ["AAA"] and p.universe_asof("2011-01-01") == ["AAA"]
    assert p.delisted("2020-06-01") == ["DEAD"] and p.delisted("2020-05-31") == []


def test_pit_prices_hide_data_after_asof():
    p = _mem()
    r = p.prices(["DEAD"], "2020-01-01", "2020-12-31", "2020-05-05")
    assert r["DEAD"] == [("2020-05-01", 5.0)]                           # 5/4 는 5/10 에 공시 → 5/5 에선 안 보임
    assert len(p.prices(["DEAD"], "2020-01-01", "2020-12-31", "2020-05-10")["DEAD"]) == 2
    assert p.prices(["DEAD"], "2020-01-01", "2020-12-31", "2020-04-01")["DEAD"] == []


def test_pit_csv_provider_matches_memory(tmp_path):
    (tmp_path / "listings.csv").write_text("symbol,listed,delisted\nAAA,2010-01-01,\nDEAD,2012-01-01,2020-06-01\n")
    (tmp_path / "prices_DEAD.csv").write_text("date,close,known_at\n2020-05-01,5.0,\n2020-05-04,4.0,2020-05-10\n")
    c = pit_data.CsvPitProvider(tmp_path)
    assert c.universe_asof(date(2020, 5, 1)) == ["AAA", "DEAD"] and c.delisted("2021-01-01") == ["DEAD"]
    assert c.prices(["DEAD"], "2020-01-01", "2020-12-31", "2020-05-05")["DEAD"] == [("2020-05-01", 5.0)]
    with pytest.raises(TypeError):
        pit_data.PointInTimeProvider()


def test_session_records_anip_bus_state(monkeypatch):
    import session
    saved = {}
    monkeypatch.setattr(session, "write", lambda **kw: saved.update(kw))
    assert session.record_anip_bus() is None and not saved          # 버스 없음 → 건너뜀
    _publish("NVDA")
    info = session.record_anip_bus()
    assert info["n"] == 1 and saved["anip_bus"]["kelly"]["NVDA"] is not None
