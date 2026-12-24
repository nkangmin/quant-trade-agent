"""safety.py 의 NYSE 휴장·조기폐장 표를 거래소 규칙으로 다시 계산해 대조한다. 읽기 전용.

임시 휴장(국장 추모일 등)은 규칙으로 알 수 없으므로 거래소 공지를 따로 봐야 한다.
사용: python scripts/nyse_calendar_check.py
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from safety import NY, NYSE_EARLY_CLOSE, NYSE_HOLIDAYS  # noqa: E402


def easter(y: int) -> date:
    a, (b, c) = y % 19, divmod(y, 100)
    d, e = divmod(b, 4)
    h = (19 * a + b - d - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    i, k = divmod(c, 4)
    wd = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * wd) // 451
    month, day = divmod(h + wd - 7 * m + 114, 31)
    return date(y, month, day + 1)


def _nth(y: int, month: int, weekday: int, n: int) -> date:
    first = date(y, month, 1)
    return first + timedelta((weekday - first.weekday()) % 7 + 7 * (n - 1))


def holidays(y: int) -> set[str]:
    def observed(d: date) -> date:
        return d + timedelta({5: -1, 6: 1}.get(d.weekday(), 0))

    memorial = date(y, 5, 31) - timedelta(date(y, 5, 31).weekday())
    days = {_nth(y, 1, 0, 3), _nth(y, 2, 0, 3), easter(y) - timedelta(2), memorial,
            _nth(y, 9, 0, 1), _nth(y, 11, 3, 4)}
    days |= {observed(date(y, 6, 19)), observed(date(y, 7, 4)), observed(date(y, 12, 25))}
    new_year = date(y, 1, 1)
    if new_year.weekday() != 5:  # 1월 1일이 토요일이면 전년 금요일은 쉬지 않는다
        days.add(observed(new_year))
    return {d.isoformat() for d in days}


def early_closes(y: int) -> set[str]:
    days = {_nth(y, 11, 3, 4) + timedelta(1)}
    if date(y, 7, 4).weekday() in (1, 2, 3, 4):
        days.add(date(y, 7, 3))
    days.add(date(y, 12, 24))
    closed = holidays(y)
    return {d.isoformat() for d in days if d.weekday() < 5 and d.isoformat() not in closed}


def check() -> list[str]:
    problems = []
    if NY is None:
        return ["America/New_York 시간대를 불러오지 못함"]
    for label, table, rule in (("휴장", NYSE_HOLIDAYS, holidays), ("조기폐장", NYSE_EARLY_CLOSE, early_closes)):
        for y, have in sorted(table.items()):
            want = rule(y)
            if set(have) != want:
                problems.append(f"{y} {label}: 누락 {sorted(want - set(have))} 초과 {sorted(set(have) - want)}")
    for y in sorted(NYSE_HOLIDAYS):  # 서머타임: 3월 둘째 일요일 ~ 11월 첫째 일요일
        for d, hours in ((_nth(y, 3, 6, 2), -4), (_nth(y, 11, 6, 1), -5)):
            off = datetime(d.year, d.month, d.day, 12, tzinfo=NY).utcoffset()
            if off != timedelta(hours=hours):
                problems.append(f"{d} 서머타임 전환 불일치: {off}")
    this = date.today().year
    for y in (this, this + 1):
        if y not in NYSE_HOLIDAYS:
            problems.append(f"{y} 휴장 표 없음 (그 해에는 주문이 거부된다)")
    return problems


if __name__ == "__main__":
    found = check()
    print("\n".join(found) or "NYSE 달력 일치")
    sys.exit(1 if found else 0)
