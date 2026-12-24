"""H0042: 월말 미국채 듀레이션 연장 흐름. 연구 전용, 주문 없음. 1회 실행.

사전등록: docs/quant_research/h0042_month_end_extension_prereg.json (실행 전에 작성, 결과에 해시 기록).
결과: data/research/h0042_month_end_extension_result.json (있으면 다시 돌리지 않는다).
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import data_lake  # noqa: E402
import experiments  # noqa: E402
import fees  # noqa: E402
from quant_core import validation_lab as vl  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CROSS = ROOT / "market_data" / "cross_asset"
PREREG = ROOT / "docs" / "quant_research" / "h0042_month_end_extension_prereg.json"
RESULT = ROOT / "data" / "research" / "h0042_month_end_extension_result.json"
ANN = 252
INSTRUMENTS = ("TLT", "IEF")
KS = (1, 2, 3, 5)
PRIMARY = "TLT_k3"
CRISES = {"q4_2018": ("2018-10-01", "2018-12-24"), "covid_2020_03": ("2020-02-20", "2020-03-23"),
          "rates_2022": ("2022-01-03", "2022-10-31"), "svb_2023_03": ("2023-03-01", "2023-03-31"),
          "tariff_2025_04": ("2025-04-01", "2025-04-30")}
TIER_B = ("1976-01-01", "2015-12-31")


def window_mask(dates: pd.DatetimeIndex, k: int) -> np.ndarray:
    """held[t]: t 가 '완결된' 달의 마지막 k 세션 안에 있다(수익 t-1 종가→t 종가를 보유).

    마지막 거래일 판정은 다음 행이 다른 달이면 참. 표본 끝 달은 진짜 월말을 모르므로 거래하지 않는다.
    진입 세션(마지막-k)이 표본 안에 없으면 그 달은 거래하지 않는다."""
    n = len(dates)
    month = dates.to_period("M")
    held = np.zeros(n, bool)
    for i in range(n - 1):
        if month[i + 1] != month[i]:          # i = 완결된 달의 마지막 거래일
            entry = i - k
            if entry >= 0 and month[entry] == month[i]:
                held[entry + 1:i + 1] = True
    return held


def simulate(close: pd.Series, rf: pd.Series, k: int, cost_mult: float = 1.0, r: dict | None = None) -> dict:
    """전략 일수익. 보유일은 상품 수익, 아니면 rf. 진입 비용은 진입 세션 종가에, 청산 비용은 마지막 세션 종가에."""
    r = r or fees.rates()
    buy = (r["commission_rate"] + r["slippage_rate"]) * cost_mult
    sell = (r["commission_rate"] + r["slippage_rate"] + r["sec_fee_rate"]) * cost_mult
    px = close.to_numpy(float)
    ret = np.zeros(len(px))
    ret[1:] = px[1:] / px[:-1] - 1
    held = window_mask(close.index, k)
    rfa = rf.reindex(close.index).to_numpy(float)
    out = np.where(held, ret, rfa)
    out[0] = rfa[0]
    entries = np.flatnonzero(held[1:] & ~held[:-1]) + 1     # 첫 보유 세션
    exits = np.flatnonzero(held[:-1] & ~held[1:])           # 마지막 보유 세션
    out[entries - 1] -= buy
    out[exits] -= sell
    events = [float(np.prod(1 + ret[a:b + 1]) - 1 - rfa[a:b + 1].sum()) for a, b in zip(entries, exits)]
    return {"ret": out, "held": held, "events": np.array(events), "n_events": len(entries)}


def rf_daily(index: pd.DatetimeIndex) -> pd.Series:
    """DTB3(연 %)를 당일 이전에 공시된(available_at < 날짜) 마지막 값으로, 거래일 단위로 일할."""
    df = data_lake.load_series("fred.DTB3").dropna(subset=["value"])
    avail = pd.to_datetime(df["available_at"]).to_numpy()
    vals = df["value"].to_numpy(float)
    order = np.argsort(avail, kind="stable")
    avail, vals = avail[order], vals[order]
    j = np.searchsorted(avail, index.to_numpy(), side="left") - 1
    return pd.Series(np.where(j >= 0, vals[np.maximum(j, 0)] / 100 / ANN, 0.0), index=index)


def load_close(sym: str) -> pd.Series:
    df = pd.read_csv(CROSS / f"{sym}_.csv.gz", parse_dates=["time"]).dropna(subset=["close"])
    return df.set_index("time")["close"].astype(float).sort_index()


def performance(r: np.ndarray, rf: np.ndarray) -> dict:
    ex = r - rf
    curve = np.cumprod(1 + r)
    peak = np.maximum.accumulate(np.maximum(curve, 1.0))
    return {"cagr": round(float(curve[-1] ** (ANN / len(r)) - 1), 5),
            "ann_excess_mean": round(float(ex.mean() * ANN), 5),
            "excess_sharpe": round(vl.sharpe(ex) * math.sqrt(ANN), 3),
            "max_drawdown": round(float((curve / peak - 1).min()), 5),
            "worst_day": round(float(r.min()), 5)}


def t_stat(x: np.ndarray, lags: int = 1) -> float:
    """Newey-West t (평균/표준오차)."""
    x = np.asarray(x, float)
    n = len(x)
    z = x - x.mean()
    s = z @ z / n
    for L in range(1, lags + 1):
        s += 2 * (1 - L / (lags + 1)) * (z[L:] @ z[:-L]) / n
    return float(x.mean() / math.sqrt(s / n)) if s > 0 else 0.0


def crisis(dates: pd.DatetimeIndex, r: np.ndarray) -> dict:
    out = {}
    for name, (a, b) in CRISES.items():
        m = (dates >= a) & (dates <= b)
        if m.any():
            out[name] = {"days": int(m.sum()), "return": round(float(np.prod(1 + r[m]) - 1), 5),
                         "worst_day": round(float(r[m].min()), 5)}
    return out


def tier_b() -> dict:
    """진단 전용: DGS10 par 채권 근사 수익률, 비용 없음."""
    from h0041_confirm import bond_returns
    y = data_lake.load_series("fred.DGS10").set_index("date")["value"].dropna()
    y.index = pd.to_datetime(y.index)
    b = bond_returns(y).loc[TIER_B[0]:TIER_B[1]]
    px = (1 + b).cumprod()
    rf = rf_daily(px.index)
    sim = simulate(px, rf, 3, cost_mult=0.0)
    ex = b.to_numpy() - rf.to_numpy()
    held = sim["held"]
    return {"sample": list(TIER_B), "events": sim["n_events"],
            "window_excess_bps_per_event": round(float(sim["events"].mean()) * 1e4, 2),
            "window_t_hac1": round(t_stat(sim["events"]), 2),
            "other_days_excess_bps_per_3days": round(float(ex[~held].mean()) * 3e4, 2),
            "note": "비용 없음, 근사 채권, 판정 미사용"}


def run(record: bool = True) -> dict:
    prereg_hash = hashlib.sha256(PREREG.read_bytes()).hexdigest()
    prior = int(experiments.summary()["tried"])
    close = {s: load_close(s) for s in INSTRUMENTS}
    idx = close["TLT"].index.intersection(close["IEF"].index)
    rf = rf_daily(idx)
    rfa = rf.to_numpy()
    nets, table = {}, {}
    for s in INSTRUMENTS:
        for k in KS:
            name = f"{s}_k{k}"
            c = close[s].reindex(idx)
            a, b2, g = simulate(c, rf, k), simulate(c, rf, k, 2.0), simulate(c, rf, k, 0.0)
            nets[name] = a["ret"]
            table[name] = {**performance(a["ret"], rfa), "cost_2x": performance(b2["ret"], rfa),
                           "gross": performance(g["ret"], rfa), "events": a["n_events"],
                           "gross_event_excess_bps": round(float(g["events"].mean()) * 1e4, 2),
                           "gross_event_t": round(t_stat(g["events"]), 2)}
    names = list(nets)
    matrix = np.column_stack([nets[n] - rfa for n in names])
    ex = nets[PRIMARY] - rfa
    cut = int(len(ex) * 0.8)
    n_trials = max(1, prior + len(names))
    stats = {"dsr_raw": vl.deflated_sharpe(ex, n_trials=n_trials), "dsr_raw_trials": n_trials,
             "dsr_effective": vl.dsr_effective(ex, matrix), "n_eff": vl.effective_trials(matrix),
             "pbo": vl.pbo(matrix), "spa_p": vl.hansen_spa(matrix)["p_value"],
             "net_excess_sharpe": table[PRIMARY]["excess_sharpe"],
             "net_excess_sharpe_2x_cost": table[PRIMARY]["cost_2x"]["excess_sharpe"],
             "gross_excess_sharpe": table[PRIMARY]["gross"]["excess_sharpe"],
             "last20pct_excess_sharpe": vl.sharpe(ex[cut:]) * math.sqrt(ANN),
             "last20pct_from": str(idx[cut].date())}
    cr = crisis(idx, nets[PRIMARY])
    worst = min((c["return"] for c in cr.values()), default=None)
    gates = {"dsr_raw": stats["dsr_raw"] >= 0.95, "dsr_effective": stats["dsr_effective"] >= 0.95,
             "pbo": stats["pbo"] <= 0.2, "spa": stats["spa_p"] <= 0.05,
             "cost_2x": stats["net_excess_sharpe_2x_cost"] > 0, "last20pct": stats["last20pct_excess_sharpe"] > 0,
             "crisis": worst is not None and worst >= -0.03}
    gates = {k: bool(v) for k, v in gates.items()}
    verdict = "RESEARCH_ONLY" if all(gates.values()) else "REJECTED"
    if record:
        for n in names:
            experiments.log(f"research_h0042_month_end_ext:{n}", 1, [],
                            f"{verdict} net_sharpe={table[n]['excess_sharpe']} primary={n == PRIMARY}")
    return {"hypothesis": "H0042", "prereg_sha256": prereg_hash, "verdict": verdict, "primary": PRIMARY,
            "period": [str(idx[0].date()), str(idx[-1].date())], "days": len(idx), "configs": table,
            "statistics": stats, "gates": gates, "crisis": cr, "tier_b_diagnostic": tier_b(),
            "costs": fees.rates(), "scope": "research only; no orders"}


def main() -> int:
    if RESULT.exists():
        print(f"이미 실행됨(1회 한정): {RESULT}")
        return 1
    res = run(record=True)
    RESULT.write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: res[k] for k in ("verdict", "statistics", "gates", "crisis", "tier_b_diagnostic")},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
