import ast
import math
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import funding_data as fd  # noqa: E402
import structural_arb_lab as lab  # noqa: E402


def market(n=200, funding=0.0003, seed=1):
    rng = np.random.default_rng(seed)
    spot = 100 * np.exp(np.cumsum(rng.normal(0, 0.03, n)))
    perp = spot * (1 + rng.normal(0, 0.001, n))
    f = np.full(n, funding) + rng.normal(0, 0.0004, n)
    return {"spot": spot, "perp": perp, "high": perp * 1.02, "f00": f / 3, "frest": 2 * f / 3}


def flat(n=30, f=0.001):
    one = np.full(n, 100.0)
    return {"spot": one.copy(), "perp": one.copy(), "high": one.copy(), "f00": np.full(n, f / 3), "frest": np.full(n, 2 * f / 3)}


@pytest.mark.parametrize("cut", [1, 5, 40, 123])
def test_strictly_causal(cut):
    x = market()
    full = lab.simulate(x, 7, 0.05)
    part = lab.simulate({k: v[:cut] for k, v in x.items()}, 7, 0.05)
    assert np.array_equal(part["ret"], full["ret"][:cut])
    assert np.array_equal(part["held"], full["held"][:cut])


def test_position_ignores_same_day_funding():
    x = market()
    base = lab.simulate(x, 7, 0.05)["held"]
    y = {k: v.copy() for k, v in x.items()}
    y["f00"][100], y["frest"][100] = -1e-3, -1e-3
    assert np.array_equal(lab.simulate(y, 7, 0.05)["held"][:101], base[:101])


def test_entry_fees_and_funding_accrual():
    x = flat()
    r = lab.simulate(x, 3, 0.05)
    notional = 2 / 3
    fee = notional * (0.0010 + 0.0002 + 0.0005 + 0.0002)
    assert r["ret"][3] == pytest.approx(-fee + (2 * 0.001 / 3) * (notional / 100) * 100)  # 진입일은 00시분 제외
    assert r["ret"][4] > 0
    assert lab.simulate(x, 3, 0.05, cost_mult=2)["ret"][3] == pytest.approx(r["ret"][3] - fee)


def test_forced_exit_on_funding_reversal():
    x = flat()
    x["f00"][10:], x["frest"][10:] = -0.002, -0.002
    r = lab.simulate(x, 3, 0.05)
    assert r["held"][10] and not r["held"][11:].any()
    assert r["ret"][11] < 0  # 청산 비용
    assert np.all(r["ret"][12:] == 0)


def test_perp_liquidation_loses_margin():
    x = flat()
    x["high"][10] = 200.0
    r = lab.simulate(x, 3, 0.05)
    assert r["liquidations"] == 1
    assert r["ret"][10] == pytest.approx(-1 / 3, abs=0.02)


def test_basis_is_marked():
    x = flat()
    x["perp"][10] = 101.0
    x["high"] = np.maximum(x["high"], x["perp"])
    r = lab.simulate(x, 3, 0.05)
    assert r["ret"][10] < 0 < r["ret"][11]


def test_idle_capital_earns_rf_deployed_does_not():
    x, rf = flat(), np.full(30, 0.0001)
    x["f00"][10:], x["frest"][10:] = -0.002, -0.002
    base, r = lab.simulate(x, 3, 0.05), lab.simulate(x, 3, 0.05, rf=rf)
    assert r["ret"][~r["held"]] - rf[~r["held"]] == pytest.approx(
        base["ret"][~r["held"]], abs=1e-6)  # 쉬는 날 초과 = 거래비용뿐
    assert np.all(r["ret"][12:] == pytest.approx(0.0001))
    assert r["ret"][4:11] == pytest.approx(base["ret"][4:11])


def test_date_gap_is_held_through_then_closed_after_it():
    days = [date.fromordinal(date(2024, 1, 1).toordinal() + i + (3 if i >= 10 else 0)).isoformat() for i in range(30)]
    x = {**flat(), "dates": days}
    x["spot"][10:], x["perp"][10:], x["high"][10:] = 110.0, 110.0, 110.0  # 빈 구간 동안의 상승
    r = lab.simulate(x, 3, 0.05)
    assert r["liquidations"] == 0
    assert r["held"][9] and r["held"][10] and r["held"][11]
    assert r["ret"][10] < 0  # 빈 구간 뒤 청산 비용
    assert r["ret"][9] == pytest.approx(lab.simulate(flat(), 3, 0.05)["ret"][9])


def test_date_gap_is_prefix_causal():
    days = [date.fromordinal(date(2024, 1, 1).toordinal() + i + (3 if i >= 10 else 0)).isoformat() for i in range(30)]
    x = {**flat(), "dates": days}
    full = lab.simulate(x, 3, 0.05)
    for k in (9, 10, 11):
        cut = lab.simulate({key: v[:k] for key, v in x.items()}, 3, 0.05)
        assert cut["ret"] == pytest.approx(full["ret"][:k])
        assert list(cut["held"]) == list(full["held"][:k])


