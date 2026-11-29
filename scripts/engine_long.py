"""장기투자 엔진: 월 1회 갈아타는 방식들을 10년 일봉으로 비교하고, 통과한 방식으로 오늘의 후보를 고른다.

  python scripts/engine_long.py backtest
  python scripts/engine_long.py scan       data/engine_long.md

비교 방식: 12-1 모멘텀(Jegadeesh·Titman), 추세필터(Faber: 지수가 200일선 위일 때만), 저변동성, 52주 고점 근접(George·Hwang).
잣대는 같은 종목을 똑같이 나눠 산 것(생존 편향을 같이 가진 비교 대상)과 QQQ 보유다.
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
from common import DATA, save_json  # noqa: E402

COST_SIDE = 0.0015
TOP = 8
STRATEGIES = {"momentum": "12-1 모멘텀 상위", "momentum_trend": "모멘텀 + 지수 추세필터", "high52": "52주 고점 근접 + 추세필터",
              "lowvol": "저변동성 + 추세필터"}


def universe() -> list[str]:
    all_ = set().union(*(modes.universe_for(m) for m in modes.MODES))
    return sorted(s for s in all_ if modes.is_risk_asset(s) and s not in modes.INDEX_ETFS and s not in modes.LEVERAGED and s != "QQQ")


def pick(strategy: str, close: pd.DataFrame, bench: pd.Series, i: int, top: int = TOP) -> list[str]:
    """i 번째 날 종가까지만 보고 고른다. 추세필터가 꺼지면 빈 목록(현금)."""
    if i < 252:
        return []
    if strategy != "momentum" and bench.iloc[i] <= bench.iloc[i - 199:i + 1].mean():
        return []
    now, month, year = close.iloc[i], close.iloc[i - 21], close.iloc[i - 252]
    valid = now.notna() & month.notna() & year.notna()
    if strategy in ("momentum", "momentum_trend"):
        score = (month / year - 1)[valid]
        score = score[score > 0]
    elif strategy == "high52":
        score = (now / close.iloc[i - 251:i + 1].max())[valid]
    else:
        score = -close.iloc[i - 125:i + 1].pct_change(fill_method=None).std()[valid]
    return list(score.dropna().sort_values(ascending=False).head(top).index)


def curve(strategy: str, close: pd.DataFrame, bench: pd.Series, top: int = TOP) -> pd.Series:
    """월말에 고르고 다음 거래일부터 반영. 바꾼 만큼 비용."""
    rets = close.pct_change(fill_method=None)
    month_end = set(close.index.to_series().groupby([close.index.year, close.index.month]).max())
    weight, value, out = pd.Series(0.0, index=close.columns), 1.0, []
    for i, day in enumerate(close.index):
        if i:
            value *= 1 + float((weight * rets.iloc[i].fillna(0)).sum())
        if day in month_end and i >= 252:
            if strategy == "equal":
                names = list(close.columns[close.iloc[i].notna()])
            else:
                names = pick(strategy, close, bench, i, top)
            new = pd.Series(0.0, index=close.columns)
            if names:
                new[names] = 1 / max(len(names), top if strategy != "equal" else len(names))
            value *= 1 - float((new - weight).abs().sum()) * COST_SIDE
            weight = new
        out.append(value)
    return pd.Series(out, index=close.index).iloc[252:]


def metrics(v: pd.Series) -> dict:
    if len(v) < 60:
        return {}
    r = v.pct_change().dropna()
    years = len(r) / 252
    return {"cagr": round(float((v.iloc[-1] / v.iloc[0]) ** (1 / years) - 1), 4), "mdd": round(float((1 - v / v.cummax()).max()), 4),
            "sharpe": round(float(r.mean() / r.std() * np.sqrt(252)), 2) if r.std() else 0.0,
            "worst_day": round(float(r.min()), 4)}


def backtest(close: pd.DataFrame, bench: pd.Series) -> dict:
    curves = {k: curve(k, close, bench) for k in STRATEGIES}
    curves["equal"] = curve("equal", close, bench)
    curves["qqq"] = (bench / bench.iloc[252]).iloc[252:]
    mid = len(curves["qqq"]) // 2
    table = {k: {"전체": metrics(v), "앞": metrics(v.iloc[:mid]), "뒤": metrics(v.iloc[mid:])} for k, v in curves.items()}
    return {"from": str(curves["qqq"].index[0].date()), "to": str(curves["qqq"].index[-1].date()), "table": table,
            "passed": passed(table)}


def passed(table: dict) -> list[str]:
    """앞·뒤 기간 모두에서 같은 종목 균등보유보다 (수익/낙폭) 이 좋고 낙폭이 더 작으며 수익이 플러스인 방식."""
    out = []
    for k in STRATEGIES:
        ok = True
        for part in ("앞", "뒤"):
            a, b = table[k][part], table["equal"][part]
            ok &= bool(a) and a["cagr"] > 0 and a["mdd"] < b["mdd"] and a["sharpe"] >= b["sharpe"]
        if ok:
            out.append(k)
    return out


def load(years: str) -> tuple[pd.DataFrame, pd.Series]:
    import market_feed
    data = market_feed.download(universe() + ["QQQ"], "1d", years)
    bench = data.pop("QQQ")["close"]
    close = pd.DataFrame({s: d["close"] for s, d in data.items()}).reindex(bench.index)
    return close, bench


def report(close: pd.DataFrame, bench: pd.Series, saved: dict) -> str:
    proven = saved.get("passed") or []
    best = max(proven, key=lambda k: saved["table"][k]["전체"]["sharpe"]) if proven else "high52"
    i = len(close) - 1
    up = bench.iloc[i] > bench.iloc[i - 199:i + 1].mean()
    names = pick(best, close, bench, i)
    lines = [f"[장기 엔진] 방식: {STRATEGIES[best]} ({'과거 검증 통과' if proven else '검증 통과 방식 없음: 참고만'}) · 월 1회 교체",
             f"시장 추세: QQQ 는 200일선 {'위 (매수 가능)' if up else '아래 (신규 매수 자제, 현금·방어자산)'}",
             "후보 (점수순):"]
    for t in names:
        c = close[t].dropna()
        lines.append(f"- {t}: {c.iloc[-1]:.2f} 12-1개월 {c.iloc[-22] / c.iloc[-253] - 1:+.0%} · 200일선 {c.iloc[-1] / c.iloc[-200:].mean() - 1:+.0%} "
                     f"· 참고 손절 {c.iloc[-1] * 0.88:.2f} / 목표 {c.iloc[-1] * 1.22:.2f}")
    if not names:
        lines.append("- 없음 (현금 유지)")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["backtest", "scan"])
    a = ap.parse_args(argv)
    if a.cmd == "backtest":
        result = backtest(*load("11y"))
        save_json(DATA / "backtest_long.json", result)
        import experiments
        experiments.log("장기", len(STRATEGIES), result["passed"], f"{result['from']}~{result['to']}")
        print(result["from"], result["to"], "통과:", result["passed"])
        for k, v in result["table"].items():
            print(k, v)
        return 0
    path = DATA / "backtest_long.json"
    saved = json.loads(path.read_text()) if path.exists() else {}
    text = report(*load("2y"), saved)
    import engine_context
    text = engine_context.enrich(text, "long")
    (DATA / "engine_long.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
