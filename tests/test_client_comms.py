from datetime import datetime, timezone

import pytest

import client_comms as cc


def test_header_and_formatters():
    text = cc.header("점검", paper=True, pod="shield",
                     now=datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc))
    assert text.splitlines() == ["QUANT TRADE AGENT | 점검", cc.DIVIDER,
                                 "기준시각 2026-12-18 09:00 KST · 모의 운용 · shield"]
    assert cc.money(-1234.5) == "-$1,234.50"
    assert cc.money(3, signed=True) == "+$3.00"
    assert cc.money(-0.001) == "$0.00"
    assert cc.pct(2.5) == "+2.50%"
    assert cc.pct(-0.001) == "0.00%"
    assert cc.money(None) == cc.pct(None) == "자료 없음"
    assert cc.section("가", "나", None, "") == "■ 가\n▸ 나"
    with pytest.raises(ValueError):
        cc.status_tag("대박")
