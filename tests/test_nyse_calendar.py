import nyse_calendar_check as cal


def test_rules_match_known_dates():
    assert cal.easter(2026).isoformat() == "2026-04-05"
    assert "2027-07-05" in cal.holidays(2027)          # 7/4 일요일
    assert "2027-12-31" not in cal.holidays(2027)      # 2028-01-01 토요일
    assert "2027-12-24" in cal.holidays(2027)          # 성탄절 토요일
    assert cal.early_closes(2026) == {"2026-11-27", "2026-12-24"}


def test_safety_tables_match_rules():
    assert cal.check() == []
