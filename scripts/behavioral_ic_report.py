"""H0039 (Tier A 탐색): CGO·52주 고가·MAX 의 월별 횡단면 순위 IC. 주문과 연결하지 않는다.

한계: 현재 S&P500 구성(생존편향), 회전율은 거래량/(252×252일 평균거래량) 대용치.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

sys.path.insert(0, str(Path(__file__).resolve().parent))
from quant_core import anytime_valid as av  # noqa: E402
from quant_core import behavioral_psych as bp  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SIGN = {"cgo_resid": 1, "high52": 1, "max5": -1}
STEP = 21


def features(df: pd.DataFrame) -> pd.DataFrame:
    """t 시점 신호와 fwd = P[t+1+STEP]/P[t+1]-1."""
    p, v = df["close"].astype(float), df["volume"].astype(float)
    turn = (v / (v.rolling(252).mean() * 252)).fillna(0.0)
    out = pd.DataFrame(index=df.index)
    out["cgo"] = bp.capital_gains_overhang(p.to_numpy(), turn.to_numpy())
    out.iloc[:504, 0] = np.nan  # 회전율 평균 252 + 참조가 252 예열
    out["mom"] = p.shift(21) / p.shift(252) - 1
    out["high52"] = bp.high_52w_ratio(p.to_numpy())
    out["max5"] = bp.max_effect(p.pct_change().to_numpy())
    out["fwd"] = p.shift(-(STEP + 1)) / p.shift(-1) - 1
    return out


def residual_rank(y: pd.Series, x: pd.Series) -> np.ndarray:
    a, b = stats.rankdata(y), stats.rankdata(x)
    a, b = a - a.mean(), b - b.mean()
    return a - b * (a @ b) / (b @ b)


def nw_t(x: np.ndarray, lag: int = 3) -> float:
    n, e = len(x), x - x.mean()
    s = e @ e / n
    for k in range(1, lag + 1):
        s += 2 * (1 - k / (lag + 1)) * (e[k:] @ e[:-k]) / n
    return float(x.mean() / np.sqrt(s / n))


def ic_panel(panel: pd.DataFrame, min_names: int = 50) -> dict:
    """panel: 열 date, cgo, mom, high52, max5, fwd."""
    ics: dict[str, list[float]] = {k: [] for k in SIGN}
    for _, g in panel.dropna().groupby("date"):
        if len(g) < min_names:
            continue
        sig = {"cgo_resid": residual_rank(g["cgo"], g["mom"]), "high52": g["high52"], "max5": g["max5"]}
        for k, s in sig.items():
            if k == "cgo_resid":  # 부분 순위상관: 선행수익도 같은 모멘텀을 제거한다
                ics[k].append(np.corrcoef(s, residual_rank(g["fwd"], g["mom"]))[0, 1])
            else:
                ics[k].append(stats.spearmanr(s, g["fwd"])[0])
    out = {}
    for k, v in ics.items():
        x = np.asarray(v)
        t = nw_t(x)
        p = float(stats.t.sf(t * SIGN[k], len(x) - 1))
        out[k] = {"months": len(x), "ic": round(float(x.mean()), 4), "t": round(t, 2),
                  "p": round(p, 4), "pass": bool(p <= 0.05 / len(SIGN))}
        # 수시 점검용: |IC|<=1 이라 bound=1 은 항상 성립. 과거 자료에 적용한 값은 확증이 아니다
        e = av.e_process(x * SIGN[k], bound=1.0)
        out[k].update(e_last=round(float(e[-1]), 3), e_max=round(float(e.max()), 3),
                      e_reject=av.rejects(x * SIGN[k], alpha=0.05 / len(SIGN), bound=1.0))
    return out


def load_panel() -> tuple[pd.DataFrame, int]:
    daily = ROOT / "market_data" / "daily"
    frames = []
    for s in pd.read_csv(ROOT / "market_data" / "sp500.csv")["Symbol"]:
        path = next((q for q in (daily / f"{s}_.csv.gz", daily / f"{s.replace('.', '-')}_.csv.gz") if q.exists()), None)
        if path is None:
            continue
        frames.append(features(pd.read_csv(path, parse_dates=["time"], index_col="time")))
    if not frames:
        raise SystemExit("일봉 자료가 없습니다")
    calendar = sorted(set().union(*(f.index for f in frames)))[::STEP]
    panel = pd.concat([f[f.index.isin(calendar)] for f in frames])
    return panel.rename_axis("date").reset_index(), len(frames)


def main() -> int:
    panel, names = load_panel()
    res = {"hypothesis": "H0039", "tier": "A", "horizon_days": STEP, "names": names,
           "survivorship_biased": True, "turnover_proxy": True, "signals": ic_panel(panel)}
    (ROOT / "docs" / "quant_research" / "behavioral_tier_a.json").write_text(json.dumps(res, indent=1) + "\n")
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
