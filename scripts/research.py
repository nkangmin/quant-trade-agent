"""전 종목 자료(market_data/)로 공식 기반 전략을 엔진별로 검증한다. 통과 기준은 실행 전에 여기에 고정했다.

  python scripts/research.py long | swing | day | all

공통: 지금 상장 종목만(생존 편향) · 그날 거래대금 상위 종목만 · 왕복 비용 0.3% · 앞/뒤 두 기간 모두 만족해야 통과.
장기: 월 1회 상위 30종목. 거래가능 종목 균등보유보다 두 기간 모두 수익·샤프가 높고, 초과수익의 deflated Sharpe 확률 95% 이상.
스윙: 신호 다음 날 시가에 사서 5거래일 뒤 종가. 같은 날 전체 평균을 뺀 초과수익이 두 기간 모두 플러스이고 t≥3.
단타: 거래대금 상위 500종목 60일 5분봉, 거래 몰린 상위 20. 비용 후 평균이 두 기간 모두 플러스이고 t≥3.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import experiments  # noqa: E402
import intraday  # noqa: E402
import market_data  # noqa: E402
import quant  # noqa: E402
from common import DATA, save_json  # noqa: E402

COST = 0.003
UNIVERSE_SIZE = 1000          # 그날 거래대금 상위 N (나중에 커진 종목을 미리 고르지 않도록 날짜마다 다시 정한다)
MIN_PRICE = 5.0
LONG_TOP = 30
HOLD = 5
T_PASS, DSR_PASS = 3.0, 0.95
TOTAL_TRIALS = 95             # 지금까지의 시험 수(실험 장부) + 이번 시험. 많이 시험할수록 문턱이 높아진다


# ---------------------------------------------------------------- 자료
def load_wide(limit: int = 2500, folder: Path | None = None) -> dict[str, pd.DataFrame]:
    """보통주 중 최근 10년 거래대금 합이 큰 순서로 limit 개를 넓은 표로. (실제 선별은 날짜마다 다시 한다)"""
    listed = pd.read_csv(market_data.BASE / "symbols.csv", dtype={"symbol": str}, keep_default_na=False)
    stocks = set(listed[~listed["etf"]]["symbol"])
    frames = {}
    for s in market_data.symbols_on_disk(folder):
        if s in stocks:
            d = market_data.read(s, folder)
            if len(d) >= 300:
                frames[s] = d
    score = {s: float((d["close"] * d["volume"]).sum()) for s, d in frames.items()}
    names = sorted(score, key=score.get, reverse=True)[:limit]
    wide = {k: pd.DataFrame({s: frames[s][k] for s in names}).sort_index() for k in ("open", "high", "low", "close", "volume")}
    return on_benchmark_days(wide, market_data.read("QQQ", folder)["close"])


def on_benchmark_days(wide: dict, bench: pd.Series) -> dict:
    """지수(QQQ) 자료가 있는 날만 쓴다. 일부 종목에만 있는 날은 순위·이동평균을 틀어지게 한다."""
    days = wide["close"].index.intersection(bench.dropna().index)
    out = {k: v.loc[days] for k, v in wide.items()}
    out["bench"] = bench.loc[days]
    return out


def universe_mask(w: dict, size: int = UNIVERSE_SIZE) -> pd.DataFrame:
    dollar = (w["close"] * w["volume"]).rolling(20).mean()
    return (w["close"] >= MIN_PRICE) & (dollar.rank(axis=1, ascending=False) <= size) & w["close"].shift(252).notna()


# ---------------------------------------------------------------- 평가 도구
def summarise(curve_returns: pd.Series) -> dict:
    r = curve_returns.dropna()
    if len(r) < 12:
        return {}
    value = (1 + r).cumprod()
    return {"cagr": round(float(value.iloc[-1] ** (12 / len(r)) - 1), 4), "sharpe": round(float(r.mean() / r.std() * math.sqrt(12)), 2),
            "mdd": round(float((1 - value / value.cummax()).max()), 4), "months": len(r)}


def t_stat(values: pd.Series) -> float:
    v = values.dropna()
    return float(v.mean() / v.std() * math.sqrt(len(v))) if len(v) > 2 and v.std() > 0 else 0.0


# ---------------------------------------------------------------- 장기
def long_signals(w: dict) -> dict[str, pd.DataFrame]:
    c = w["close"]
    r = c.pct_change(fill_method=None)
    vol = r.rolling(126).std()
    mom = c.shift(21) / c.shift(252) - 1
    high = c / c.rolling(252).max()
    rank = lambda x: x.rank(axis=1, pct=True)                        # noqa: E731
    _, slope = quant.kalman_trend(np.log(c))
    return {"momentum": mom,
            "high52": high,
            "lowvol": -vol,
            "composite": rank(mom) + rank(high) + rank(-vol),              # 학습에서 유리했던 세 특징
            "risk_adj_momentum": mom / (vol * math.sqrt(252)),
            "kalman_slope": slope / vol}


def long_backtest(w: dict, top: int = LONG_TOP) -> dict:
    c = w["close"]
    mask = universe_mask(w)
    signals = long_signals(w)
    ends = c.index.to_series().groupby([c.index.year, c.index.month]).max().to_list()
    ends = [d for d in ends if c.index.get_loc(d) >= 273]
    month_close = c.loc[ends]
    forward = (month_close.shift(-1) / month_close - 1).clip(-0.9, 3.0)
    realised = c.pct_change(fill_method=None)
    books: dict[str, pd.Series] = {}
    base = forward.where(mask.loc[ends]).mean(axis=1)
    books["universe"] = base.iloc[:-1]
    bench = w["bench"].loc[ends]
    books["qqq"] = (bench.shift(-1) / bench - 1).iloc[:-1]
    for name, signal in signals.items():
        held: set = set()
        plain, managed, history = [], [], []
        for i, day in enumerate(ends[:-1]):
            pool = signal.loc[day].where(mask.loc[day]).dropna()
            names = list(pool.nlargest(top).index)
            ret = float(forward.loc[day, names].mean()) if names else 0.0
            turnover = len(set(names) - held) / max(len(names), 1)
            held = set(names)
            net = ret - turnover * COST
            # Barroso·Santa-Clara: 지난 6개월 일간 변동성으로 노출 조절 (목표 연 20%, 1 이하)
            daily = realised[names].loc[:day].tail(126).mean(axis=1) if names else pd.Series(dtype=float)
            sigma = float(daily.std() * math.sqrt(252)) if len(daily) > 60 else 0.0
            scale = min(1.0, 0.20 / sigma) if sigma > 0 else 1.0
            plain.append(net)
            managed.append(net * scale)
        books[name] = pd.Series(plain, index=ends[:-1])
        books[f"{name}+vol"] = pd.Series(managed, index=ends[:-1])
    mid = ends[len(ends) // 2]
    table = {k: {"전체": summarise(v), "앞": summarise(v[v.index < mid]), "뒤": summarise(v[v.index >= mid])} for k, v in books.items()}
    passed, dsr = [], {}
    for k, v in books.items():
        if k in ("universe", "qqq"):
            continue
        excess = v - books["universe"]
        dsr[k] = round(quant.deflated_sharpe(excess.to_numpy(), TOTAL_TRIALS)["probability"], 3)
        ok = all(table[k][p] and table[k][p]["cagr"] > table["universe"][p]["cagr"] and table[k][p]["sharpe"] > table["universe"][p]["sharpe"]
                 for p in ("앞", "뒤"))
        if ok and dsr[k] >= DSR_PASS:
            passed.append(k)
    return {"from": str(ends[0].date()), "to": str(ends[-1].date()), "table": table, "dsr": dsr, "passed": passed, "tried": len(dsr)}


# ---------------------------------------------------------------- 스윙
def swing_features(w: dict) -> dict[str, pd.DataFrame]:
    c = w["close"]
    logc = np.log(c)
    r = logc.diff()
    market = np.log(w["bench"]).diff()
    beta = r.rolling(60).cov(market).div(market.rolling(60).var(), axis=0)
    residual = r.sub(beta.mul(market, axis=0)).fillna(0).cumsum().where(c.notna())      # 시장 몫을 뺀 누적 잔차
    _, mean, sigma, half = quant.ou_params(residual, 60)
    level, slope = quant.kalman_trend(logc)
    return {"s": (residual - mean) / sigma.where(sigma > 0), "half": half, "hurst": quant.hurst(logc), "gap_to_trend": logc - level,
            "slope": slope, "entropy": quant.permutation_entropy(c), "r1": r,
            "breakout": c > w["high"].rolling(20).max().shift(1), "rvol": w["volume"] / w["volume"].rolling(20).mean(),
            "sma200": c > c.rolling(200).mean()}


def swing_signals(f: dict) -> dict[str, pd.DataFrame]:
    reverting = (f["s"] < -1.25) & (f["half"] < 10)                       # Avellaneda-Lee: s<-1.25, 빠른 회귀
    return {"ou_reversion": reverting,
            "ou_reversion_antipersistent": reverting & (f["hurst"] < 0.45),
            "ou_reversion_uptrend": reverting & f["sma200"],
            "kalman_pullback": (f["slope"] > 0.001) & (f["gap_to_trend"] < -0.02) & (f["r1"] > 0),
            "breakout_ordered": f["breakout"] & (f["rvol"] > 1.5) & (f["entropy"] < 0.9),
            "breakout_persistent": f["breakout"] & (f["rvol"] > 1.5) & (f["hurst"] > 0.55)}


def swing_backtest(w: dict) -> dict:
    mask = universe_mask(w)
    entry = w["open"].shift(-1)
    forward = (w["close"].shift(-HOLD) / entry - 1).clip(-0.8, 1.5)
    market_day = forward.where(mask).mean(axis=1)
    signals = swing_signals(swing_features(w))
    dates = w["close"].index[273:-HOLD]
    mid = dates[len(dates) // 2]
    table, passed = {}, []
    for name, signal in signals.items():
        picked = signal & mask
        trades = forward.where(picked).loc[dates]
        net = trades - COST
        daily_excess = (net.mean(axis=1) - market_day.loc[dates]).dropna()      # 날짜 단위로 묶어 같은 날 신호의 쏠림을 반영
        independent = daily_excess.iloc[::HOLD]                                 # 겹치지 않는 5일 간격
        row = {}
        for part, sel in (("앞", daily_excess.index < mid), ("뒤", daily_excess.index >= mid)):
            sub = daily_excess[sel]
            row[part] = {"excess": round(float(sub.mean()), 5) if len(sub) else None,
                         "net": round(float(net.loc[sub.index].stack().mean()), 5) if len(sub) else None, "days": len(sub)}
        stacked = net.stack().dropna()
        row["t"] = round(t_stat(independent), 2)
        row["trades"] = int(len(stacked))
        row["win"] = round(float((stacked > 0).mean()), 3) if len(stacked) else None
        row["kelly"] = round(quant.kelly_fraction(stacked.to_numpy()), 3)
        table[name] = row
        if all((row[p]["excess"] or -1) > 0 and (row[p]["net"] or -1) > 0 for p in ("앞", "뒤")) and row["t"] >= T_PASS:
            passed.append(name)
    return {"from": str(dates[0].date()), "to": str(dates[-1].date()), "table": table, "passed": passed, "tried": len(signals)}


# ---------------------------------------------------------------- 단타
def day_backtest(folder: Path | None = None, top_in_play: int = 20) -> dict:
    folder = folder or market_data.BASE / "m5"
    data = {}
    for s in market_data.symbols_on_disk(folder):
        d = market_data.read(s, folder)
        d.index = d.index.tz_localize("America/New_York")
        data[s] = d
    index = data.pop("QQQ", None)
    if index is None:
        raise SystemExit("QQQ 5분봉이 없습니다.")
    old = intraday.TOP_IN_PLAY
    intraday.TOP_IN_PLAY = top_in_play
    try:
        result = intraday.backtest(data, index)
    finally:
        intraday.TOP_IN_PLAY = old
    passed, table = [], {}
    for key, value in result["stats"].items():
        name, filt, label, part = key.split("|")
        table.setdefault(f"{name}|{filt}", {})[f"{label}|{part}"] = value
    for key, row in table.items():
        parts = [row.get(f"순|{p}") or {} for p in ("앞", "뒤")]
        if all(x.get("n", 0) >= 30 and x.get("avg_pct", 0) > 0 and x.get("t", 0) >= T_PASS for x in parts):
            passed.append(key)
    return {"from": result["from"], "to": result["to"], "symbols": len(data), "table": table, "passed": passed, "tried": len(table)}


RUNNERS = {"long": lambda: long_backtest(load_wide()), "swing": lambda: swing_backtest(load_wide()), "day": day_backtest}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("engine", choices=["long", "swing", "day", "all"])
    a = ap.parse_args(argv)
    for name in RUNNERS if a.engine == "all" else [a.engine]:
        result = RUNNERS[name]()
        save_json(DATA / f"research_{name}.json", result)
        experiments.log(f"전 종목 공식 연구:{name}", result["tried"], result["passed"], f"{result['from']}~{result['to']}")
        print(name, result["from"], result["to"], "통과:", result["passed"])
        for k, v in result["table"].items():
            print(" ", k, json.dumps(v, ensure_ascii=False))
        if result.get("dsr"):
            print("  dsr", result["dsr"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
