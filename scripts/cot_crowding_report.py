"""CFTC COT 투기(비상업) 순포지션 쏠림 z (Tier A 탐색, 주문·한도에 연결하지 않음).

값은 (롱-숏)/미결제약정. z 는 직전 156주(자신 제외) 기준. 각 행은 available_at 부터만 쓸 수 있다.
결합할 때는 기준일이 아니라 available_at 을 쓴다. 2000년 이전 격주·월간 구간은 CFTC 안내문의 공개 지연(12일·6·3영업일)을
적용했다(1992년 전환일은 미확인, 늦는 쪽). 1992년 이전은 월간·반월 보고라 156행이 3년보다 길다. 양수 z 는 롱 쏠림, 음수 z 는 숏 쏠림. 개정 편향이 있다(현재 빈티지).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import data_lake  # noqa: E402

WINDOW, MIN_HISTORY = 156, 52


def positioning_z(market: str, t, root: Path | None = None) -> pd.DataFrame:
    """t 시점에 알 수 있던 주간 z. index=보고 기준일, 열=z, available_at(이날부터 사용).

    각 행의 z 는 그 행의 available_at 까지 공개된 앞선 보고만 쓴다(셧다운으로 순서가 섞여도 누설 없음).
    """
    cut = pd.Timestamp(t)
    cols = {}
    for k in ("noncomm_long", "noncomm_short", "open_interest"):
        d = data_lake.load_series(f"cot.{market}.{k}", root).set_index("date")
        cols[k] = d[d["available_at"] <= cut]
    df = pd.concat({k: v["value"] for k, v in cols.items()}, axis=1).dropna().sort_index()
    df = df[df["open_interest"] > 0]
    net = ((df["noncomm_long"] - df["noncomm_short"]) / df["open_interest"]).to_numpy()
    avail = pd.concat([v["available_at"] for v in cols.values()], axis=1).reindex(df.index).max(axis=1).to_numpy()
    z = np.full(net.size, np.nan)
    for i in range(net.size):
        past = net[:i][avail[:i] <= avail[i]][-WINDOW:]
        if past.size >= MIN_HISTORY and past.std() > 0:
            z[i] = np.clip((net[i] - past.mean()) / past.std(), -1e6, 1e6)
    return pd.DataFrame({"z": z, "available_at": avail}, index=df.index)


ETF = {"ES": "SPY", "NQ": "QQQ", "GC": "GLD", "CL": "USO", "ZN": "IEF"}
HORIZON = 20


def forward_returns(close: pd.Series, available_at, horizon: int = HORIZON) -> np.ndarray:
    """available_at(공개 다음 거래일)의 다음 거래일 종가에 사서(보수적) horizon 거래일 뒤 종가. 값이 모자라면 NaN."""
    px = close.to_numpy(float)
    i = close.index.searchsorted(pd.DatetimeIndex(available_at), side="right")
    out = np.full(i.size, np.nan)
    ok = i + horizon < px.size
    # 가격 시작 전의 보고는 첫 종가에 몰리므로 버린다
    ok &= pd.DatetimeIndex(available_at) >= close.index[0]
    out[ok] = px[i[ok] + horizon] / px[i[ok]] - 1.0
    return out


def placebo_ic(z, fwd, min_shift: int = 52) -> tuple[float, float]:
    """(순위 IC, 원형 이동 플라시보의 단측 p: IC 가 이만큼 낮을 확률). 자기상관을 보존한다."""
    a = pd.Series(z, dtype=float).rank().to_numpy()
    b = pd.Series(fwd, dtype=float).rank().to_numpy()
    if np.ptp(a) == 0 or np.ptp(b) == 0:
        return float("nan"), 1.0
    ic = float(np.corrcoef(a, b)[0, 1])
    null = [np.corrcoef(np.roll(a, k), b)[0, 1] for k in range(min_shift, a.size - min_shift + 1)]
    if not null:
        raise ValueError("플라시보에 쓸 표본이 모자람")
    return ic, float((1 + sum(x <= ic for x in null)) / (1 + len(null)))


def ic_study(root: Path | None = None, prices: Path | None = None) -> dict:
    """H0038 (Tier A): 쏠림 z 가 높으면 뒤 20거래일 수익률이 낮은가. 주문과 연결하지 않는다."""
    prices = prices or Path(__file__).resolve().parent.parent / "market_data" / "cross_asset"
    out = {}
    for m, etf in ETF.items():
        close = pd.read_csv(prices / f"{etf}_.csv.gz", parse_dates=["time"], index_col="time")["close"]
        z = positioning_z(m, close.index[-1], root)
        df = pd.DataFrame({"z": z["z"], "at": z["available_at"],
                           "fwd": forward_returns(close, z["available_at"])}).dropna()
        df = df.drop_duplicates("at", keep="last")  # 지연 뒤 한꺼번에 공개된 묵은 보고는 최신 1건
        try:
            ic, p = placebo_ic(df["z"], df["fwd"])
        except ValueError:  # 한 시장의 표본 부족이 전체를 멈추지 않게
            ic, p = float("nan"), 1.0
        out[m] = {"etf": etf, "weeks": len(df), "ic": round(ic, 4) if np.isfinite(ic) else None, "p": round(p, 4),
                  "pass": bool(ic < 0 and p <= 0.05 / len(ETF))}
    return out


def main() -> int:
    today = pd.Timestamp.today().date()
    for m in data_lake.COT_MARKETS:
        try:
            z = positioning_z(m, today)["z"].dropna()
            print(f"{m}: 기준일 {z.index[-1].date()} z={z.iloc[-1]:+.2f} (표본 {len(z)}주, "
                  f"|z|>2 비율 {(z.abs() > 2).mean():.1%})")
        except (KeyError, IndexError, ValueError, FileNotFoundError) as e:
            print(f"{m}: 자료 없음 ({type(e).__name__})")
    return 0


def study_main() -> int:
    res = ic_study()
    path = Path(__file__).resolve().parent.parent / "docs" / "quant_research" / "cot_crowding_tier_a.json"
    path.write_text(json.dumps({"hypothesis": "H0038", "tier": "A", "horizon_days": HORIZON,
                                "revision_bias": True, "markets": res}, indent=1) + "\n")
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(study_main() if "--ic" in sys.argv else main())
