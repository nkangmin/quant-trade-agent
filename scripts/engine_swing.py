"""스윙 엔진(며칠~7거래일): 알려진 단기 방식들을 일봉으로 비교하고, 통과한 방식의 오늘 신호만 후보로 낸다.

  python scripts/engine_swing.py backtest
  python scripts/engine_swing.py scan       data/engine_swing.md

비교 방식: RSI(2) 과매도 되돌림(Connors), 20일 신고가 돌파(Donchian), 52주 신고가 돌파, 좁은 변동 후 돌파(NR7),
강한 추세의 20일선 눌림. 손절은 스윙 모드 한도(5%) 안, 보유 최대 7거래일, 왕복 비용 0.3%.
결과 R 은 손절 거리를 1 로 본 거래당 평균 손익이다.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import engine_long  # noqa: E402
import ta_engine  # noqa: E402
from common import DATA, save_json  # noqa: E402

COST, HOLD, MAX_STOP = 0.003, 7, 0.05
STRATEGIES = {"rsi2": "RSI2 과매도 되돌림", "donchian": "20일 신고가 돌파", "high52": "52주 신고가 돌파",
              "nr7": "좁은 변동 후 돌파", "pullback": "강한 추세의 눌림"}
FILTERS = ("전체", "지수상승+상대강도")


def signals(d: pd.DataFrame) -> tuple[dict[str, pd.Series], pd.Series, pd.Series]:
    """(방식별 신호, ATR, 5일선). 각 신호는 그날 종가까지만 본다."""
    c, h, l, v = d["close"], d["high"], d["low"], d["volume"]
    atr = ta_engine.atr(d)
    s50, s200, e20 = c.rolling(50).mean(), c.rolling(200).mean(), c.ewm(span=20, adjust=False).mean()
    rvol = v / v.rolling(20).mean()
    rng = h - l
    out = {"rsi2": (c > s200) & (ta_engine.rsi(c, 2) < 10),
           "donchian": (c > h.rolling(20).max().shift(1)) & (rvol >= 1.3) & (c > s50),
           "high52": (c > h.rolling(252).max().shift(1)) & (rvol >= 1.3),
           "nr7": (rng.shift(1) <= rng.shift(1).rolling(7).min()) & (c > h.shift(1)) & (c > s50),
           "pullback": (s50 > s200) & (c.pct_change(63) > 0.15) & (l <= e20) & (c > e20) & (c > c.shift(1))}
    return {k: x.fillna(False) for k, x in out.items()}, atr, c.rolling(5).mean()


def trades(d: pd.DataFrame, sig: pd.Series, atr: pd.Series, sma5: pd.Series, allow: np.ndarray, revert: bool) -> list[tuple]:
    """다음 날 시가 진입. 손절 = min(2ATR, 5%). 되돌림은 5일선 회복 시, 나머지는 2R 목표 또는 기한에 청산."""
    o, h, l, c = (d[k].to_numpy() for k in ("open", "high", "low", "close"))
    s, a, m = sig.to_numpy(), atr.to_numpy(), sma5.to_numpy()
    n, out, i = len(d), [], 252
    while i < n - 1:
        if not (s[i] and allow[i]) or not a[i] > 0:
            i += 1
            continue
        entry = o[i + 1] * 1.0005
        risk = min(2 * a[i], entry * MAX_STOP)
        stop, target = entry - risk, None if revert else entry + 2 * risk
        px, j, end = None, i + 1, min(n - 1, i + HOLD)
        while j <= end:
            if o[j] <= stop:
                px = o[j]
            elif l[j] <= stop:
                px = stop
            elif target and h[j] >= target:
                px = max(o[j], target)
            elif revert and c[j] > m[j]:
                px = c[j]
            if px is not None:
                break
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
            "pf": round(float(gain / loss), 2) if loss else None}


def strong(d: pd.DataFrame, bench: pd.Series) -> np.ndarray:
    b = bench.reindex(d.index).ffill()
    return ((b > b.rolling(50).mean()) & (d["close"].pct_change(60) > b.pct_change(60))).to_numpy()


def backtest(data: dict[str, pd.DataFrame], bench: pd.Series) -> dict:
    book: dict = {}
    mid = bench.index[len(bench) // 2 + 126]
    for d in data.values():
        if len(d) < 320:
            continue
        sig, atr, sma5 = signals(d)
        masks = {"전체": np.ones(len(d), bool), "지수상승+상대강도": strong(d, bench)}
        for k in STRATEGIES:
            for f in FILTERS:
                for day, r in trades(d, sig[k], atr, sma5, masks[f], revert=k == "rsi2"):
                    book.setdefault(f"{k}|{f}|{'앞' if day < mid else '뒤'}", []).append(r)
    st = {k: stats(v) for k, v in sorted(book.items())}
    return {"from": str(bench.index[252].date()), "split": str(mid.date()), "to": str(bench.index[-1].date()), "stats": st, "passed": passed(st)}


def passed(st: dict) -> list[str]:
    """앞·뒤 모두 표본 100건 이상이고 평균 R 이 +0.03 이상인 (방식|조건)."""
    out = []
    for k in STRATEGIES:
        for f in FILTERS:
            pair = [st.get(f"{k}|{f}|{p}") or {} for p in ("앞", "뒤")]
            if all(x.get("n", 0) >= 100 and x.get("avg_r", 0) >= 0.03 for x in pair):
                out.append(f"{k}|{f}")
    return out


def load(period: str):
    import market_feed
    data = market_feed.download(engine_long.universe() + ["QQQ"], "1d", period)
    return data, data.pop("QQQ")["close"]


def report(data: dict, bench: pd.Series, saved: dict) -> str:
    proven = saved.get("passed") or []
    rows = []
    for sym, d in data.items():
        if len(d) < 260:
            continue
        sig, atr, _ = signals(d)
        ok_strong = bool(strong(d, bench)[-1])
        for key in proven:
            k, f = key.split("|")
            if sig[k].iloc[-1] and (f == "전체" or ok_strong):
                c, risk = float(d["close"].iloc[-1]), float(min(2 * atr.iloc[-1], d["close"].iloc[-1] * MAX_STOP))
                st = saved["stats"][f"{key}|뒤"]
                rows.append((st["avg_r"], f"- {sym}: {STRATEGIES[k]} · {c:.2f} 손절 {c - risk:.2f} 목표 {c + 2 * risk:.2f} (최근 검증 {st['avg_r']:+.2f}R, n={st['n']})"))
    names = [f"{STRATEGIES[k.split('|')[0]]}({k.split('|')[1]})" for k in proven]
    lines = [f"[스윙 엔진] 통과한 방식: {', '.join(names) if names else '없음 → 스윙 신규 매수를 하지 않는 것이 기본'}",
             "오늘 신호:"] + ([r for _, r in sorted(rows, reverse=True)[:8]] or ["- 없음"])
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["backtest", "scan"])
    a = ap.parse_args(argv)
    if a.cmd == "backtest":
        result = backtest(*load("11y"))
        save_json(DATA / "backtest_swing.json", result)
        import experiments
        experiments.log("스윙", len(STRATEGIES) * len(FILTERS), result["passed"], f"{result['from']}~{result['to']}")
        print(result["from"], result["split"], result["to"], "통과:", result["passed"])
        for k, v in result["stats"].items():
            print(k, v)
        return 0
    path = DATA / "backtest_swing.json"
    saved = json.loads(path.read_text()) if path.exists() else {}
    text = report(*load("2y"), saved)
    import engine_context
    text = engine_context.enrich(text, "swing")
    (DATA / "engine_swing.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
