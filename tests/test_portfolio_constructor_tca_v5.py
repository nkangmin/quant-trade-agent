import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

import common
import execute_order as ex
import futures_book
import portfolio_constructor as pc
import trade_journal as tj

NOW = datetime(2026, 12, 16, 15, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _tmp_journal(tmp_path, monkeypatch):
    monkeypatch.setattr(tj, "log_path", lambda: tmp_path / "trade_log.jsonl")


def stamp(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


def world(d, symbols=("AAPL", "MSFT", "NVDA", "GLD", "QQQ"), size=1.0, stress=1.0, age=0, chart_age=0,
          regime="BULL_TREND", alloc=1.0, positions=None, cash=100_000.0, m5=False):
    rng = np.random.default_rng(1)
    end = int((NOW - timedelta(days=chart_age)).timestamp())
    for s in symbols:
        px = 100 * np.cumprod(1 + rng.normal(0.001, 0.008, 120))
        rows = [[end - 86400 * (119 - i), p, p * 1.005, p * 0.995, p, 1_000_000] for i, p in enumerate(px)]
        bars = [[end - 300 * (20 - i), 100, 101, 99, 100, 1000 + i] for i in range(20)] if m5 else []
        write(d / "charts" / f"{s}.json", {"daily": rows, "m5": bars})
    row = {"expected_return_bps": 60, "jsd": 0.01, "size_multiplier": size, "stress_multiplier": stress,
           "kelly": 0.2, "direction": "LONG", "ok": True}
    ts = stamp(NOW - timedelta(days=age))
    write(d / "anip_brief.json", {"ts": ts, "symbols": {s: row for s in symbols}})
    write(d / "pod_allocation.json", {"ts": ts, "weights": {p: alloc for p in ("micro", "event", "macro", "statarb", "shield")}})
    write(d / "market_meta.json", {"date": NOW.date().isoformat(), "regime": regime, "prices": {}, "earnings": {}})
    write(d / "portfolio_state.json", {"cash_usd": cash, "positions": positions or {}, "peak_equity": cash,
                                       "prev_equity": cash, "initial_capital": cash, "last_prices": {}, "trades_today": []})


def total(out):
    return sum(r["target_weight"] for r in out["rows"])


def test_build_clips_and_shrinks(tmp_path):
    world(tmp_path, m5=True)
    full = pc.build(tmp_path, NOW)
    assert full["rows"], full["notes"]
    assert json.loads((tmp_path / "portfolio_opt.json").read_text()) == full
    for r in full["rows"]:
        if r["symbol"] != "GLD":
            assert r["target_weight"] <= 0.2
        assert sum(s["qty"] for s in r["slices"]) * r["diff"] >= 0
    assert total(full) + full["cash_weight"] == pytest.approx(1, abs=1e-3)

    half = tmp_path / "half"
    world(half, size=0.5, stress=3.0)           # 1 초과 배수는 1 로 잘린다
    shrunk = {r["symbol"]: r["target_weight"] for r in pc.build(half, NOW)["rows"]}
    for r in full["rows"]:
        assert shrunk.get(r["symbol"], 0) <= r["target_weight"] * 0.5 + 1e-3


@pytest.mark.parametrize("kw,limit", [({"regime": "BEAR_CRASH"}, 0.2), ({"alloc": 0.05}, 0.05), ({"regime": "모름"}, 0.2)])
def test_regime_and_pod_caps(tmp_path, kw, limit):
    world(tmp_path, symbols=("AAPL", "MSFT", "NVDA", "QQQ"), **kw)
    out = pc.build(tmp_path, NOW)
    assert total(out) <= limit + 1e-9


def test_loss_budget_and_frozen(tmp_path):
    world(tmp_path)
    out = pc.build(tmp_path, NOW)
    assert total(out) * 0.053 <= 0.028 + 1e-9            # 손절 없는 보유 5% + 왕복비용
    state = json.loads((tmp_path / "portfolio_state.json").read_text())
    write(tmp_path / "portfolio_state.json", {**state, "peak_equity": 200_000})      # MDD 50%
    assert total(pc.build(tmp_path, NOW)) == 0


@pytest.mark.parametrize("kw", [{"age": 6}, {"chart_age": 6}])
def test_stale_is_empty(tmp_path, kw):
    world(tmp_path, **kw)
    assert pc.build(tmp_path, NOW)["rows"] == []


def test_missing_is_empty(tmp_path):
    assert pc.build(tmp_path, NOW)["rows"] == []


def test_flat_price_is_excluded_not_fatal(tmp_path):
    world(tmp_path)
    path = tmp_path / "charts" / "MSFT.json"
    doc = json.loads(path.read_text())
    doc["daily"] = [[r[0], 100, 100, 100, 100, r[5]] for r in doc["daily"]]
    write(path, doc)
    out = pc.build(tmp_path, NOW)
    syms = {r["symbol"] for r in out["rows"]}
    assert syms and "MSFT" not in syms, out["notes"]
    assert any("MSFT" in n for n in out["notes"])


def test_cme_uses_etf_proxy(tmp_path):
    world(tmp_path, symbols=("QQQ", "AAPL"))
    brief = json.loads((tmp_path / "anip_brief.json").read_text())
    brief["symbols"] = {"MNQ": brief["symbols"]["QQQ"]}
    write(tmp_path / "anip_brief.json", brief)
    rows = pc.build(tmp_path, NOW)["rows"]
    assert [(r["symbol"], r["etf_proxy"]) for r in rows] == [("QQQ", "QQQ")]
    assert pc._proxy("MES=F") == ("SPY", "SPY")


def test_clean_rule():
    rule = {"price_below": 90, "vix_above": "30", "until": "2027-01-05", "price_above": float("nan"),
            "toxicity_above": True, "eval": "x", "bocpd_above": 0.5}
    assert tj.clean_rule(rule) == {"price_below": 90, "until": "2027-01-05", "bocpd_above": 0.5}
    assert tj.clean_rule({"until": "2027-13-01"}) == {} == tj.clean_rule("price_below")


def brief(d):
    write(d / "anip_brief.json", {"ts": stamp(datetime.now(timezone.utc)), "symbols": {
        s: {"families_present": ["claude", "gemini"], "falsification_trigger": "지지선 이탈",
            "falsification_rule": {"price_below": 90, "bad": 1}} for s in ("NVDA", "MNQ")}})


def run_paper(tmp_path, orders):
    state = tmp_path / "state.json"
    write(state, {"cash_usd": 100_000.0, "positions": {}, "last_prices": {}, "trades_today": [],
                  "peak_equity": 100_000.0, "prev_equity": 100_000.0})
    market = {"regime": "BULL_TREND", "prices": {"NVDA": 101.0}, "earnings": {}}
    out = ex.run({"orders": orders}, state_path=state, market=market, mode="long")
    return out, json.loads(state.read_text())


ORDER = {"ticker": "NVDA", "side": "BUY", "qty": 10, "limit_price": 102.0, "stop_loss": 98.0, "target": 110.0,
         "decision_price": 100.0}


def test_fill_persists_provenance_and_tca(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "is_paper", lambda: True)
    monkeypatch.setattr(ex, "is_paper", lambda: True)
    brief(tmp_path)
    out, state = run_paper(tmp_path, [ORDER])
    assert out["executed"], out
    pos = state["positions"]["NVDA"]
    assert pos["model_family"] == "claude+gemini" and pos["falsification_rule"] == {"price_below": 90}
    assert pos["falsification_trigger"] == "지지선 이탈" and pos["pod"]
    assert (pos["decision_price"], pos["arrival_price"]) == (100.0, 101.0)
    row = json.loads((tmp_path / "trade_log.jsonl").read_text().splitlines()[-1])
    assert row["pod"] and row["decision_price"] == 100.0
    t = json.loads((tmp_path / "tca_log.jsonl").read_text())
    assert t["delay_bps"] == pytest.approx(100, abs=0.01)
    parts = sum(t[f"{k}_bps"] for k in ("delay", "spread", "impact", "timing"))
    assert parts == pytest.approx(t["total_tca_bps"], abs=0.01)


def test_tca_failure_never_blocks(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "is_paper", lambda: True)
    monkeypatch.setattr(ex, "is_paper", lambda: True)

    def boom():
        raise OSError("disk")

    monkeypatch.setattr(tj, "tca_log_path", boom)
    (tmp_path / "anip_brief.json").write_text("{broken", encoding="utf-8")
    out, state = run_paper(tmp_path, [ORDER])
    assert out["executed"] and state["positions"]["NVDA"]["qty"] == 10


def test_futures_provenance_and_stop_tca(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "is_paper", lambda: True)
    monkeypatch.setattr(futures_book.fr, "validate_futures", lambda *a, **k: {"verdict": "APPROVED", "violations": []})
    brief(tmp_path)
    state = {"cash_usd": 100_000.0, "positions": {}}
    order = {"symbol": "MNQ", "side": "BUY", "qty": 1, "limit_price": 100.0, "stop_loss": 95.0, "target": 120.0,
             "expiry": "2027-03-19"}
    assert futures_book.open_position(state, order, market={"regime": "BULL_TREND"})["status"] == "FILLED"
    assert state["futures"][0]["falsification_rule"] == {"price_below": 90}
    futures_book.check_stops(state, {"MNQ": 94.0})
    rows = [json.loads(x) for x in (tmp_path / "tca_log.jsonl").read_text().splitlines()]
    assert rows[-1]["side"] == "SELL" and rows[-1]["decision_price"] == 95.0 and rows[-1]["total_tca_bps"] > 0


def test_flat_only_in_common_window_is_excluded(tmp_path):
    world(tmp_path)
    for s in ("MSFT", "AAPL"):
        path = tmp_path / "charts" / f"{s}.json"
        doc = json.loads(path.read_text())
        if s == "MSFT":   # 첫 봉만 다르고 이후 멈춤
            doc["daily"] = [doc["daily"][0]] + [[r[0], 100, 100, 100, 100, r[5]] for r in doc["daily"][1:]]
        else:             # 그 첫 봉은 공통 거래일에서 빠진다
            doc["daily"] = doc["daily"][1:]
        write(path, doc)
    out = pc.build(tmp_path, NOW)
    syms = {r["symbol"] for r in out["rows"]}
    assert syms and "MSFT" not in syms, out["notes"]


def test_earnings_blackout_uses_new_york_date(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(pc.rc, "is_earnings_blackout", lambda d, today=None: bool(seen.append(today)))
    world(tmp_path)
    pc.build(tmp_path, datetime(2026, 12, 16, 1, tzinfo=timezone.utc))     # 뉴욕은 아직 12-15
    assert seen and {d.isoformat() for d in seen} == {"2026-12-15"}
