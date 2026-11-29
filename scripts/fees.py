"""모의 체결에 붙이는 거래 비용. 실제 요율은 바뀔 수 있으니 data/fees.json 으로 덮어쓴다.

기본 가정: 위탁수수료 0.1%(매수·매도), 매도 시 SEC 수수료 0.00278% 와 FINRA TAF 주당 $0.000166, 체결 미끄러짐 0.05%(과거 재현에서만).
환전 비용과 해외주식 양도소득세(연간 정산)는 계산하지 않는다.
"""
from __future__ import annotations

import common

DEFAULTS = {"commission_rate": 0.001, "sec_fee_rate": 0.0000278, "taf_per_share": 0.000166, "slippage_rate": 0.0005}


def rates() -> dict:
    j = common.load_json(common.DATA / "fees.json", {}) or {}
    out = {}
    for k, v in DEFAULTS.items():
        try:
            out[k] = max(0.0, min(float(j.get(k, v)), 0.05))
        except (TypeError, ValueError):
            out[k] = v
    return out


def fee(side: str, qty: float, price: float, r: dict | None = None) -> float:
    r = r or rates()
    f = qty * price * r["commission_rate"]
    if side.upper() == "SELL":
        f += qty * price * r["sec_fee_rate"] + qty * r["taf_per_share"]
    return round(f, 4)


def slipped(side: str, price: float, r: dict | None = None) -> float:
    """사면 조금 비싸게, 팔면 조금 싸게 체결된다."""
    r = r or rates()
    return round(price * (1 + r["slippage_rate"] if side.upper() == "BUY" else 1 - r["slippage_rate"]), 4)
