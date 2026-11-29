"""단타(야수 모드)용 분봉 분석: 시가 범위, VWAP, 상대거래량, 갭, 지수 흐름. 매수 전용(공매도 없음).

  python scripts/intraday.py scan           오늘 후보와 신호를 data/intraday_report.md 에 쓴다
  python scripts/intraday.py backtest       최근 약 60거래일 5분봉으로 진입 방식을 비교한다

진입은 신호 봉이 끝난 다음 봉 시가, 손절·목표가 같은 봉에 닿으면 손절 우선, 15:55 에는 전부 정리.
같은 신호 함수를 백테스트와 실시간 스캔이 함께 쓴다.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import modes  # noqa: E402
from common import DATA, save_json  # noqa: E402

FEE_ROUND = 0.003          # 수수료 0.1%×2 + 미끄러짐 0.05%×2
IN_PLAY_RVOL = 2.0         # 첫 5분 거래량이 최근 14일 평균의 2배 이상 = 거래가 몰린 종목
TOP_IN_PLAY = 5
LAST_ENTRY, FLATTEN = "15:00", "15:55"
STRATEGIES = {"ORB5": "5분 시가범위 돌파", "ORB15": "15분 시가범위 돌파", "VWAP": "VWAP 눌림 후 재돌파", "GAP": "갭상승 후 돌파",
              "ORBATR": "5분 돌파+좁은 ATR 손절(Zarattini)", "LAST30": "장 막판 모멘텀(Gao)", "FADE": "갭하락 후 VWAP 회복"}


def sessions(df: pd.DataFrame) -> list[tuple]:
    """(날짜, 그날 정규장 봉) 목록."""
    d = df.dropna(subset=["close"]).between_time("09:30", "15:59")
    return [(day, g) for day, g in d.groupby(d.index.date) if len(g) >= 3]


def vwap(day: pd.DataFrame) -> pd.Series:
    typical = (day["high"] + day["low"] + day["close"]) / 3
    return (typical * day["volume"]).cumsum() / day["volume"].cumsum().replace(0, np.nan)


def context(days: list[tuple]) -> list[dict]:
    """날짜별 전일 종가·갭·첫 5분 상대거래량·평균 일중 변동폭. 그날 이전 자료만 쓴다."""
    out, first, ranges, prev_close = [], [], [], None
    for day, g in days:
        v = float(g["volume"].iloc[0])
        out.append({"date": day, "rvol": v / np.mean(first[-14:]) if len(first) >= 5 and np.mean(first[-14:]) > 0 else None,
                    "gap": float(g["open"].iloc[0] / prev_close - 1) if prev_close else None,
                    "atr": float(np.mean(ranges[-14:])) if len(ranges) >= 5 else None})
        first.append(v)
        ranges.append(float(g["high"].max() - g["low"].min()))
        prev_close = float(g["close"].iloc[-1])
    return out


def signal(strategy: str, g: pd.DataFrame, ctx: dict) -> tuple[int, float, float | None] | None:
    """(신호 봉 번호, 손절가, 목표가). 신호 봉 시점까지의 봉만 본다. 없으면 None."""
    if len(g) < 4 or not ctx.get("atr"):
        return None
    o, h, l, c = (g[k].to_numpy() for k in ("open", "high", "low", "close"))
    vw = vwap(g).to_numpy()
    cut = np.flatnonzero(g.index.strftime("%H:%M") <= LAST_ENTRY)
    last = cut[-1] if len(cut) else 0
    if strategy in ("ORB5", "ORB15", "GAP"):
        k = 3 if strategy == "ORB15" else 1
        if len(g) <= k or c[k - 1] <= o[0]:                     # 시가 범위가 음봉이면 매수하지 않는다
            return None
        if strategy == "GAP" and (ctx.get("gap") or 0) < 0.02:
            return None
        high, low = h[:k].max(), l[:k].min()
        for i in range(k, last + 1):
            if c[i] > high and c[i] > vw[i]:
                stop = max(low, c[i] - max(0.15 * ctx["atr"], c[i] * 0.006))
                return (i, float(stop), None) if stop < c[i] else None
        return None
    times = g.index.strftime("%H:%M")
    if strategy == "ORBATR":                                    # 손절 = 평균 일중폭의 10%, 당일 마감 청산
        if c[0] <= o[0]:
            return None
        for i in range(1, last + 1):
            if c[i] > h[0]:
                return i, float(c[i] - 0.10 * ctx["atr"]), None
        return None
    if strategy == "LAST30":                                    # 첫 30분이 올랐으면 15:30 에 사서 마감에 판다
        k = np.flatnonzero(times == "15:25")
        if len(g) <= 6 or not len(k) or c[5] <= o[0]:
            return None
        i = int(k[0])
        return i, float(c[i] * 0.99), None
    if strategy == "FADE":                                      # 2% 이상 갭하락 뒤 VWAP 위로 올라서면
        if (ctx.get("gap") or 0) > -0.02:
            return None
        for i in range(2, last + 1):
            if c[i] > vw[i] and c[i - 1] <= vw[i - 1]:
                stop = float(l[:i + 1].min())
                return (i, stop, float(c[i] + 2 * (c[i] - stop))) if stop < c[i] else None
        return None
    above = 0                                                    # VWAP: 위에서 놀다가 닿은 뒤 다시 올라서는 봉
    for i in range(1, last + 1):
        if i >= 6 and above >= 4 and l[i] <= vw[i] * 1.001 and c[i] > vw[i] and c[i] > o[i]:
            stop = min(l[i], l[i - 1]) - c[i] * 0.001
            if stop < c[i]:
                return i, float(stop), float(c[i] + 2 * (c[i] - stop))
        above = above + 1 if c[i] > vw[i] else 0
    return None


def outcome(g: pd.DataFrame, i: int, stop: float, target: float | None, cost: float) -> float | None:
    """거래 한 번의 순수익률."""
    if i + 1 >= len(g):
        return None
    entry = float(g["open"].iloc[i + 1])
    if entry <= stop:
        return None
    times = g.index.strftime("%H:%M")
    for j in range(i + 1, len(g)):
        o, h, l, c = (float(g[k].iloc[j]) for k in ("open", "high", "low", "close"))
        if l <= stop:
            return min(o, stop) / entry - 1 - cost
        if target and h >= target:
            return max(o, target) / entry - 1 - cost
        if times[j] >= FLATTEN:
            return c / entry - 1 - cost
    return float(g["close"].iloc[-1]) / entry - 1 - cost


def stats(rs: list[float]) -> dict:
    if not rs:
        return {"n": 0}
    a = np.array(rs)
    gain, loss = a[a > 0].sum(), -a[a <= 0].sum()
    sd = a.std(ddof=1) if len(a) > 1 else 0.0
    return {"n": len(a), "win": round(float((a > 0).mean()), 3), "avg_pct": round(float(a.mean() * 100), 3),
            "pf": round(float(gain / loss), 2) if loss > 0 else None, "t": round(float(a.mean() / sd * len(a) ** 0.5), 2) if sd > 0 else 0.0}


def backtest(data: dict[str, pd.DataFrame], index: pd.DataFrame) -> dict:
    prepared = {s: sessions(d) for s, d in data.items()}
    table = {s: {c["date"]: (g, c) for (_, g), c in zip(days, context(days))} for s, days in prepared.items()}
    idx = {day: g["close"] > vwap(g) for day, g in sessions(index)}
    dates = sorted(idx)
    mid = dates[len(dates) // 2]
    book: dict = {}
    for day in dates:
        ranked = sorted(((t[day][1]["rvol"], s) for s, t in table.items() if day in t and (t[day][1]["rvol"] or 0) >= IN_PLAY_RVOL),
                        reverse=True)[:TOP_IN_PLAY]
        in_play = {s for _, s in ranked}
        for s, t in table.items():
            if day not in t:
                continue
            g, ctx = t[day]
            for name in STRATEGIES:
                found = signal(name, g, ctx)
                if not found:
                    continue
                i, stop, target = found
                at = g.index[i]
                index_up = bool(idx[day].get(at, False))
                part = "앞" if day < mid else "뒤"
                for filt, ok in (("전체", True), ("거래몰림", s in in_play), ("거래몰림+지수상승", s in in_play and index_up)):
                    if not ok:
                        continue
                    for label, cost in (("순", FEE_ROUND), ("비용전", 0.0)):
                        r = outcome(g, i, stop, target, cost)
                        if r is not None:
                            book.setdefault((name, filt, label, part), []).append(r)
    return {"from": str(dates[0]), "to": str(dates[-1]), "days": len(dates), "symbols": len(data),
            "stats": {"|".join(k): stats(v) for k, v in sorted(book.items())}}


def passed(result: dict) -> list[str]:
    """비용을 뺀 평균이 앞·뒤 기간 모두 플러스이고 표본이 각각 30건 이상인 (방식|조건)."""
    st = result.get("stats") or {}
    out = []
    for name in STRATEGIES:
        for filt in ("전체", "거래몰림", "거래몰림+지수상승"):
            pair = [st.get(f"{name}|{filt}|순|{p}") or {} for p in ("앞", "뒤")]
            if all(x.get("n", 0) >= 30 and x.get("avg_pct", 0) > 0 for x in pair):
                out.append(f"{name}|{filt}")
    return out


def fetch(symbols: list[str], period: str) -> dict[str, pd.DataFrame]:
    import market_feed
    return market_feed.download(symbols, "5m", period)


def index_line(d: pd.DataFrame | None) -> str:
    days = sessions(d) if d is not None else []
    if not days:
        d = d.dropna(subset=["close"]) if d is not None else None
        return "자료 없음" if d is None or d.empty else f"{d['close'].iloc[-1]:,.2f}"
    g = days[-1][1]
    px, vw = float(g["close"].iloc[-1]), float(vwap(g).iloc[-1])
    return f"{px:,.2f} 당일 {px / float(g['open'].iloc[0]) - 1:+.2%} VWAP {'위' if px > vw else '아래'}"


def report(data: dict[str, pd.DataFrame], proven: list[str]) -> str:
    rows = []
    for s, d in data.items():
        days = sessions(d)
        if s in ("QQQ", "SPY", "NQ=F", "ES=F") or len(days) < 6:
            continue
        (day, g), ctx = days[-1], context(days)[-1]
        if (ctx["rvol"] or 0) < IN_PLAY_RVOL:
            continue
        px, vw = float(g["close"].iloc[-1]), float(vwap(g).iloc[-1])
        found = [(n, signal(n, g, ctx)) for n in STRATEGIES]
        sig = ", ".join(f"{STRATEGIES[n]}@{g.index[x[0]]:%H:%M} 손절 {x[1]:.2f}" for n, x in found if x) or "신호 없음"
        rows.append((ctx["rvol"], f"- {s}: {px:.2f} 갭 {(ctx['gap'] or 0):+.1%} 첫5분 거래량 {ctx['rvol']:.1f}배 "
                     f"VWAP {'위' if px > vw else '아래'} · {sig}"))
    lines = ["[단타 분봉 분석] 매수 전용. 신호는 관찰 자료이며 수익을 보장하지 않는다.",
             "지수: " + " | ".join(f"{n} {index_line(data.get(n))}" for n in ("NQ=F", "ES=F", "QQQ", "SPY")),
             "과거 분봉 검증을 통과한 방식: " + (", ".join(proven) if proven else "없음 (신호만으로 사지 않는다)"),
             f"거래가 몰린 종목 (첫 5분 거래량 {IN_PLAY_RVOL:g}배 이상, 상위 {TOP_IN_PLAY * 2}):"]
    lines += [r for _, r in sorted(rows, reverse=True)[:TOP_IN_PLAY * 2]] or ["- 없음"]
    return "\n".join(lines) + "\n"


def snapshot(data: dict[str, pd.DataFrame], now: float | None = None) -> dict:
    """매수 차단 규칙(loss_guard)이 읽는 지금 상태."""
    rows = {}
    for s, d in data.items():
        days = sessions(d)
        if s in ("QQQ", "SPY", "NQ=F", "ES=F") or len(days) < 6:
            continue
        g, ctx = days[-1][1], context(days)[-1]
        rows[s] = {"date": str(days[-1][0]), "rvol": round(ctx["rvol"] or 0, 2),
                   "above_vwap": bool(g["close"].iloc[-1] > vwap(g).iloc[-1]), "in_play": False}
    for _, s in sorted(((r["rvol"], s) for s, r in rows.items() if r["rvol"] >= IN_PLAY_RVOL), reverse=True)[:TOP_IN_PLAY * 2]:
        rows[s]["in_play"] = True
    q = sessions(data["QQQ"]) if "QQQ" in data else []
    index_up = bool(q[-1][1]["close"].iloc[-1] > vwap(q[-1][1]).iloc[-1]) if q else None
    return {"ts": now or time.time(), "index_up": index_up, "symbols": rows}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["scan", "backtest"])
    a = ap.parse_args(argv)
    symbols = sorted(modes.universe_for("beast"))
    symbols = [s for s in symbols if s not in modes.LEVERAGED]
    if a.cmd == "backtest":
        symbols = sorted(set(symbols) | {s for s in modes.universe_for("scalp") if modes.is_risk_asset(s) and s not in modes.INDEX_ETFS})
        data = fetch(symbols + ["QQQ"], "60d")
        if "QQQ" not in data:
            print("분봉을 받지 못했습니다.")
            return 1
        index = data.pop("QQQ")
        result = backtest(data, index)
        result["passed"] = passed(result)
        save_json(DATA / "backtest_intraday.json", result)
        import experiments
        experiments.log("단타 분봉", len({k.rsplit("|", 2)[0] for k in result["stats"]}), result["passed"], f"{result['from']}~{result['to']}")
        print(json.dumps({k: result[k] for k in ("from", "to", "days", "symbols", "passed")}, ensure_ascii=False))
        for k, v in result["stats"].items():
            print(k, v)
        return 0
    data = fetch(symbols + ["QQQ", "SPY", "NQ=F", "ES=F"], "1mo")
    saved = json.loads((DATA / "backtest_intraday.json").read_text()) if (DATA / "backtest_intraday.json").exists() else {}
    text = report(data, saved.get("passed") or [])
    import engine_context
    text = engine_context.enrich(text, "day")
    (DATA / "intraday_report.md").write_text(text, encoding="utf-8")
    save_json(DATA / "intraday_state.json", snapshot(data))
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
