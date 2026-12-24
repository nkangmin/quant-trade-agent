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
