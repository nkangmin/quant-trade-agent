"""손실을 줄이는 후보 규칙을 과거 일봉으로 비교한다. 앞 기간과 뒤 기간에서 모두 나아져야 채택 후보다.

  python scripts/backtest_rules.py [--years 5] [--split 2024-01-01]

- 신호·손절·목표는 ta_engine 그대로, 주문 검증과 같은 손절폭·손익비(1.7) 조건, 다음 날 시가 진입, 같은 날 손절·목표가 겹치면 손절 우선, 왕복 비용 0.3%.
- 한계: 지금 목록에 있는 종목만 검증한다(살아남은 종목 편향). 분봉·갭 체결 지연·종목 간 자금 배분은 반영하지 않는다.
  따라서 숫자는 규칙끼리의 비교용이며 앞으로의 수익률 예측이 아니다.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import modes  # noqa: E402
import ta_engine  # noqa: E402
from common import DATA, save_json  # noqa: E402

COST = 0.003
VARIANTS = ("기본", "시장필터", "상대강도", "200일선위", "본전이동")


def trades(d: pd.DataFrame, sg: pd.DataFrame, horizon: int, allow: np.ndarray, breakeven: bool = False,
           limits: tuple[float, float, float] | None = None) -> list[tuple]:
    """(진입일, R) 목록. breakeven: 장중 +1R 을 찍으면 다음 날부터 손절을 진입가+비용으로 올린다."""
    o, h, l, c = (d[k].to_numpy() for k in ("open", "high", "low", "close"))
    sig, stop, tgt = sg["sig"].to_numpy(), sg["stop"].to_numpy(), sg["target"].to_numpy()
    n, out, i = len(d), [], 200
    while i < n - 1:
        if not (sig[i] and allow[i]) or not (stop[i] < c[i] < tgt[i]):
            i += 1
            continue
        entry, s, t = o[i + 1] * 1.0005, stop[i], tgt[i]
        if not (s < entry < t):
            i += 1
            continue
        if limits:                                   # 실제 주문 검증과 같은 조건: 손절폭 범위, 최소 손익비
            low, high, min_rr = limits
            if not (low <= (entry - s) / entry <= high) or (t - entry) / (entry - s) < min_rr - 1e-9:
                i += 1
                continue
        risk, live, px, j = entry - s, s, None, i + 1
        end = min(n - 1, i + horizon)
        while j <= end:
            if o[j] <= live:
                px = o[j]
            elif l[j] <= live:
                px = live
            elif o[j] >= t:
                px = o[j]
            elif h[j] >= t:
                px = t
            if px is not None:
                break
            if breakeven and h[j] >= entry + risk:
                live = max(live, entry * (1 + COST))
            j += 1
        if px is None:
            if j > n - 1:
                break
            px = c[end]
        out.append((d.index[i + 1], float((px - entry) / risk - COST * entry / risk)))
        i = max(i + 1, j)
    return out


def stats(rs: list[float]) -> dict:
    if not rs:
        return {"n": 0}
    a = np.array(rs)
    gain, loss = a[a > 0].sum(), -a[a <= 0].sum()
    return {"n": len(a), "win": round(float((a > 0).mean()), 3), "avg_r": round(float(a.mean()), 3),
            "pf": round(float(gain / loss), 2) if loss else None, "worst_decile": round(float(np.percentile(a, 10)), 2)}


def allow_masks(d: pd.DataFrame, bench: pd.DataFrame) -> dict[str, np.ndarray]:
    c, b = d["close"], bench["close"].reindex(d.index).ffill()
    every = np.ones(len(d), dtype=bool)
    return {"기본": every,
            "시장필터": (b > b.rolling(50).mean()).to_numpy(),
            "상대강도": (c.pct_change(60) > b.pct_change(60)).to_numpy(),
            "200일선위": (c > c.rolling(200).mean()).to_numpy(),
            "본전이동": every}


def run(data: dict[str, pd.DataFrame], bench: pd.DataFrame, split: str) -> dict:
    cut = pd.Timestamp(split)
    book: dict = {}
    for sym, d in data.items():
        if len(d) < 300:
            continue
        ft = ta_engine.features(d)
        sigs = ta_engine.signals(ft)
        masks = allow_masks(ft.df, bench)
        for mode in modes.MODES:
            if sym not in modes.universe_for(mode):
                continue
            mc = modes.MODES[mode]
            limits = (mc["min_stop_pct"], mc["max_stop_pct"], mc["min_rr"])
            for setup in ta_engine.MODE_SETUPS[mode]:
                for v in VARIANTS:
                    for day, r in trades(ft.df, sigs[setup], ta_engine.HORIZON[mode], masks[v], breakeven=v == "본전이동", limits=limits):
                        part = "앞" if day.tz_localize(None) < cut else "뒤"
                        book.setdefault((mode, v, part), []).append(r)
                        book.setdefault((mode, f"셋업:{setup}", part), []).append(r) if v == "기본" else None
    return {f"{m}|{v}|{p}": stats(rs) for (m, v, p), rs in sorted(book.items())}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", type=int, default=5)
    ap.add_argument("--split", default="2024-01-01")
    a = ap.parse_args(argv)
    import market_feed
    symbols = sorted(set().union(*(modes.universe_for(m) for m in modes.MODES)))
    data = market_feed.download(symbols + ["QQQ"], "1d", f"{a.years}y")
    if "QQQ" not in data:
        print("시세를 받지 못했습니다.")
        return 1
    result = {"symbols": len(data), "split": a.split, "from": str(data["QQQ"].index[0].date()), "to": str(data["QQQ"].index[-1].date()),
              "stats": run(data, data["QQQ"], a.split)}
    save_json(DATA / "backtest_rules.json", result)
    import experiments
    experiments.log("일봉 진입 규칙", len({k.rsplit("|", 1)[0] for k in result["stats"]}), [], f"{result['from']}~{result['to']}")
    print(json.dumps({k: result[k] for k in ("symbols", "split", "from", "to")}, ensure_ascii=False))
    for k, s in result["stats"].items():
        print(k, s)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
