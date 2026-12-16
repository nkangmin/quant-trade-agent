"""screener 의 가격·거래대금 하한은 modes.MODES 가 원본이다."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import modes  # noqa: E402
import screener  # noqa: E402


def test_floors_come_from_modes():
    for m in screener.TOP_N:
        assert screener.MIN_PRICE[m] == modes.MODES[m]["min_price"]
        assert screener.MIN_DOLLAR_VOL[m] == modes.MODES[m]["min_dollar_volume"]


def test_floor_boundary_is_inclusive():
    for m in screener.TOP_N:
        price, vol = screener.MIN_PRICE[m], screener.MIN_DOLLAR_VOL[m]
        table = {"OK": {"price": price, "dollar_vol": vol},
                 "CHEAP": {"price": price - 0.01, "dollar_vol": vol},
                 "THIN": {"price": price, "dollar_vol": vol - 1}}
        assert screener.pick_trending(m, list(table), table, []) == ["OK"]
