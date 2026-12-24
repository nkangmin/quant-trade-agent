"""베이시스 캐리 모의 계산: 인과성, 수렴 손익, 비용, 청산."""
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import basis_carry_lab as bc  # noqa: E402


def make(n=60, premium=0.05, spike=None):
    d0 = date(2024, 1, 1)
    expiry = (d0 + timedelta(days=n)).isoformat()
    data = {}
    for i in range(n):
        f = 100 * (1 + premium * (n - i) / n)
        data[(d0 + timedelta(days=i)).isoformat()] = {expiry: (100.0, f, spike if spike and i == 5 else f)}
    return data


def total(r):
    return float(np.prod(1 + r["ret"]) - 1)


def test_earns_basis_minus_costs():
    r = bc.simulate(make(), {}, 0.0, 14)
    free = bc.simulate(make(), {}, 0.0, 14, cost_mult=0.0)
    assert r["entries"] == 1 and r["ret"][0] == 0.0   # 신호일에는 체결하지 않는다
    assert 0 < total(r) < total(free) < 0.05 * 2 / 3


def test_causal():
    data = make(spike=130.0)
    full = bc.simulate(data, {}, 0.0, 14)["ret"]
    cut = dict(list(data.items())[:30])
    assert np.allclose(bc.simulate(cut, {}, 0.0, 14)["ret"][:-1], full[:29])


def test_short_leg_liquidation():
    r = bc.simulate(make(spike=200.0), {}, 0.0, 14)
    assert r["liquidations"] >= 1 and r["ret"].min() < -0.2


def test_no_entry_below_hurdle():
    r = bc.simulate(make(premium=0.001), {}, 0.05, 14)
    assert r["entries"] == 0 and total(r) == 0.0


def test_rolls_to_next_contract_and_rebalances():
    data = make()
    days = sorted(data)
    first = max(data[days[0]])
    second = (date(2024, 1, 1) + timedelta(days=120)).isoformat()
    for d in days:
        data[d][second] = (100.0, 108.0, 108.0)
    for i in range(60, 100):
        d = (date(2024, 1, 1) + timedelta(days=i)).isoformat()
        px = 130.0 if i >= 80 else 100.0   # 현물·선물 동반 상승 → 레버리지 이탈
        data[d] = {second: (px, px * 1.02, px * 1.02)}
    r = bc.simulate(data, {}, 0.0, 14)
    assert r["entries"] == 2 and r["liquidations"] == 0 and first < second
    assert np.abs(r["ret"][80]) < 0.02   # 헤지돼 있어 30% 상승에도 손익은 작다


def test_signal_dropped_after_gap():
    data = make()
    del data[sorted(data)[1]]   # 첫 신호 다음 날 결측 → 오래된 신호로 진입하지 않는다
    r = bc.simulate(data, {}, 0.0, 14)
    assert not r["held"][1] and r["held"][2]


def test_no_rf_on_gap_day_while_holding():
    full = make()
    gap = sorted(full)[10]
    holed = {d: v for d, v in full.items() if d != gap}
    rf = {d: 0.001 for d in full}
    cfg = {"hurdle": -1.0, "min_dte": 14}
    dates, ret, _ = bc.portfolio({"A": holed, "B": full}, rf, cfg)
    alone = bc.portfolio({"A": holed}, rf, cfg)[1]
    assert dates[10] == gap and alone[9] == bc.simulate(holed, rf, -1.0, 14)["ret"][9]
    _, both_b, _ = bc.portfolio({"B": full}, rf, cfg)
    # A 는 결측일에 0, B 는 정상 손익 → 합산 수익은 B 단독의 약 절반
    assert abs(ret[10] - both_b[10] / 2) < 1e-4


def test_rf_on_gap_day_when_flat_and_after_data_ends():
    full = make()
    days = sorted(full)
    rf = {d: 0.001 for d in full}
    holed = {d: v for d, v in full.items() if d != days[10]}
    flat = bc.portfolio({"A": holed, "B": full}, rf, {"hurdle": 99.0, "min_dte": 14})[1]
    assert np.isclose(flat[10], 0.001)
    short = {d: full[d] for d in days[:20]}   # 보유 중에 자료가 끝난 종목
    cfg = {"hurdle": -1.0, "min_dte": 14}
    both = bc.portfolio({"A": short, "B": full}, rf, cfg)[1]
    a = np.cumprod(1 + bc.portfolio({"A": short}, rf, cfg)[1])[-1] * 1.001 ** np.arange(0, len(days) - 19)
    b = np.cumprod(1 + bc.simulate(full, rf, -1.0, 14)["ret"])[19:]
    assert np.allclose(both[20:], (a[1:] + b[1:]) / (a[:-1] + b[:-1]) - 1)


def test_closes_position_when_expiry_rows_missing():
    data = make()
    days = sorted(data)
    later = (date(2024, 1, 1) + timedelta(days=200)).isoformat()
    for d in days[:-1]:
        data[d][later] = (100.0, 100.0, 100.0)
    del data[days[-1]]   # 만기 전날 행 결측
    for i in range(60, 63):
        data[(date(2024, 1, 1) + timedelta(days=i)).isoformat()] = {later: (100.0, 100.0, 100.0)}
    assert not bc.simulate(data, {}, 0.0, 14)["held"][-1]
