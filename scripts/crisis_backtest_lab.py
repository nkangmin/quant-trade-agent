"""위기 구간별 성과 보고 (탐색용). 주문 없음, 결과 파일을 쓰지 않는다.

  .venv/bin/python scripts/crisis_backtest_lab.py [--symbol SPY] [--bps 15] [--json]

- 구간 날짜는 사후에 알게 된 고점·저점 기준이라 검증 근거가 아니다.
- 데이터가 없는 구간은 NO_DATA, 일부만 있으면 PARTIAL(실제 날짜 표시). 채워 넣지 않는다.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cross_asset_data  # noqa: E402
import event_backtester  # noqa: E402
from quant_core.cost_models import HARSH_ONE_WAY_BPS  # noqa: E402

CRISES = {
    "2000": ("2000-03-24", "2002-10-09"),
    "2008": ("2007-10-09", "2009-03-09"),
    "2011": ("2011-04-29", "2011-10-03"),
    "2015-16": ("2015-05-21", "2016-02-11"),
    "2018": ("2018-09-20", "2018-12-24"),
    "2020": ("2020-02-19", "2020-03-23"),
    "2022": ("2022-01-03", "2022-10-12"),
    "2023-26": ("2023-01-01", "2026-12-31"),
}
FLAGS = {"EXPLORATORY": "구간은 사후 선정, 표본 외 검증 아님",
         "SURVIVORSHIP_BIAS": "지금 살아 있는 종목·지수의 자료(조정주가)"}
EDGE = pd.Timedelta(days=7)  # 휴장일 허용 폭


def sma_target(close: pd.Series, window: int = 200) -> pd.Series:
    """종가가 window 일 평균 위면 1. t 값은 t 까지의 종가만 쓴다(체결은 백테스터가 t+1 시가)."""
    return (close > close.rolling(window).mean()).astype(float)


def crisis_report(returns: pd.Series) -> dict:
    """일별 단순 수익률(DatetimeIndex) -> 구간별 수익·MDD·최악일·연율 변동성."""
    if not isinstance(returns.index, pd.DatetimeIndex):
        raise ValueError("DatetimeIndex 필요")
    if not (returns.index.is_monotonic_increasing and returns.index.is_unique):
        raise ValueError("인덱스는 중복 없는 오름차순이어야 함")
    if not np.isfinite(returns.to_numpy(dtype=float)).all():
        raise ValueError("returns 에 NaN/inf")
    out = {}
    for name, (a, b) in CRISES.items():
        start, end = pd.Timestamp(a), pd.Timestamp(b)
        r = returns[(returns.index >= start) & (returns.index <= end)]
        if r.empty:
            out[name] = {"status": "NO_DATA", "n": 0}
            continue
        wealth = np.cumprod(1.0 + r.to_numpy(dtype=float))
        dd = 1.0 - wealth / np.maximum(np.maximum.accumulate(wealth), 1.0)
        gaps = r.index.to_series().diff().max()
        full = r.index[0] - start <= EDGE and end - r.index[-1] <= EDGE and not gaps > EDGE
        out[name] = {"status": "OK" if full else "PARTIAL", "n": len(r),
                     "from": str(r.index[0].date()), "to": str(r.index[-1].date()),
                     "total_return": float(wealth[-1] - 1), "mdd": float(dd.max()),
                     "worst_day": float(r.min()), "worst_date": str(r.idxmin().date()),
                     "ann_vol": float(r.std(ddof=1) * np.sqrt(252)) if len(r) > 1 else None}
    return out


def evaluate(bars: pd.DataFrame, bps: float = HARSH_ONE_WAY_BPS, window: int = 200) -> dict:
    """매수보유와 200일선 규칙. 준비 기간(신호가 없는 날)의 0 수익은 보고에서 뺀다."""
    hold = event_backtester.run(bars, np.ones(len(bars)), one_way_bps=bps)
    trend = event_backtester.run(bars, sma_target(bars["close"], window), one_way_bps=bps)
    return {"flags": FLAGS, "one_way_bps": bps,
            "data": {"from": str(bars.index[0].date()), "to": str(bars.index[-1].date()), "bars": len(bars)},
            "buy_hold": crisis_report(hold["returns"].iloc[1:]),
            f"sma{window}": crisis_report(trend["returns"].iloc[window:])}


def evaluate_french(mkt_rf: pd.Series, rf: pd.Series, bps: float = HARSH_ONE_WAY_BPS, window: int = 200) -> dict:
    """French 시장 총수익(1926~)으로 매수보유와 200일선. 종가만 있어 신호 다음 날 수익부터 적용, 현금은 RF.

    현재 빈티지(개정 편향 있음)를 쓰는 사후 탐색이며 as_of 시점 재현이 아니다. 지수는 매매 상품이 아니다.
    """
    d = pd.concat({"ex": mkt_rf, "rf": rf}, axis=1).dropna()
    total = d["ex"] + d["rf"]
    pos = sma_target((1.0 + total).cumprod(), window).shift(1).fillna(0.0)
    trend = pos * total + (1.0 - pos) * d["rf"] - pos.diff().abs().fillna(0.0) * bps / 1e4
    hold = total.copy()
    return {"flags": {"EXPLORATORY": FLAGS["EXPLORATORY"], "REVISION_BIAS": "현재 빈티지, 매매 불가 지수"},
            "one_way_bps": bps,
            "data": {"from": str(d.index[0].date()), "to": str(d.index[-1].date()), "bars": len(d)},
            "buy_hold": crisis_report(hold), f"sma{window}": crisis_report(trend.iloc[window:])}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="SPY")
    ap.add_argument("--bps", type=float, default=HARSH_ONE_WAY_BPS)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--french", action="store_true", help="market_data/lake 의 French 시장 팩터(1926~) 사용")
    a = ap.parse_args(argv)
    if a.french:
        import data_lake
        s = {k: data_lake.load_series(f"french.ff3.{k}").set_index("date")["value"] for k in ("Mkt-RF", "RF")}
        res, a.symbol = evaluate_french(s["Mkt-RF"], s["RF"], a.bps), "French-Mkt"
    else:
        res = evaluate(cross_asset_data.load(a.symbol), a.bps)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0
    print(f"{a.symbol} {res['data']['from']}~{res['data']['to']} 편도 {a.bps}bps | " + ", ".join(res["flags"]))
    for strat in ("buy_hold", "sma200"):
        for name, v in res[strat].items():
            if v["status"] == "NO_DATA":
                print(f"{strat:8} {name:8} NO_DATA")
                continue
            vol = "-" if v["ann_vol"] is None else f"{v['ann_vol']:.1%}"
            print(f"{strat:8} {name:8} {v['status']:7} ret {v['total_return']:+.1%} mdd {v['mdd']:.1%} "
                  f"worst {v['worst_day']:.1%}({v['worst_date']}) vol {vol} [{v['from']}~{v['to']}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
