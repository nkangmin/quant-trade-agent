"""실적 블랙아웃은 거래일로 센다: 휴장일이 끼면 달력 평일 수보다 일찍 막아야 한다."""
from datetime import date

from risk_calculator import is_earnings_blackout


def test_holiday_is_not_a_trading_day():
    # 2026-12-25(금) 휴장: 12-23 → 12-28 실적은 거래일로 D-2
    assert is_earnings_blackout("2026-12-28", date(2026, 12, 23))
    assert not is_earnings_blackout("2026-12-28", date(2026, 12, 22))
