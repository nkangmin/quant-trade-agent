"""V14-69/70/71 차분 시험: 구현과 별개로 계산한 기준값에 대조한다(오프라인)."""
import sys
from collections import deque
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy import stats

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import event_backtester as eb  # noqa: E402
import tax_fx_engine as tax  # noqa: E402
from quant_core import dependence_copula as dc  # noqa: E402


# ── V14-71 세금 ──────────────────────────────────────────────
@pytest.mark.parametrize("gain,expected", [
    (-1_000_000, 0), (2_500_000, 0), (2_500_004, 0), (2_500_005, 1), (10_000_000, 1_650_000)])
def test_tax_deduction_by_hand(gain, expected):
    assert tax.capital_gains_tax(gain) == expected


def _random_trades(rng):
    held, trades = 0, []
    for day in range(1, 26):
        sell = held > 0 and rng.random() < 0.45
        qty = int(rng.integers(1, held + 1 if sell else 20))
        held += -qty if sell else qty
        trades.append({"symbol": "X", "side": "SELL" if sell else "BUY", "qty": qty,
                       "price": int(rng.integers(50, 150)), "fx": int(rng.integers(1100, 1500)),
                       "settle_date": f"2026-01-{day:02d}", "fee_usd": 0})
    return trades


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize("method", ["fifo", "average"])
def test_lots_match_share_by_share_reference(seed, method):
    trades = _random_trades(np.random.default_rng(seed))
    shares, total, count, gains = deque(), 0.0, 0, []  # 주 단위 원화 원가
    for t in trades:
        unit = t["price"] * t["fx"]
        if t["side"] == "BUY":
            shares.extend([unit] * t["qty"])
            total, count = total + unit * t["qty"], count + t["qty"]
            continue
        if method == "fifo":
            cost = sum(shares.popleft() for _ in range(t["qty"]))
        else:
            cost = total / count * t["qty"]
        total, count = total - cost, count - t["qty"]
        gains.append(unit * t["qty"] - cost)
    result = tax.process_trades(trades, method)
    assert [float(r["gain_krw"]) for r in result["realized"]] == pytest.approx(gains, abs=0.05)
    for r in result["realized"]:
        assert r["price_effect_krw"] + r["fx_effect_krw"] == r["gain_krw"]
    assert float(sum((l["cost_krw"] for l in result["open_lots"].get("X", [])), Decimal(0))) \
        == pytest.approx(total, abs=0.05)


# ── V14-70 갭 관통 손절 퍼즈 ────────────────────────────────
def _closed_form(bars, want, stop_pct, r):
    """비중이 0/1 뿐일 때의 기준값: 현금<->전량보유 두 상태만 추적한다."""
    cash, shares, stop, locked, equity, gaps = 1.0, 0.0, 0.0, False, [], 0
    for i, (o, _, low, c) in enumerate(bars):
        w = want[i - 1] if i else 0
        locked = locked and w == 1
        if shares and o <= stop:
            cash, shares, locked, gaps = shares * o * (1 - r), 0.0, w == 1, gaps + 1
        elif not locked:
            if w and not shares:
                shares, cash, stop = cash / (o * (1 + r)), 0.0, o * (1 - stop_pct)
            elif not w and shares:
                cash, shares = shares * o * (1 - r), 0.0
        if shares and low <= stop:
            cash, shares, locked = shares * stop * (1 - r), 0.0, True
        equity.append(cash + shares * c)
    equity[-1] -= shares * bars[-1][3] * r  # 잔여 보유분 청산 비용
    return equity, gaps


def test_fuzz_gap_stop_matches_closed_form():
    total_gaps = 0
    for seed in range(200):
        rng = np.random.default_rng(seed)
        n = 60
        close = 100 * np.exp(np.cumsum(rng.standard_t(3, n) * 0.02))
        opening = np.concatenate(([100.0], close[:-1])) * np.exp(rng.standard_t(3, n) * 0.02)  # 갭
        high = np.maximum(opening, close) * (1 + rng.random(n) * 0.02)
        low = np.minimum(opening, close) * (1 - rng.random(n) * 0.02)
        px = np.column_stack([opening, high, low, close])
        want = (rng.random(n) < 0.8).astype(float)
        stop_pct, bps = float(rng.uniform(0.02, 0.1)), float(rng.uniform(0, 50))
        bars = pd.DataFrame(px, columns=["open", "high", "low", "close"],
                            index=pd.date_range("2020-01-01", periods=n))
        got = eb.run(bars, want, stop_pct, bps)
        expected, gaps = _closed_form(px, want, stop_pct, bps / 1e4)
        total_gaps += gaps
        assert got["equity"].to_numpy() == pytest.approx(expected, rel=1e-9), seed
        assert sum(t["reason"] == "stop_gap" for t in got["trades"]) == gaps, seed
    assert total_gaps > 50  # 갭 관통 경로가 실제로 시험됐는지


# ── V14-69 꼬리 의존 해석해 대조 ────────────────────────────
def test_clayton_sample_recovers_analytic_tail():
    rng = np.random.default_rng(1)
    theta, u, w = 2.0, rng.random(20000), rng.random(20000)
    v = ((w ** (-theta / (1 + theta)) - 1) * u ** -theta + 1) ** (-1 / theta)
    truth = 2 ** (-1 / theta)
    fit = dc.clayton_lower_tail(u, v)
    assert fit["theta"] == pytest.approx(theta, rel=0.05)
    assert fit["lambda_L"] == pytest.approx(truth, abs=0.015)
    assert dc.empirical_lower_tail(u, v, q=0.02) == pytest.approx(truth, abs=0.07)


def test_student_t_sample_recovers_analytic_tail():
    rng = np.random.default_rng(2)
    rho, nu, n = 0.5, 4, 20000
    z = rng.multivariate_normal([0, 0], [[1, rho], [rho, 1]], n)
    x, y = (z / np.sqrt(rng.chisquare(nu, n) / nu)[:, None]).T
    truth = 2 * stats.t.cdf(-np.sqrt((nu + 1) * (1 - rho) / (1 + rho)), nu + 1)
    fit = dc.student_t_lower_tail(x, y)
    assert fit["rho"] == pytest.approx(rho, abs=0.02)
    assert fit["nu"] in (3, 4, 5)
    assert fit["lambda_L"] == pytest.approx(truth, abs=0.04)
