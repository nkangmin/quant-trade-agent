"""V14-48: 일봉 스프레드 추정기 실데이터 비교 (Tier A 탐색, 주문 연결 없음, 파일 쓰기 없음).

market_data/daily (Yahoo 조정 일봉, 현재 상장 종목만: 생존 편향 있음). 추정치 자체의 정답(실제 호가)은 없다.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from quant_core import microstructure_daily as md  # noqa: E402

WINDOW, MIN_ROWS, GROUPS = 21, 252, 5


def estimates(d: pd.DataFrame, window: int = WINDOW) -> pd.DataFrame:
    h, l, c = d["high"], d["low"], d["close"]
    return pd.DataFrame({
        "cs": md.corwin_schultz(h, l, c, window),
        "ar2": md.abdi_ranaldo(h, l, c, window),
        "arm": md.abdi_ranaldo(h, l, c, window, method="monthly"),
        "roll": md.roll_spread(c, window)})


def drop_dead_bars(d: pd.DataFrame) -> tuple[pd.DataFrame, float]:
    """무거래 봉(거래량 0 또는 고가=저가)의 가격을 결측 처리. 그대로 두면 저유동 종목 스프레드가 낮게 나온다."""
    dead = (d["volume"] <= 0) | (d["high"] == d["low"])
    x = d.copy()
    x[["high", "low", "close"]] = x[["high", "low", "close"]].mask(dead, axis=0)
    return x, float(dead.mean())


def symbol_stats(d: pd.DataFrame) -> dict:
    d, dead_share = drop_dead_bars(d)
    # 겹치지 않는 창만 쓴다
    m = estimates(d).iloc[WINDOW::WINDOW].dropna()
    h, l, c = d["high"], d["low"], d["close"]
    daily = {"cs": md.corwin_schultz(h, l, c, 1).dropna(), "ar2": md.abdi_ranaldo(h, l, c, 1).dropna()}
    dv = (c * d["volume"]).where(lambda s: s > 0).median()
    return {"n": len(m), "dollar_volume": dv, "dead_share": dead_share,
            "median": m.median(), "zero": (m <= 0).mean(), "negative": (m < 0).mean(),
            "daily_zero": {k: float((v <= 0).mean()) for k, v in daily.items()},
            "ts_rank_corr": m.rank().corr() if len(m) >= 12 else None}


def summarize(stats: list[dict]) -> dict:
    med = pd.DataFrame([s["median"] for s in stats])
    dv = pd.Series([s["dollar_volume"] for s in stats])
    group = pd.qcut(dv.rank(method="first"), GROUPS, labels=False) + 1     # 1 = 거래대금 최저
    cors = [s["ts_rank_corr"] for s in stats if s["ts_rank_corr"] is not None]
    ts = pd.concat(cors).groupby(level=0).median().loc[med.columns, med.columns]
    avg = lambda key: pd.DataFrame([s[key] for s in stats]).mean().round(4).to_dict()
    return {"symbols": len(stats), "window": WINDOW,
            "rank_corr_cross_section": med.rank().corr().round(3).to_dict(),
            "rank_corr_time_series_median": ts.round(3).to_dict(),
            "window_zero_share": avg("zero"), "window_negative_share": avg("negative"),
            "daily_nonpositive_share": avg("daily_zero"),
            "median_bp_by_liquidity_group": (med.groupby(group).median() * 1e4).round(1).to_dict("index"),
            "median_dollar_volume_by_group": dv.groupby(group).median().round(0).to_dict()}


def main(data: Path = ROOT / "market_data" / "daily") -> int:
    stats, skipped = [], 0
    for p in sorted(data.glob("*.csv.gz")):
        d = pd.read_csv(p)
        s = symbol_stats(d) if len(d) >= MIN_ROWS else None
        if s and s["n"] and np.isfinite(s["dollar_volume"]) and s["median"].notna().all():
            stats.append(s)
        else:
            skipped += 1
    out = summarize(stats)
    out["skipped"] = skipped
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
