"""H0040 (Tier A 탐색): 신용(HYG-IEF)이 SPY 를 선행하는가. 주문과 연결하지 않는다.

y 가 겹치는 5일 라벨이라 dml 은 lags=0 (y 의 시차를 통제에 넣으면 미래가 섞인다).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from quant_core.causal_stats import dml_partial_linear  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
H = 5


def frame(cause: pd.Series, effect: pd.Series) -> pd.DataFrame:
    """cause·effect 는 종가. d = cause 의 t 일 수익, y = effect 의 t+1 종가 이후 H 일 수익."""
    r = effect.pct_change()
    return pd.DataFrame({
        "d": cause.pct_change(), "y": effect.shift(-(H + 1)) / effect.shift(-1) - 1,
        "r1": r, "r5": effect.pct_change(5), "r21": effect.pct_change(21),
        "vol": r.rolling(21).std()}).dropna()


def estimate(df: pd.DataFrame) -> dict:
    res = dml_partial_linear(df["y"].to_numpy(), df["d"].to_numpy(),
                             df[["r1", "r5", "r21", "vol"]].to_numpy(), gap=H + 1, lags=0, label_horizon=H)
    return {"theta": round(res["theta"], 4), "se": round(res["se"], 4),
            "p_two_sided": round(res["p"], 4), "n": res["n"],
            "small_sample": res["small_sample"]}


def main() -> int:
    px = {s: pd.read_csv(ROOT / "market_data" / "cross_asset" / f"{s}_.csv.gz",
                         parse_dates=["time"], index_col="time")["close"] for s in ("HYG", "IEF", "SPY")}
    px = pd.DataFrame(px).dropna()
    credit = (1 + px["HYG"].pct_change() - px["IEF"].pct_change()).fillna(1).cumprod()
    fwd = estimate(frame(credit, px["SPY"]))
    rev = estimate(frame(px["SPY"], credit))
    ok = not fwd["small_sample"] and fwd["theta"] > 1.645 * fwd["se"] and fwd["p_two_sided"] / 2 <= 0.05 and not (rev["p_two_sided"] <= fwd["p_two_sided"])
    res = {"hypothesis": "H0040", "tier": "A", "horizon_days": H, "credit_to_spy": fwd,
           "placebo_spy_to_credit": rev, "pass": bool(ok)}
    (ROOT / "docs" / "quant_research" / "credit_lead_tier_a.json").write_text(json.dumps(res, indent=1) + "\n")
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
