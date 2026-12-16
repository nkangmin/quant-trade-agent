import contextlib
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import cognitive_nodes  # noqa: E402
import common  # noqa: E402
import execute_order  # noqa: E402
import mode_playbook  # noqa: E402
import modes  # noqa: E402
import pod_allocator  # noqa: E402
import positions_review  # noqa: E402
import risk_calculator as rc  # noqa: E402
import session  # noqa: E402
from safety import NY  # noqa: E402


def test_pods_and_aliases():
    assert list(modes.PODS) == ["omni", "micro", "event", "macro", "statarb", "shield"]
    assert [p["id"] for p in modes.PODS.values()] == list(range(6))
    assert set(modes.MODES) == {"beast", "scalp", "long"}
    for raw, want in ((0, "omni"), ("단타", "micro"), ("swing", "event"), ("장기 투자", "macro"), ("페어", "statarb"), ("위기", "shield")):
        assert modes.normalize_pod(raw) == want
    assert modes.normalize_pod("moon") is None and modes.normalize_pod(None) is None
    assert [modes.normalize(x) for x in "123"] == ["beast", "scalp", "long"]


def test_set_pod_sets_legacy_mode_and_mode_change_releases_pod():
    assert modes.get_pod() == "macro"
    assert modes.set_pod("5") == "shield" and modes.get_mode() == "long" and modes.get_pod() == "shield"
    modes.set_mode("3")
    assert modes.get_pod() == "shield"                 # 같은 모드를 다시 골라도 방어는 유지
    modes.set_mode("1")
    assert modes.get_pod() == "shield" and modes.get_mode() == "beast"   # 모드 전환(/start)으로는 방어가 풀리지 않는다
    assert modes.set_pod("micro") == "micro" and modes.get_pod() == "micro"
    modes.set_mode("3")
    assert modes.get_pod() == "macro"
    with pytest.raises(ValueError):
        modes.set_pod("moon")


def test_shield_vetoes_only_non_safe_buys():
    market = {"regime": "BULL_TREND", "prices": {"AAPL": 100.0, "SGOV": 100.0}, "earnings": {}}
    order = lambda t: {"orders": [{"ticker": t, "side": "BUY", "qty": 5, "limit_price": 100.0, "stop_loss": 99.0, "target": 103.0}]}  # noqa: E731
    state = common.default_state(10_000)
    assert rc.validate_orders(order("AAPL"), state, market, mode="long")["verdict"] == "APPROVED"
    modes.set_pod("shield")
    for mode in ("long", None):
        res = rc.validate_orders(order("AAPL"), state, market, mode=mode)
        assert res["verdict"] == "VETO" and any("shield" in v for v in res["violations"])
    assert rc.validate_orders(order("SGOV"), state, market, mode="long")["verdict"] == "APPROVED"


def test_beast_zero_hold_days_is_same_day_not_unlimited():
    assert modes.MODES["beast"]["max_hold_days"] == 0 and "보유 당일" in modes.brief("beast")
    today = date(2026, 11, 25)
    pos = {"mode": "beast", "avg_price": 100, "stop_loss": 95, "opened": today.isoformat()}
    assert session.exit_reason(pos, 100, 100, 100, today) is None               # 당일 매수분을 바로 팔지 않는다
    assert session.exit_reason(pos, 100, 100, 5, today) == "단타 마감 청산"
    assert "이월" in session.exit_reason({**pos, "opened": "2026-11-24"}, 100, 100, 100, today)
    state = {"positions": {"AAA": {**pos, "qty": 1, "opened": "2026-11-24"}}}
    assert "당일 보유 원칙 초과" in positions_review.review(state, {"AAA": 100}, today=today)[0]


def test_winddown_still_flattens_beast_before_close(monkeypatch):
    state = {"cash_usd": 0, "last_prices": {}, "positions": {
        "LOSE": {"mode": "beast", "qty": 1, "avg_price": 100, "stop_loss": 90},
        "SWING": {"mode": "scalp", "qty": 1, "avg_price": 100, "stop_loss": 90}}}
    monkeypatch.setenv("PAPER_TRADING", "True")
    monkeypatch.setattr(common, "ledger_lock", lambda: contextlib.nullcontext())
    monkeypatch.setattr(common, "load_state", lambda path=None: state)
    monkeypatch.setattr(common, "save_state", lambda s, path=None: None)
    monkeypatch.setattr(execute_order, "record_trade", lambda *a, **k: None)
    now = datetime(2026, 11, 25, 15, 56, tzinfo=NY)
    out = session.run_exits({"LOSE": 98, "SWING": 98}, {}, now, winddown=True, close_flatten=True)
    assert [x["ticker"] for x in out] == ["LOSE"] and set(state["positions"]) == {"SWING"}


def test_allocator_is_bounded_deterministic_and_conservative(tmp_path):
    calm = dict(regime_posterior={"BULL": 0.9, "SIDEWAYS": 0.1, "VOLATILE": 0, "CRASH": 0}, absorption=0.3,
                bocpd_prob=0.02, brier={"claude": {"brier": 0.18}}, vix_term_ratio=0.85)
    out = tmp_path / "a.json"
    good = pod_allocator.allocate(path=out, **calm)
    assert out.exists() and pod_allocator.compute(**calm)["weights"] == good["weights"]
    blind = pod_allocator.allocate(write=False)
    for doc in (good, blind, pod_allocator.compute(**{**calm, "vix_term_ratio": 1.3, "absorption": 0.95})):
        w = doc["weights"]
        assert "omni" not in w and all(v >= 0 for v in w.values()) and sum(w.values()) <= 1 + 1e-9
    risky = lambda d: sum(v for k, v in d["weights"].items() if k != "shield")  # noqa: E731
    assert risky(blind) < risky(good) and blind["reasons"]
    assert pod_allocator.inputs_from_telemetry({"ts": "2000-01-01T00:00:00Z"}) == {}


def test_nodes_cover_all_agents_and_playbook_uses_names():
    assert list(cognitive_nodes.NODES) == [f"{i:02d}" for i in range(26)]
    assert len({n["name"] for n in cognitive_nodes.NODES.values()}) == 26
    assert cognitive_nodes.name("00") == "Meta-Orchestrator"
    assert "- 01: [Fundamental-Factor Encoder] " in mode_playbook.render("long", "장기", "")