def test_evalue_bound_covers_worst_model_day():
    x = flat()
    x["spot"][10], x["perp"][10], x["high"][10] = 1e-9, 1000.0, 1000.0  # 현물 전멸 + 선물 청산
    r = lab.simulate(x, 3, 0.05)["ret"]
    assert -1.0 <= r.min() < -0.99
    lab.anytime_valid.e_process(r - lab.RF_ANN_CAP / lab.ANN, bound=lab.EBOUND)


def test_rf_uses_prior_quote_only():
    rf = lab.rf_daily(["2024-01-02", "2024-01-03"], ["2024-01-01", "2024-01-02"], np.array([3.65, 7.3]))
    assert rf == pytest.approx([0.0001, 0.0002])


def test_parity_and_box_recover_rate():
    asof, expiry, r, spot = date(2026, 1, 1), "2027-01-01", 0.04, 100.0
    rows = []
    for k in range(95, 106):
        c = 10.0
        p = c - (spot - k * math.exp(-r))
        for kind, mid in (("call", c), ("put", p)):
            rows.append({"expiry": expiry, "kind": kind, "strike": float(k), "bid": mid - 0.01, "ask": mid + 0.01})
    out = lab.parity_rate(rows, asof, expiry)
    assert out["mid_parity_rate"] == pytest.approx(r)
    assert out["box_lend_rate_executable"] < r < out["box_borrow_rate_executable"]


def test_grinold_kahn():
    a = lab.grinold_kahn_frontier(0.05, 100, 10, 10, 0.2, tc=0.5)
    assert a["ir_gross"] == pytest.approx(0.25)
    assert a["alpha_net"] == pytest.approx(0.05 - 0.01)
    assert a["breakeven_ic"] == pytest.approx(0.01)
    assert 0 < a["safe_leverage"] <= 0.028 / (3 * 0.2 / math.sqrt(252)) + 1e-12
    assert lab.grinold_kahn_frontier(0.001, 10, 50, 50, 0.2)["safe_leverage"] == 0
    with pytest.raises(ValueError):
        lab.grinold_kahn_frontier(0.05, 0, 1, 1, 0.2)


def test_verdict_and_tail():
    assert lab.verdict({"a": True, "b": True}) == "RESEARCH_ONLY"
    assert lab.verdict({"a": True, "b": False}) == "REJECTED"
    assert lab.verdict({}) == "REJECTED"
    assert lab.tail_scenarios(0.05)["exchange_failure_recovery_0"]["breaches_3pct_daily"]


def test_collector_buckets_and_microseconds():
    day = 1704067200000  # 2024-01-01T00:00Z
    funding = [[str(day + 8), "8", "0.1"], [str(day + 8 * 3600000), "8", "0.2"]]
    spot = [[str(day * 1000), "1", "2", "0.5", "1.5"]]
    perp = [[str(day), "1", "3", "0.5", "1.6"]]
    row = fd.combine(funding, spot, perp)[0]
    assert (row["date"], row["funding_00"], row["funding_rest"], row["funding_n"]) == ("2024-01-01", 0.1, 0.2, 2)
    assert (row["spot_close"], row["perp_close"], row["perp_high"]) == (1.5, 1.6, 3.0)


def test_no_broker_or_execution_imports():
    banned = ("broker", "execute", "toss", "safety", "order")
    for name in ("structural_arb_lab.py", "funding_data.py"):
        for node in ast.walk(ast.parse((SCRIPTS / name).read_text(encoding="utf-8"))):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                mods = [a.name for a in node.names] + [getattr(node, "module", None) or ""]
                assert not any(b in m for m in mods for b in banned), mods


def test_portfolio_does_not_rebalance_between_sleeves_for_free(monkeypatch):
    rets = {"A": [0.5, 0.0], "B": [0.0, 0.1]}
    monkeypatch.setattr(lab, "simulate", lambda x, *a, **k: {"ret": np.array(rets[x["n"]]), "entries": 0,
                        "liquidations": 0, "rebalances": 0, "held": np.zeros(2), "open": False})
    data = {n: {"n": n, "dates": ["2024-01-01", "2024-01-02"]} for n in rets}
    _, r, _ = lab.portfolio(data, {"window": 3, "threshold": 0.05})
    assert r[1] == pytest.approx(0.1 * 1.0 / 2.5)


def test_open_sleeve_earns_no_rf_on_its_missing_days():
    days = [date.fromordinal(date(2024, 1, 1).toordinal() + i).isoformat() for i in range(30)]
    other = {**flat(), "dates": days}
    keep = [i for i in range(30) if i not in (10, 11)]
    gappy = {k: np.asarray(v)[keep] for k, v in other.items() if k != "dates"}
    gappy["dates"] = [days[i] for i in keep]
    irx = (["2023-12-01"], np.array([5.0]))
    cfg = {"window": 3, "threshold": 0.05}
    _, both, _ = lab.portfolio({"BTCUSDT": other, "ETHUSDT": gappy}, cfg, irx)
    _, alone, _ = lab.portfolio({"BTCUSDT": other}, cfg, irx)
    assert both[10] == pytest.approx(alone[10] / 2, rel=0.05)
