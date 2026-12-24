import pandas as pd

import h0041_confirm as hc


def test_bond_return_sign_carry_and_causality():
    idx = pd.to_datetime(["2000-01-03", "2000-01-04", "2000-01-05"])
    y = pd.Series([6.0, 6.0, 7.0], index=idx)
    r = hc.bond_returns(y)
    assert abs(r.iloc[0] - 0.06 / 365) < 1e-12  # 금리 불변이면 캐리만
    assert -0.08 < r.iloc[1] < -0.065  # +100bp, 듀레이션 약 7.4
    assert hc.bond_returns(y.iloc[:2]).iloc[0] == r.iloc[0]


def test_join_keeps_returns_on_one_sided_holiday():
    d = pd.to_datetime(["2000-10-06", "2000-10-09", "2000-10-10"])
    stock = pd.Series([0.01, 0.02, 0.03], index=d)
    bond = pd.Series([0.001, 0.002], index=d[[0, 2]])  # 10-09 채권 휴장
    px = hc.join_prices(stock, bond)
    assert abs(px["SPY"].iloc[1] / px["SPY"].iloc[0] - 1.02 * 1.03) < 1e-12
