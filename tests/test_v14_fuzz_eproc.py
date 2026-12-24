"""V14-73/74/56: 이벤트 백테스터 분수 비중 퍼즈, TLH 전수 대조, IC e-process."""
import itertools
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import behavioral_ic_report as ic  # noqa: E402
import event_backtester as eb  # noqa: E402
import tax_fx_engine as tax  # noqa: E402


@pytest.mark.parametrize("seed", range(40))
def test_fractional_weights_never_borrow(seed):
    rng = np.random.default_rng(seed)
    n, bps = 200, float(rng.choice([0, 10, 200]))
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.05, n)))
    open_ = close * np.exp(rng.normal(0, 0.08, n))
    bars = pd.DataFrame({"open": open_, "close": close,
                         "high": np.maximum(open_, close) * 1.02,
                         "low": np.minimum(open_, close) * np.exp(-rng.exponential(0.03, n))},
                        index=pd.date_range("2020-01-01", periods=n))
    w = rng.choice([0.0, 0.01, 0.3, 0.999, 1.0], n)
    res = eb.run(bars, w, stop_pct=0.07 if seed % 2 else None, one_way_bps=bps)
    cash, shares = 1.0, 0.0
    for t in res["trades"]:
        cash -= t["qty"] * t["price"] + abs(t["qty"]) * t["price"] * bps / 1e4
        shares += t["qty"]
        assert cash >= -1e-9 and shares >= -1e-9
    assert res["weights"].between(-1e-9, 1 + 1e-9).all()
    assert res["equity"].iloc[-1] == pytest.approx(cash + shares * close[-1] * (1 - bps / 1e4), rel=1e-9)


@pytest.mark.parametrize("seed", range(40))
def test_harvest_matches_exhaustive_prefixes(seed):
    rng = np.random.default_rng(seed)
    free = {"commission_rate": 0, "sec_fee_rate": 0, "taf_per_share": 0, "slippage_rate": 0}
    trade = lambda s, side, q, px, day: {"symbol": s, "side": side, "qty": q, "price": px,
                                         "fx": 1000, "settle_date": day}
    trades = [trade("WIN", "BUY", 1000, 100, "2026-01-02"),
              trade("WIN", "SELL", 1000, int(rng.integers(101, 200)), "2026-02-02")]
    symbols, prices = ["AAA", "BBB", "CCC"], {}
    for s in symbols:
        prices[s] = int(rng.integers(50, 150))
        for d in range(int(rng.integers(1, 4))):
            trades.append(trade(s, "BUY", int(rng.integers(1, 200)), int(rng.integers(50, 250)), f"2026-03-0{d + 1}"))
    res = tax.process_trades(trades, "fifo", fee_rates=free)
    base = tax.annual_summary(res, 2026)["gain_krw"]
    options = []
    for s in symbols:
        cum = [0]
        for lot in res["open_lots"][s]:
            cum.append(cum[-1] + lot["qty"] * prices[s] * 1000 - lot["cost_krw"])
        options.append(cum)
    best = min(tax.capital_gains_tax(base + sum(c)) for c in itertools.product(*options))
    out = tax.harvest_suggestions(res, 2026, prices, 1000, fee_rates=free)
    assert out["tax_after_krw"] == best


def test_ic_e_process_rejects_only_real_signal():
    rng = np.random.default_rng(0)
    rows = []
    for d in range(120):
        x = rng.normal(size=(60, 5))
        x[:, 4] = x[:, 2] + rng.normal(0, 1, 60)  # fwd 는 high52 에만 의존
        rows.append(pd.DataFrame(x, columns=["cgo", "mom", "high52", "max5", "fwd"]).assign(date=d))
    out = ic.ic_panel(pd.concat(rows))
    assert out["high52"]["e_reject"] and not out["max5"]["e_reject"]
