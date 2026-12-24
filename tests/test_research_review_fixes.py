import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import alpha_combiner as ac  # noqa: E402
import structural_arb_lab as lab  # noqa: E402


def test_cash_weight_earns_cash_return():
    out = ac.simulate(np.zeros((4, 1)), np.zeros((4, 1)), bps=0, overlay=False, cash=np.full(4, 0.001))
    assert out["net"][1:] == pytest.approx(np.full(3, 0.001))


def test_rf_before_first_quote_is_zero():
    assert lab.rf_daily(["2023-12-01"], ["2024-01-01"], np.array([5.0]))[0] == 0.0


def run(monkeypatch, sleeves):
    monkeypatch.setattr(lab, "simulate", lambda x, *a, **k: {"ret": np.array(x["r"]), "held": np.array(x["h"]), "open": bool(x["h"][-1]),
                        "entries": 0, "liquidations": 0, "rebalances": 0})
    return lab.portfolio(sleeves, {"window": 3, "threshold": 0.05})[1]


def days(*n):
    return [f"2024-01-0{i}" for i in n]


def test_missing_day_keeps_sleeve_capital_in_portfolio(monkeypatch):
    r = run(monkeypatch, {"A": {"dates": days(1, 2, 3), "r": [0, 0.1, 0], "h": [0, 0, 0]},
                          "B": {"dates": days(1, 3), "r": [0, 0], "h": [0, 0]}})
    assert r[1] == pytest.approx(0.05)


def test_late_listing_and_early_end_pay_costs(monkeypatch):
    r = run(monkeypatch, {"A": {"dates": days(1, 2), "r": [0, 0], "h": [1, 1]},
                          "B": {"dates": days(2, 3), "r": [0, 0], "h": [0, 0]}})
    assert r[1] < 0 and r[2] == 0


def test_idle_missing_day_earns_rf(monkeypatch):
    monkeypatch.setattr(lab, "simulate", lambda x, *a, **k: {"ret": np.array(x["r"]), "held": np.zeros(len(x["r"])),
                        "open": False, "entries": 0, "liquidations": 0, "rebalances": 0})
    data = {"A": {"dates": days(1, 2, 3), "r": [0, 0, 0]}, "B": {"dates": days(1, 3), "r": [0, 0]}}
    irx = (["2023-12-01"], np.array([36.5]))
    assert lab.portfolio(data, {"window": 3, "threshold": 0.05}, irx=irx)[1][1] == pytest.approx(0.001 / 2)
