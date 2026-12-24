"""V14-63 Tier A 표와 V14-21 행동·위상 패널: 저장 수치 그대로, 채택 없음, 자료 없음, 캐시."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
from web_api import v12, v14_panels as v14

ROOT = Path(__file__).resolve().parent.parent


def test_tier_a_reads_saved_numbers_and_never_adopts():
    rows = v14.tier_a(ROOT / "docs" / "quant_research")
    assert [(r["id"], r["verdict"]) for r in rows] == [("H0039", "rejected"), ("H0040", "rejected"), ("H0041", "not_adopted")]
    saved = json.loads((ROOT / "docs" / "quant_research" / "rebalance_flow_tier_a.json").read_text())
    assert f"{saved['month_end']['slope']:+.4f}" in rows[2]["stats"][0]
    assert f"{saved['net_of_cost']['net_bps']:+.2f}bps" in rows[2]["stats"][2]


def test_missing_or_broken_results_are_no_data(tmp_path):
    (tmp_path / "behavioral_tier_a.json").write_text("{broken")
    (tmp_path / "credit_lead_tier_a.json").write_text(json.dumps({"hypothesis": "H0040"}))
    assert all(r["verdict"] is None and r["stats"] == [] for r in v14.tier_a(tmp_path))


def test_no_market_data_shows_nothing_invented(tmp_path):
    out = v12.build(tmp_path / "data", lambda p: None)
    assert [r["symbol"] for r in out["behavior"]["symbols"]] == ["SPY", "QQQ"]
    for row in out["behavior"]["symbols"] + out["behavior"]["cot"]:
        assert all(v is None for k, v in row.items() if k not in ("symbol", "market"))


def test_indicators_are_computed_once_and_cached(tmp_path, monkeypatch):
    data, folder = tmp_path / "data", tmp_path / "market_data" / "cross_asset"
    data.mkdir()
    folder.mkdir(parents=True)
    rng = np.random.default_rng(1)
    idx = pd.bdate_range("2023-01-02", periods=600, name="time")
    pd.DataFrame({"close": 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 600))),
                  "volume": rng.integers(1000, 2000, 600)}, index=idx).to_csv(folder / "SPY_.csv.gz")
    monkeypatch.setattr(v14, "TDA_BASELINE", 70)  # 시험 시간만 줄인다
    calls, real = [], v14._symbol_row
    monkeypatch.setattr(v14, "_symbol_row", lambda s, p: calls.append(s) or real(s, p))
    spy = v14.behavior(data)["symbols"][0]
    assert spy["date"] == idx[-1].date().isoformat()
    assert all(spy[k] is not None for k in ("cgo", "max5", "max_pct", "lppls", "tda", "fisher_rao"))
    v14.behavior(data)
    assert calls == ["SPY", "QQQ"]


def test_view_uses_text_only():
    src = (ROOT / "dashboard" / "js" / "views" / "research.js").read_text(encoding="utf-8")
    assert "innerHTML" not in src and "eval(" not in src and "탐색 결과이며 채택 근거가 아닙니다" in src


def test_request_path_does_not_block_on_heavy_calculation(tmp_path, monkeypatch):
    folder = tmp_path / "market_data" / "cross_asset"
    folder.mkdir(parents=True)
    (folder / "SPY_.csv.gz").write_bytes(b"")
    monkeypatch.setattr(v14, "_symbol_row", lambda s, p: {"symbol": s})
    monkeypatch.setattr(v14, "_cot_row", lambda m, lake, today: {"market": m})
    assert v14.behavior(tmp_path / "data", wait=False)["pending"] is True
    v14._worker.join(5)
    assert v14.behavior(tmp_path / "data", wait=False)["pending"] is False
