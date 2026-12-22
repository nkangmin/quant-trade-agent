"""V5 F1 pod 엔진 (합성 자료, 오프라인)."""
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import common  # noqa: E402
import cross_asset_data  # noqa: E402
import engine  # noqa: E402
import market_data  # noqa: E402
import pod_engines  # noqa: E402
from common import save_json  # noqa: E402


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path / "data")
    monkeypatch.setattr(market_data, "BASE", tmp_path / "md")
    monkeypatch.setattr(cross_asset_data, "vix_ratio", lambda: pd.Series(dtype=float))
    monkeypatch.setattr(common, "load_state", lambda *a, **k: {"positions": {}})
    (tmp_path / "data").mkdir()
    return tmp_path


def _write(shock: float, end=None, cointegrated: bool = True):
    """KO = 5 + PEP + 잡음. 마지막 날에 shock 만큼 벌린다."""
    rng = np.random.default_rng(1)
    idx = pd.bdate_range(end=end or pd.Timestamp.now().normalize(), periods=300)
    x = 100 + np.cumsum(rng.normal(0, 0.5, len(idx)))
    y = 5 + x + rng.normal(0, 0.5, len(idx)) if cointegrated else 100 + np.cumsum(rng.normal(0, 0.5, len(idx)))
    y[-1] += shock
    for sym, v in (("KO", y), ("PEP", x)):
        frame = pd.DataFrame({"Close": v}, index=idx)
        market_data.write(sym, frame, market_data.BASE / "daily")


def test_pair_buys_cheap_leg_and_short_is_reference_only():
    _write(-2.0)
    found = pod_engines.candidates("statarb")
    assert [(c["symbol"], c["side"], c["ref_only"]) for c in found] == [("KO", "BUY", False), ("PEP", "SHORT", True)]
    assert pod_engines.buys(found) == ["KO"]


@pytest.mark.parametrize("kw", [{"shock": 0.0}, {"shock": -2.0, "cointegrated": False},
                                {"shock": -2.0, "end": pd.Timestamp.now() - pd.Timedelta(days=30)}])
def test_no_signal_when_narrow_unrelated_or_stale(kw):
    _write(**kw)
    assert pod_engines.candidates("statarb") == []


def test_no_data_means_no_candidates():
    assert pod_engines.candidates("statarb") == []
    assert pod_engines.candidates("shield") == []


def test_shield_buys_safe_assets_only(monkeypatch):
    monkeypatch.setattr(cross_asset_data, "vix_ratio",
                        lambda: pd.Series([1.1], index=[pd.Timestamp.now().normalize()]))
    assert pod_engines.buys(pod_engines.candidates("shield")) == ["SGOV", "GLD"]


def test_shield_on_bear_regime_but_not_on_stale_meta():
    save_json(common.DATA / "market_meta.json", {"regime": "BEAR_CRASH"})
    assert pod_engines.buys(pod_engines.candidates("shield")) == ["SGOV", "GLD"]
    assert pod_engines.candidates("shield", time.time() + 10 * 86400) == []


def test_omni_drops_zero_weight_pods():
    _write(-2.0)
    save_json(common.DATA / "market_meta.json", {"regime": "BEAR_CRASH"})
    assert pod_engines.buys(pod_engines.candidates("omni")) == ["KO", "SGOV", "GLD"]
    save_json(common.DATA / "pod_allocation.json", {"weights": {"statarb": 0.3, "shield": 0.0}})
    assert pod_engines.buys(pod_engines.candidates("omni")) == ["KO"]


def test_plan_uses_pod_only_for_statarb_shield_omni():
    _write(-2.0)
    save_json(common.DATA / "pod.json", {"pod": "statarb"})
    out = engine.plan("long", 1)
    assert out["candidates"] == ["KO"] and ["05"] in out["steps"]
    assert "pod_engine.md" in (common.DATA / "engine_plan.md").read_text(encoding="utf-8")
    assert engine.plan("beast", 1)["candidates"] == ["KO"]      # 옛 모드 이름은 결과에 영향 없음
    save_json(common.DATA / "pod.json", {"pod": "macro"})
    out = engine.plan("long", 1)
    assert out["steps"][0] == ["01", "02", "03", "04"]
    assert "engine_long.md" in (common.DATA / "engine_plan.md").read_text(encoding="utf-8")


def test_shield_plan_calls_nobody_without_work():
    save_json(common.DATA / "pod.json", {"pod": "shield"})
    assert engine.plan("long", 1)["steps"] == []


def _verdict(monkeypatch, pod: str, earnings: dict, ticker: str = "KO"):
    import modes
    import risk_calculator
    monkeypatch.setattr(modes, "get_pod", lambda *a, **k: pod)
    monkeypatch.setattr(modes, "load_dynamic", lambda *a, **k: {"symbols": {}, "earnings": {}, "trending": {}})
    order = {"ticker": ticker, "side": "BUY", "qty": 1, "limit_price": 100.0, "stop_price": 95.0,
             "target_price": 112.0, "horizon": "long"}
    state = {"cash_usd": 100_000.0, "positions": {}, "peak_equity": 100_000.0}
    market = {"regime": "BULL_TREND", "prices": {ticker: 100.0}, "earnings": earnings}
    out = risk_calculator.validate_orders({"mode": "long", "orders": [order]}, state, market, mode="long")
    return " | ".join(out["violations"])


def test_statarb_pod_alone_may_buy_pairs_and_needs_earnings_date(monkeypatch):
    later = {"KO": (pd.Timestamp.now() + pd.Timedelta(days=40)).date().isoformat()}
    text = _verdict(monkeypatch, "statarb", later)
    assert "유니버스" not in text and "실적" not in text
    assert "유니버스" not in _verdict(monkeypatch, "macro", later)          # KO 는 단일 유니버스에 있다
    assert "실적일 확인 불가" in _verdict(monkeypatch, "statarb", {})
    soon = {"KO": pd.Timestamp.now().date().isoformat()}
    assert "블랙아웃" in _verdict(monkeypatch, "statarb", soon)
    assert "유니버스 밖" in _verdict(monkeypatch, "statarb", later, ticker="ZZZZ")
