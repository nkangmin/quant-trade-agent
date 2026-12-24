"""H0041 Tier B 확인: 1962-2015 장기 자료. 사전등록 docs/quant_research/h0041_tier_b_prereg.json. 주문 없음."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import data_lake
import fees
import rebalance_flow_report as rf

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "quant_research"
START, END = "1962-02-01", "2015-12-31"


def bond_returns(yield_pct: pd.Series) -> pd.Series:
    """10년 par 채권(반기 이표) 일간 수익률 근사: 전일 금리의 실제 일수 캐리 - 듀레이션*금리 변화."""
    y = yield_pct / 100
    prev = y.shift(1)
    days = y.index.to_series().diff().dt.days
    duration = (1 - (1 + prev / 2) ** -20) / prev
    return (prev * days / 365 - duration * (y - prev)).dropna()


def join_prices(stock: pd.Series, bond: pd.Series) -> pd.DataFrame:
    """각 시장의 수익률을 따로 누적한 뒤 날짜를 맞춘다(한쪽만 쉰 날의 수익률 보존)."""
    return pd.DataFrame({"SPY": (1 + stock).cumprod(), "TLT": (1 + bond).cumprod()}).dropna()


def evaluate(px: pd.DataFrame) -> dict:
    month_end = rf.windows(px, rf.END_K)
    end, mid = rf.slope(month_end), rf.slope(rf.windows(px, rf.MID_K))
    ok = end["slope"] < 0 and end["p_one_sided"] <= 0.05 and mid["slope"] > end["slope"]
    return {"month_end": end, "placebo_mid_month": mid, "pass": bool(ok),
            "net_of_cost": rf.net_effect(month_end, fees.rates())}


def placebo_curve(px: pd.DataFrame) -> dict:
    """진단 전용(판정 변경 없음): 창 위치 k=0..15 의 기울기와 월말(k=0)의 음수 순위."""
    rows = {k: rf.slope(rf.windows(px, k)) for k in range(16)}
    return {"month_end_rank_of_16": sorted(rows, key=lambda k: rows[k]["slope"]).index(0) + 1,
            "slope_by_k": {k: [v["slope"], v["p_one_sided"]] for k, v in rows.items()}}


def main() -> int:
    out = OUT / "h0041_tier_b_result_v2.json"
    s = lambda n: data_lake.load_series(n).set_index("date")["value"]
    stock = (s("french.ff3.Mkt-RF") + s("french.ff3.RF")).dropna()
    px = join_prices(stock.loc[START:END], bond_returns(s("fred.DGS10").dropna()).loc[START:END])
    if "--curve" in sys.argv:
        res = {"hypothesis": "H0041", "diagnostic_only": True, "sample": [START, END], **placebo_curve(px)}
        (OUT / "h0041_placebo_curve.json").write_text(json.dumps(res, indent=1) + "\n", encoding="utf-8")
        print(json.dumps(res))
        return 0
    if out.exists():
        print("이미 1회 실행함: " + str(out))
        return 1
    res = {"hypothesis": "H0041", "tier": "B",
           "prereg_sha256": hashlib.sha256((OUT / "h0041_tier_b_prereg.json").read_bytes()).hexdigest(),
           **evaluate(px),
           "deviation": "v1 은 한쪽 시장 휴장일 수익률이 빠지는 결합 오류가 있어 고친 뒤 재실행(runs_allowed=1 이탈). 판정 규칙은 그대로",
           "limits": "pass 는 기울기 판정만이다. 비용 차감 수익은 net_of_cost, 전 기간 일관성은 diagnostic 을 본다. 거래 가능 판정이 아니다",
           "diagnostic": {"1962-1989": evaluate(px.loc[:"1989-12-31"]), "1990-2015": evaluate(px.loc["1990-01-01":])}}
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
