"""H0043: 미국채 10·30년물 입찰 주기 양보. 연구 전용, 주문 없음. 1회 실행.

사전등록: docs/quant_research/h0043_auction_cycle_prereg.json (실행 전에 작성, 결과에 해시 기록).
결과: data/research/h0043_auction_cycle_result.json (있으면 다시 돌리지 않는다).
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
import experiments  # noqa: E402
import fees  # noqa: E402
import research_month_end_extension as me  # noqa: E402
from quant_core import validation_lab as vl  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PREREG = ROOT / "docs" / "quant_research" / "h0043_auction_cycle_prereg.json"
RESULT = ROOT / "data" / "research" / "h0043_auction_cycle_result.json"
CACHE = ROOT / "data" / "research" / "treasury_auctions_10y30y.json"
API = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/auctions_query"
TERMS = ("10-Year", "30-Year")
K = 5


def _download() -> list[dict]:
    import requests
    rows, page = [], 1
    while True:
        r = requests.get(API, timeout=60, headers={"User-Agent": "research-client/1.0"}, params={
            "filter": f"original_security_term:in:({','.join(TERMS)})",
            "fields": "cusip,security_type,original_security_term,announcemt_date,auction_date,"
                      "inflation_index_security,floating_rate",
            "sort": "auction_date", "page[size]": 1000, "page[number]": page})
        r.raise_for_status()
        j = r.json()
        rows += j["data"]
        if page >= int(j["meta"]["total-pages"]):
            return rows
        page += 1


def fetch_auctions(cache: Path = CACHE, download=_download) -> list[dict]:
    if not cache.exists():
        rows = download()
        if not rows:
            raise RuntimeError("BLOCKED: 입찰 자료 없음")
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows), encoding="utf-8")
        tmp.replace(cache)
    return json.loads(cache.read_text(encoding="utf-8"))


def clean(rows: list[dict]) -> pd.DataFrame:
    """명목 10·30년물만. 공고일·입찰일이 없거나 공고가 입찰보다 늦으면 버린다."""
    df = pd.DataFrame(rows)
    df = df[df["original_security_term"].isin(TERMS) & df["security_type"].isin(["Note", "Bond"])
            & (df["inflation_index_security"] != "Yes") & (df["floating_rate"] != "Yes")]
    df = df.assign(auction=pd.to_datetime(df["auction_date"], errors="coerce"),
                   announce=pd.to_datetime(df["announcemt_date"], errors="coerce")).dropna(subset=["auction", "announce"])
    df = df[df["announce"] <= df["auction"]]
    return df[["auction", "announce"]].sort_values("auction").reset_index(drop=True)


def events(dates: pd.DatetimeIndex, auctions: pd.DataFrame, k: int = K) -> list[dict]:
    """월별 사건. 수익 r[t] 는 t-1 종가→t 종가. pre = r[pre_start+1..a], post = r[b+1..b+k]."""
    out = []
    for _, g in auctions.groupby(auctions["auction"].dt.to_period("M")):
        first, last = g.iloc[0], g.iloc[-1]
        a, b = dates.searchsorted(first["auction"]), dates.searchsorted(last["auction"])
        if b + k >= len(dates) or dates[a] != first["auction"] or dates[b] != last["auction"]:
            continue
        known = dates.searchsorted(first["announce"])      # 공고일(또는 그 뒤 첫 거래일) 종가부터
        start = max(a - k, known)
        if a - k < 0 or start >= a:
            continue
        out.append({"a": int(a), "b": int(b), "pre_start": int(start)})
    return out


def simulate(close: pd.Series, rf: pd.Series, ev: list[dict], cost_mult: float = 1.0, r: dict | None = None) -> dict:
    """사후 창만 보유. 진입 비용은 진입 세션 종가에, 청산 비용은 마지막 보유 세션에."""
    r = r or fees.rates()
    buy = (r["commission_rate"] + r["slippage_rate"]) * cost_mult
    sell = (r["commission_rate"] + r["slippage_rate"] + r["sec_fee_rate"]) * cost_mult
    px = close.to_numpy(float)
    ret = np.zeros(len(px))
    ret[1:] = px[1:] / px[:-1] - 1
    rfa = rf.reindex(close.index).to_numpy(float)
    held = np.zeros(len(px), bool)
    for e in ev:
        held[e["b"] + 1:e["b"] + K + 1] = True
    out = np.where(held, ret, rfa)
    out[np.flatnonzero(held[1:] & ~held[:-1])] -= buy         # 첫 보유 세션의 전날
    out[np.flatnonzero(held & ~np.r_[held[1:], False])] -= sell
    ex = ret - rfa
    spread = np.array([ex[e["b"] + 1:e["b"] + K + 1].sum() - ex[e["pre_start"] + 1:e["a"] + 1].sum() for e in ev])
    pre = np.array([ex[e["pre_start"] + 1:e["a"] + 1].sum() for e in ev])
    post = np.array([ex[e["b"] + 1:e["b"] + K + 1].sum() for e in ev])
    return {"ret": out, "held": held, "spread": spread, "pre": pre, "post": post}


def event_stats(sim: dict) -> dict:
    return {"events": len(sim["spread"]),
            "pre_excess_bps": round(float(sim["pre"].mean()) * 1e4, 2),
            "post_excess_bps": round(float(sim["post"].mean()) * 1e4, 2),
            "spread_bps": round(float(sim["spread"].mean()) * 1e4, 2),
            "spread_t_hac1": round(me.t_stat(sim["spread"]), 2)}


def diagnostic(auctions: pd.DataFrame) -> dict:
    """진단 전용: DGS10 par 채권 근사, 비용 없음."""
    import data_lake
    from h0041_confirm import bond_returns
    y = data_lake.load_series("fred.DGS10").set_index("date")["value"].dropna()
    y.index = pd.to_datetime(y.index)
    b = bond_returns(y)
    out = {}
    for name, (lo, hi) in {"1980_2012": ("1980-01-01", "2012-12-31"), "2013_on": ("2013-01-01", None)}.items():
        px = (1 + b.loc[lo:hi]).cumprod()
        out[name] = event_stats(simulate(px, me.rf_daily(px.index), events(px.index, auctions), 0.0))
    return out


def run(record: bool = True) -> dict:
    prereg_hash = hashlib.sha256(PREREG.read_bytes()).hexdigest()
    prior = int(experiments.summary()["tried"])
    auctions = clean(fetch_auctions())
    close = me.load_close("TLT")
    idx = close.index
    rf = me.rf_daily(idx)
    rfa = rf.to_numpy()
    ev = events(idx, auctions)
    a, b2, g = (simulate(close, rf, ev, m) for m in (1.0, 2.0, 0.0))
    ex = a["ret"] - rfa
    cut = int(len(ex) * 0.8)
    n_trials = prior + 1
    table = {**me.performance(a["ret"], rfa), "cost_2x": me.performance(b2["ret"], rfa),
             "gross": me.performance(g["ret"], rfa), **event_stats(a)}
    stats = {"dsr_raw": vl.deflated_sharpe(ex, n_trials=n_trials), "dsr_raw_trials": n_trials,
             "spa_p": vl.hansen_spa(ex[:, None])["p_value"],
             "net_excess_sharpe": table["excess_sharpe"],
             "net_excess_sharpe_2x_cost": table["cost_2x"]["excess_sharpe"],
             "gross_excess_sharpe": table["gross"]["excess_sharpe"],
             "last20pct_excess_sharpe": vl.sharpe(ex[cut:]) * math.sqrt(me.ANN),
             "last20pct_from": str(idx[cut].date())}
    cr = me.crisis(idx, a["ret"])
    worst = min((c["return"] for c in cr.values()), default=None)
    gates = {"primary_stat": a["spread"].mean() > 0 and me.t_stat(a["spread"]) >= 2.0,
             "dsr_raw": stats["dsr_raw"] >= 0.95, "spa": stats["spa_p"] <= 0.05,
             "cost_2x": stats["net_excess_sharpe_2x_cost"] > 0, "last20pct": stats["last20pct_excess_sharpe"] > 0,
             "crisis": worst is not None and worst >= -0.03}
    gates = {k: bool(v) for k, v in gates.items()}
    verdict = "RESEARCH_ONLY" if all(gates.values()) else "REJECTED"
    diag = diagnostic(auctions)
    if record:
        experiments.log("research_h0043_auction_cycle:TLT_post5", 1, [],
                        f"{verdict} net_sharpe={table['excess_sharpe']} primary=True")
    return {"hypothesis": "H0043", "prereg_sha256": prereg_hash,
            "auctions_sha256": hashlib.sha256(CACHE.read_bytes()).hexdigest(), "verdict": verdict,
            "primary": "TLT_post5", "period": [str(idx[0].date()), str(idx[-1].date())], "days": len(idx),
            "configs": {"TLT_post5": table}, "statistics": stats, "gates": gates, "crisis": cr,
            "tier_b_diagnostic": diag, "costs": fees.rates(), "scope": "research only; no orders"}


def main() -> int:
    if RESULT.exists():
        print(f"이미 실행됨(1회 한정): {RESULT}")
        return 1
    res = run(record=True)
    RESULT.write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: res[k] for k in ("verdict", "configs", "statistics", "gates", "crisis", "tier_b_diagnostic")},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
