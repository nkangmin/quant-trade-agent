"""H0041 (Tier A 탐색): 월말 60/40 리밸런싱 흐름. 주문과 연결하지 않는다.

월말에서 k 세션 전 종가까지의 SPY-TLT 누적 차이(d)가 그 다음 종가 이후 4세션 차이(y)를
음(-)으로 예고하는가. 위약 대조는 같은 정의를 월 중순(k=10)에 적용한다.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

import fees

ROOT = Path(__file__).resolve().parent.parent
HOLD, END_K, MID_K, HAC = 4, 0, 10, 3


def windows(px: pd.DataFrame, k: int) -> pd.DataFrame:
    """월별 (d, y). y 는 (월말-k) 에서 끝나는 HOLD 세션, d 는 y 진입 한 세션 전까지.

    마지막 달은 아직 끝나지 않았을 수 있어 버린다.
    """
    rows, prev_end = [], None
    months = [g for _, g in px.groupby(px.index.to_period("M"))][:-1]
    for g in months:
        exit_ = len(g) - 1 - k
        entry = exit_ - HOLD
        signal = entry - 1
        if prev_end is not None and signal >= 1:
            def spread(a, b):
                r = b / a - 1
                return float(r["SPY"] - r["TLT"])
            rows.append((g.index[exit_], spread(prev_end, g.iloc[signal]), spread(g.iloc[entry], g.iloc[exit_])))
        prev_end = g.iloc[-1]
    return pd.DataFrame(rows, columns=["time", "d", "y"]).set_index("time")


def slope(df: pd.DataFrame) -> dict:
    """OLS 기울기와 Newey-West 표준오차, 단측(기울기<0) 정규근사 p."""
    x = df["d"].to_numpy() - df["d"].mean()
    y = df["y"].to_numpy() - df["y"].mean()
    b = float(x @ y / (x @ x))
    s = x * (y - b * x)
    v = float(s @ s)
    for lag in range(1, HAC + 1):
        v += 2 * (1 - lag / (HAC + 1)) * float(s[lag:] @ s[:-lag])
    se = math.sqrt(max(v, 0.0)) / float(x @ x)
    return {"slope": round(b, 4), "se": round(se, 4), "n": len(df),
            "p_one_sided": round(0.5 * math.erfc(-b / se / math.sqrt(2)), 4)}


def net_effect(df: pd.DataFrame, r: dict) -> dict:
    """롱 온리 전환(50/50 → 창 동안 뒤처진 쪽 100% → 50/50)의 50/50 대비 비용 차감 초과수익.

    왕복 회전율 2.0(진입 1.0 + 청산 1.0), 그중 매도 1.0. TAF(주당)와 환전 비용은 뺀다.
    """
    gross = -np.sign(df["d"].to_numpy()) * df["y"].to_numpy() / 2
    cost = np.where(df["d"].to_numpy() != 0,
                    2 * (r["commission_rate"] + r["slippage_rate"]) + r["sec_fee_rate"], 0.0)
    net = gross - cost
    se = net.std(ddof=1) / math.sqrt(len(net))
    return {"gross_bps": round(float(gross.mean()) * 1e4, 2), "cost_bps": round(float(cost.mean()) * 1e4, 2),
            "net_bps": round(float(net.mean()) * 1e4, 2), "net_t": round(float(net.mean() / se), 2),
            "n": len(net)}


def main() -> int:
    px = pd.DataFrame({s: pd.read_csv(ROOT / "market_data" / "cross_asset" / f"{s}_.csv.gz",
                                      parse_dates=["time"], index_col="time")["close"]
                       for s in ("SPY", "TLT")}).dropna()
    month_end = windows(px, END_K)
    end, mid = slope(month_end), slope(windows(px, MID_K))
    ok = end["slope"] < 0 and end["p_one_sided"] <= 0.05 and not mid["slope"] <= end["slope"] and not mid["p_one_sided"] <= 0.05
    res = {"hypothesis": "H0041", "tier": "A", "month_end": end, "placebo_mid_month": mid, "pass": bool(ok),
           "net_of_cost": net_effect(month_end, fees.rates()),
           "note": "2016-2026 재사용 구간, 조정 종가. 기울기 판정은 비용 미반영, net_of_cost 는 사후 진단(사전등록 아님)"}
    out = ROOT / "docs" / "quant_research" / "rebalance_flow_tier_a.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
