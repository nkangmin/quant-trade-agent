"""실호가(Tardis 공개 표본) MLOFI 표본외 진단. 주문·네트워크 없음. 결과: data/research/lob_real_result.json

받기: fetch_market_data.py --lob-sample 2026-09-01 ...  →  실행: python scripts/lob_real_eval.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import experiments  # noqa: E402
from common import DATA, save_json  # noqa: E402
from quant_core.lob_microstructure import level_ofi, purged_walk_forward  # noqa: E402

WINDOWS, HORIZONS, BIN_US = (1, 10, 60), (1, 10), 1_000_000
# 왕복 수수료 가정(bp): Binance USDT-M 일반 등급 근사. 스프레드·충격 제외라 낙관적이다.
ROUND_TRIP_BPS = {"maker": 4.0, "taker": 10.0}


def bin_book(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """이벤트 호가 → 1초 격자의 (특징, 중간가). 행 t 는 t초 끝까지의 이벤트만 쓴다."""
    cols = {k: df[[f"{s}[{i}].{f}" for i in range(5)]].to_numpy(float)
            for k, s, f in (("bp", "bids", "price"), ("bq", "bids", "amount"),
                            ("ap", "asks", "price"), ("aq", "asks", "amount"))}
    e = np.nan_to_num(level_ofi(cols["bp"], cols["bq"], cols["ap"], cols["aq"]))
    sec = df["local_timestamp"].to_numpy(np.int64) // BIN_US
    idx = pd.RangeIndex(sec[0], sec[-1] + 1)
    ofi = pd.DataFrame(e).groupby(sec).sum().reindex(idx, fill_value=0.0)
    last = pd.DataFrame({"mid": (cols["bp"][:, 0] + cols["ap"][:, 0]) / 2,
                         "depth": ((cols["bq"] + cols["aq"]) / 2).mean(axis=1)}).groupby(sec).last()
    last = last.reindex(idx).ffill()
    X = np.hstack([(ofi.rolling(w).sum().div(last["depth"].rolling(w).mean(), axis=0)).to_numpy()
                   for w in WINDOWS])
    return X, last["mid"].to_numpy()


def evaluate(X: np.ndarray, mid: np.ndarray, horizon: int, latency: int) -> dict:
    """신호 시각 t, 체결은 t+latency 초의 중간가. 상위 10% |예측| 의 방향 수익(bp, 비용 전)."""
    n = len(mid) - latency
    Xl, ml = X[:n], mid[latency:]
    wf = purged_walk_forward(Xl, ml, horizon, embargo=max(WINDOWS))
    pred = wf["pred"]
    m = np.flatnonzero(np.isfinite(pred[:-horizon]))
    gross = np.sign(pred[m]) * (ml[m + horizon] / ml[m] - 1) * 1e4
    # 문턱은 표본외 예측 분포에서 사후에 정한 것이라 진단값이며 매매 성과가 아니다.
    top = np.abs(pred[m]) >= np.quantile(np.abs(pred[m]), 0.9)
    return {"horizon_s": horizon, "latency_s": latency, "r2_oos": wf["r2_oos"], "n_oos": wf["n_oos"],
            "gross_bps_all": float(gross.mean()), "gross_bps_top10": float(gross[top].mean())}


def main() -> int:
    files = sorted((DATA / "lake" / "tardis").glob("*.csv.gz"))
    if not files:
        print("자료 없음: fetch_market_data.py --lob-sample 로 먼저 받으세요")
        return 1
    days = {}
    for f in files:
        X, mid = bin_book(pd.read_csv(f))
        days[f.name.split(".")[0]] = [evaluate(X, mid, h, lat) for h in HORIZONS for lat in (0, 1)]
    best = max(r["gross_bps_top10"] for rows in days.values() for r in rows if r["latency_s"])
    out = {"source": "Tardis binance-futures book_snapshot_5 (매월 1일 공개 표본)", "round_trip_bps": ROUND_TRIP_BPS,
           "days": days, "best_gross_bps_top10_latency1": best,
           "verdict": "REJECTED" if best <= ROUND_TRIP_BPS["maker"] else "NEEDS_EXECUTION_STUDY"}
    save_json(DATA / "research" / "lob_real_result.json", out)
    experiments.log("lob_real_mlofi", len(days) * len(HORIZONS), [], f"{out['verdict']} best_top10_bps={best:.3f}")
    print(pd.DataFrame([{"day": d, **r} for d, rows in days.items() for r in rows]).to_string(index=False))
    print(out["verdict"], f"{best:.3f}bp")
    return 0


if __name__ == "__main__":
    sys.exit(main())
