import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import event_backtester as eb  # noqa: E402


def make(rows):
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"],
                        index=pd.bdate_range("2024-01-01", periods=len(rows)), dtype=float)


def random_bars(n=300, seed=1):
    rng = np.random.default_rng(seed)
    c = 100 * np.cumprod(1 + rng.normal(0, 0.02, n))
    o = np.concatenate(([100.0], c[:-1])) * (1 + rng.normal(0, 0.01, n))
    d = make(np.column_stack([o, np.maximum(o, c) * 1.01, np.minimum(o, c) * 0.99, c]))
    return d, rng.choice([0.0, 0.3, 0.7, 0.9], n)   # 1.0 은 현금 상한이 걸려 기준선과 다르다


def baseline(bars, target, bps):
    """수익률 공간의 목표비중 기준선 (현금·주식 수를 쓰지 않음)."""
    o, c = bars["open"].to_numpy(), bars["close"].to_numpy()
    held = np.concatenate(([0.0], target[:-1]))
    prev_w = np.concatenate(([0.0], held[:-1]))
    gap = np.concatenate(([1.0], o[1:] / o[:-1]))
    turn, cost = 0.0, np.empty(len(o))
    for i in range(len(o)):
        drift = prev_w[i] * gap[i] / (1 + prev_w[i] * (gap[i] - 1) - turn * bps / 1e4)
        turn = abs(held[i] - drift)
        cost[i] = turn * bps / 1e4
    # 시가 비용 전 자본 E: E[t+1] = E[t] * (1 - cost[t] + held[t] * (o[t+1]/o[t] - 1))
    open_eq = np.cumprod(np.concatenate(([1.0], 1 - cost[:-1] + held[:-1] * (gap[1:] - 1))))
    eq = open_eq * (1 - cost + held * (c / o - 1))
    eq[-1] -= open_eq[-1] * held[-1] * c[-1] / o[-1] * bps / 1e4  # 잔여 보유분 청산 비용
    return eq


@pytest.mark.parametrize("bps", [0.0, 15.0])
def test_no_stop_matches_vector_baseline(bps):
    bars, w = random_bars()
    np.testing.assert_allclose(eb.run(bars, w, one_way_bps=bps)["equity"], baseline(bars, w, bps), rtol=1e-9, atol=0)


def test_unreachable_stop_equals_no_stop():
    bars, w = random_bars()
    np.testing.assert_allclose(eb.run(bars, w, stop_pct=0.99)["equity"], eb.run(bars, w)["equity"], rtol=1e-9)


def test_gap_through_stop_fills_at_open():
    bars = make([[100, 100, 100, 100], [100, 101, 99, 100], [80, 85, 78, 82], [90, 90, 90, 90]])
    r = eb.run(bars, np.ones(4), stop_pct=0.1, one_way_bps=10)
    # 빌리지 않으므로 1/100.1주 매수(현금 0). 갭 80 청산에 비용. 이후 재진입 없음
    assert [(t["reason"], t["price"]) for t in r["trades"]] == [("target", 100.0), ("stop_gap", 80.0)]
    np.testing.assert_allclose(r["equity"], [1.0, 1 / 1.001, 80 * 0.999 / 100.1, 80 * 0.999 / 100.1], rtol=1e-12)


def test_intraday_stop_fills_at_stop_and_rearms_after_flat():
    bars = make([[100, 100, 100, 100], [100, 101, 85, 95], [95, 96, 94, 95], [95, 96, 94, 95], [95, 96, 94, 95]])
    r = eb.run(bars, [1, 1, 0, 1, 1], stop_pct=0.1, one_way_bps=0)
    assert [(t["reason"], t["price"]) for t in r["trades"]] == [("target", 100.0), ("stop", 90.0), ("target", 95.0)]
    assert r["trades"][2]["date"] == bars.index[4]
    np.testing.assert_allclose(r["equity"], [1.0, 0.9, 0.9, 0.9, 0.9])


@pytest.mark.parametrize("t", [1, 2, 57, 200])
def test_causality(t):
    bars, w = random_bars()
    full = eb.run(bars, w, stop_pct=0.05)
    cut = eb.run(bars.iloc[:t], w[:t], stop_pct=0.05)["equity"]
    np.testing.assert_array_equal(cut.iloc[:-1], full["equity"].iloc[:t - 1])
    # 잘린 구간의 마지막 값만 잔여 보유분 청산 비용만큼 작다
    exit_factor = 1 - full["weights"].iloc[t - 1] * eb.HARSH_ONE_WAY_BPS / 1e4
    np.testing.assert_allclose(cut.iloc[-1], full["equity"].iloc[t - 1] * exit_factor, rtol=1e-12)


@pytest.mark.parametrize("bad", [[2, 0], [-1, 0], [np.nan, 0], [1]])
def test_rejects_bad_target(bad):
    with pytest.raises(ValueError):
        eb.run(make([[1, 1, 1, 1]] * 2), bad)


def test_open_position_at_end_pays_exit_cost():
    bars = make([[100, 100, 100, 100], [100, 110, 100, 110]])
    r = eb.run(bars, [1, 1], one_way_bps=10)
    qty = 1 / 100.1
    np.testing.assert_allclose(r["equity"], [1.0, qty * 110 * 0.999], rtol=1e-12)
    np.testing.assert_allclose(r["returns"].iloc[-1], qty * 110 * 0.999 - 1, rtol=1e-12)
    assert len(r["trades"]) == 1
