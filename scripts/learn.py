"""전 종목 일봉 학습: 어떤 특징이 다음 5거래일 상대수익을 설명하는지 앞 기간으로 배우고 뒤 기간으로만 평가한다.

  python scripts/learn.py train     data/learned_model.json 을 쓴다 (market_data/daily 필요)
  python scripts/learn.py scan      지금 자료의 상위 후보를 data/engine_learned.md 에 쓴다

방법: 주 1회 단면, 특징과 결과를 그날 종목들 안의 순위(-0.5~0.5)로 바꾼 릿지 회귀. 직전 3년으로 배우고 다음 1년을 예측(앞으로 밀기).
매수 전용이므로 '상위 10% 가 평균보다 비용을 빼고도 나은가'로 평가한다.
한계: 지금 상장된 종목만 있어(생존 편향) 결과가 좋게 부풀 수 있다. 통과해도 주문 근거가 아니라 후보 참고다.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import market_data  # noqa: E402
from common import DATA, save_json  # noqa: E402

FEATURES = ["momentum_12_1", "return_1m", "return_5d", "volatility_60d", "from_52w_high", "volume_surge", "above_200d", "dollar_volume"]
STEP, HORIZON, TRAIN_YEARS = 5, 5, 3
MIN_PRICE, MIN_DOLLAR = 5.0, 5e6
COST = 0.003
RIDGE = 10.0
MAX_ABS_RETURN = 1.0          # 5일 100% 넘는 움직임은 자료 오류·특수 상황으로 보고 제외


def symbol_panel(d: pd.DataFrame) -> pd.DataFrame:
    """한 종목의 날짜별 특징(그날 종가까지)과 결과(다음 날 종가에 사서 5거래일 뒤 종가)."""
    c, v = d["close"], d["volume"]
    dollar = (c * v).rolling(20).mean()
    f = pd.DataFrame({
        "momentum_12_1": c.shift(21) / c.shift(252) - 1,
        "return_1m": c / c.shift(21) - 1,
        "return_5d": c / c.shift(5) - 1,
        "volatility_60d": c.pct_change(fill_method=None).rolling(60).std(),
        "from_52w_high": c / c.rolling(252).max() - 1,
        "volume_surge": v.rolling(5).mean() / v.rolling(60).mean(),
        "above_200d": c / c.rolling(200).mean() - 1,
        "dollar_volume": np.log(dollar.where(dollar > 0)),
        "forward": c.shift(-(HORIZON + 1)) / c.shift(-1) - 1,
    }, index=d.index)
    f["tradable"] = (c >= MIN_PRICE) & (dollar >= MIN_DOLLAR)
    return f


def build_panel(frames: dict[str, pd.DataFrame], calendar: pd.DatetimeIndex, keep_latest: bool = False) -> pd.DataFrame:
    dates = calendar[252::STEP]
    if keep_latest:
        dates = calendar[-1:]
    parts = []
    for sym, d in frames.items():
        if len(d) < 260:
            continue
        f = symbol_panel(d).reindex(dates)
        f = f[f["tradable"] == True].dropna(subset=FEATURES)            # noqa: E712
        if len(f):
            parts.append(f.assign(symbol=sym))
    panel = pd.concat(parts)
    panel.index.name = "date"
    return panel.reset_index()


def ranked(panel: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    out = panel.copy()
    out[columns] = out.groupby("date")[columns].rank(pct=True) - 0.5
    return out


def fit(x: np.ndarray, y: np.ndarray, ridge: float = RIDGE) -> np.ndarray:
    return np.linalg.solve(x.T @ x + ridge * np.eye(x.shape[1]), x.T @ y)


def walk_forward(panel: pd.DataFrame) -> dict:
    panel = panel.dropna(subset=["forward"])
    panel = panel[panel["forward"].abs() <= MAX_ABS_RETURN]
    z = ranked(panel, FEATURES + ["forward"])
    years = sorted({d.year for d in panel["date"]})
    rows, weights = [], []
    for year in years:
        train = z[(z["date"].dt.year >= year - TRAIN_YEARS) & (z["date"] < pd.Timestamp(year, 1, 1) - pd.Timedelta(days=14))]
        test = z[z["date"].dt.year == year]
        if train["date"].nunique() < 100 or test.empty:
            continue
        w = fit(train[FEATURES].to_numpy(), train["forward"].to_numpy())
        weights.append(w)
        score = test[FEATURES].to_numpy() @ w
        real = panel.loc[test.index, "forward"]
        frame = pd.DataFrame({"date": test["date"], "symbol": panel.loc[test.index, "symbol"], "score": score,
                              "rank_fwd": test["forward"], "fwd": real})
        ics, excess, turnover, previous = [], [], [], set()
        for _, g in frame.groupby("date"):
            if len(g) < 100:
                continue
            ics.append(float(np.corrcoef(g["score"].rank(), g["rank_fwd"])[0, 1]))
            top = g.nlargest(max(len(g) // 10, 1), "score")
            names = set(top["symbol"])
            changed = len(names - previous) / len(names)
            turnover.append(changed)
            excess.append(float(top["fwd"].mean() - g["fwd"].mean()) - changed * COST)
            previous = names
        if ics:
            rows.append({"year": year, "weeks": len(ics), "ic": round(float(np.mean(ics)), 4), "net_excess_weekly": round(float(np.mean(excess)), 5),
                         "median_excess_weekly": round(float(np.median(excess)), 5), "turnover": round(float(np.mean(turnover)), 3)})
    good = [r for r in rows if r["ic"] > 0 and r["net_excess_weekly"] > 0]
    ic = float(np.mean([r["ic"] for r in rows])) if rows else 0.0
    passed = bool(len(rows) >= 4 and ic >= 0.02 and len(good) >= 0.75 * len(rows))
    return {"years": rows, "mean_ic": round(ic, 4), "good_years": len(good), "passed": passed,
            "weights": dict(zip(FEATURES, np.round(weights[-1], 5).tolist())) if weights else {}, "rows": int(len(panel))}


def load_frames(include_etf: bool = False) -> dict[str, pd.DataFrame]:
    listed = pd.read_csv(market_data.BASE / "symbols.csv", dtype={"symbol": str}, keep_default_na=False)
    wanted = set(listed["symbol"] if include_etf else listed[~listed["etf"]]["symbol"])
    return {s: market_data.read(s) for s in market_data.symbols_on_disk() if s in wanted}


def calendar_of(frames: dict) -> pd.DatetimeIndex:
    reference = frames.get("AAPL")
    if reference is None:
        reference = max(frames.values(), key=len)
    return reference.index


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["train", "scan"])
    a = ap.parse_args(argv)
    frames = load_frames()
    calendar = calendar_of(frames)
    model_path = DATA / "learned_model.json"
    if a.cmd == "train":
        result = walk_forward(build_panel(frames, calendar))
        result.update(symbols=len(frames), to=str(calendar[-1].date()))
        save_json(model_path, result)
        import experiments
        experiments.log("전 종목 학습(릿지 회귀)", 1, ["ridge"] if result["passed"] else [], f"{result['symbols']}종목 {result['rows']}행")
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0
    model = json.loads(model_path.read_text())
    full = calendar[calendar.isin(market_data.read("QQQ").index)]       # 일부 종목에만 있는 날은 쓰지 않는다
    latest = ranked(build_panel(frames, full, keep_latest=True), FEATURES)
    latest["score"] = latest[FEATURES].to_numpy() @ np.array([model["weights"][f] for f in FEATURES])
    percentile = latest["score"].rank(pct=True)
    save_json(DATA / "learned_scores.json", {"date": str(latest["date"].iloc[0].date()), "passed": model["passed"],
                                             "percentile": {s: round(float(p), 3) for s, p in zip(latest["symbol"], percentile)}})
    top = latest.nlargest(10, "score")
    head = ("[전 종목 학습 엔진] " + ("과거 검증 통과(참고 후보)" if model["passed"] else "과거 검증 미통과: 매수 근거로 쓰지 않는다")
            + f" · 평균 IC {model['mean_ic']} · {model['good_years']}/{len(model['years'])}년 양호 · 생존 편향 있음")
    lines = [head] + [f"- {r.symbol}: 점수 {r.score:+.3f}" for r in top.itertuples()]
    (DATA / "engine_learned.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
