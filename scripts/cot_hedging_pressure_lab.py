"""H0045: 원자재 헤지 압력 프리미엄(CFTC COT). 사전 등록, 연구 전용, 주문 없음, 1회 실행.

상대방: 가격 위험을 넘기려고 투기자에게 프리미엄을 내는 상업 헤저(생산자·가공업자).
아래 명세는 수익률을 계산하기 전에 고정했다. 결과를 본 뒤에는 버그 외에 바꾸지 않는다.

자료: CFTC 선물 전용 레거시 COT 연도별 zip(cftc.gov/files/dea/history/deacot{연도}.zip), ETF 일 종가(yfinance Adj Close).
유니버스: USO UNG GLD SLV CPER CORN SOYB WEAT PPLT PALL. 선물 연속 계약은 쓰지 않는다.
신호: (상업 매도 - 상업 매수)/(매수+매도) 의 직전 52개 보고 평균(48개 이상). 주 1회 횡단면 순위,
  상위 1/3 매수·하위 1/3 공매도(N//3, N>=6), 달러 중립, 총노출 1(다리당 0.5, 동일가중). 설정은 하나(HP52).
시점: 화요일 기준 보고는 금요일 공표. 다음 월요일(휴장이면 다음 거래일) 종가에 체결, 수익은 그다음 날부터.
  기준일-1 ~ 기준일+4 에 연방 휴일이 있으면 거래일 하루를 더 늦춘다.
  공표 지연 구간(DELAYED)의 보고는 신호에 쓰지 않고 비중을 그대로 둔다(체결 없음).
비용: 편도 15bp(왕복 30bp), 공매도 대차 연 200bp. 2배 비용 사례는 둘 다 2배.
판정 수익: 달러 중립이라 w·r - 비용 - 대차료가 무위험 초과수익이다. 연 252일.
관문: DSR(raw: 장부 누적 시행+1, effective: N_eff)>=0.95, SPA<=0.05, 2배비용 샤프>0, 마지막 20%>0,
  위기 구간 수익>=-3%, e-value>=20(bound 0.10). PBO 는 설정이 하나라 계산할 수 없어 null 로 보고하고 관문에서 뺀다.
최선의 판정은 RESEARCH_ONLY 이다.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import sys
import zipfile
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
from pandas.tseries.holiday import USFederalHolidayCalendar

sys.path.insert(0, str(Path(__file__).resolve().parent))
import experiments  # noqa: E402
import research_month_end_extension as me  # noqa: E402
from quant_core import anytime_valid  # noqa: E402
from quant_core import validation_lab as vl  # noqa: E402
from quant_core.cost_models import HARSH_ONE_WAY_BPS  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "research" / "cot"
PRICES = CACHE / "etf_adj_close.csv.gz"
RESULT = ROOT / "data" / "research" / "cot_hedging_result.json"
URL = "https://www.cftc.gov/files/dea/history/deacot{year}.zip"
YEARS = range(2005, 2027)
# ETF -> CFTC 계약 코드(NYMEX·COMEX·CBOT)
CONTRACTS = {"USO": "067651", "UNG": "023651", "GLD": "088691", "SLV": "084691", "CPER": "085692",
             "CORN": "002602", "SOYB": "005602", "WEAT": "001602", "PPLT": "076651", "PALL": "075651"}
WINDOW, MIN_OBS, MIN_NAMES, PRIMARY = 52, 48, 6, "HP52"
ONE_WAY, BORROW, ANN, EBOUND = HARSH_ONE_WAY_BPS / 1e4, 0.02, 252, 0.10
# 보고 기준일 구간: 셧다운(2013, 2018-19, 2025)과 2023 ION 사고의 지연·소급 공표
DELAYED = (("2013-10-01", "2013-11-05"), ("2018-12-18", "2019-03-05"),
           ("2023-01-31", "2023-03-14"), ("2025-09-30", "2026-01-27"))
HYPOTHESIS = {"statement": "상업 헤저의 순매도 압력(52주 평균)이 큰 원자재 ETF 를 사고 작은 것을 공매도하면 비용 후 초과수익이 난다",
              "name": "COT 헤지 압력 프리미엄",
              "mechanism": "가격 위험을 넘기는 상업 헤저가 반대편 투기자에게 위험 프리미엄을 지급"}


def fetch_cot() -> None:
    import requests
    CACHE.mkdir(parents=True, exist_ok=True)
    for y in YEARS:
        path = CACHE / f"deacot{y}.zip"
        if path.exists():
            continue
        r = requests.get(URL.format(year=y), timeout=90, headers={"User-Agent": "research-client/1.0"})
        r.raise_for_status()
        if not zipfile.is_zipfile(io.BytesIO(r.content)):
            raise RuntimeError(f"BLOCKED: {y} COT zip 이 아니다")
        path.write_bytes(r.content)


def fetch_prices() -> None:
    import yfinance as yf
    if PRICES.exists():
        return
    px = yf.download(list(CONTRACTS), period="max", auto_adjust=False, progress=False, threads=4)["Adj Close"]
    missing = [s for s in CONTRACTS if s not in px or px[s].count() < 252]
    if missing:
        raise RuntimeError(f"BLOCKED: 가격 자료 없음 {missing}")
    CACHE.mkdir(parents=True, exist_ok=True)
    px.index.name = "date"
    px.to_csv(PRICES)


def parse_cot(frames: list[pd.DataFrame]) -> pd.DataFrame:
    """행=보고 기준일, 열=ETF, 값=(상업 매도-매수)/(매수+매도)."""
    df = pd.concat(frames, ignore_index=True)
    df.columns = [c.strip() for c in df.columns]
    code = df["CFTC Contract Market Code"].astype(str).str.strip()
    lo = pd.to_numeric(df["Commercial Positions-Long (All)"], errors="coerce")
    sh = pd.to_numeric(df["Commercial Positions-Short (All)"], errors="coerce")
    out = pd.DataFrame({"date": pd.to_datetime(df["As of Date in Form YYYY-MM-DD"]),
                        "symbol": code.map({v: k for k, v in CONTRACTS.items()}),
                        "hp": (sh - lo) / (sh + lo).where(sh + lo > 0)}).dropna(subset=["symbol"])
    wide = out.drop_duplicates(["date", "symbol"], keep="last").pivot(index="date", columns="symbol", values="hp")
    return wide.reindex(columns=list(CONTRACTS)).sort_index()


def load_cot() -> pd.DataFrame:
    frames = []
    for y in YEARS:
        with zipfile.ZipFile(CACHE / f"deacot{y}.zip") as z:
            names = z.namelist()
            if len(names) != 1:
                raise RuntimeError(f"BLOCKED: {y} zip 구성이 예상과 다르다")
            frames.append(pd.read_csv(io.BytesIO(z.read(names[0])), dtype=str, low_memory=False))
    return parse_cot(frames)


def load_prices() -> pd.DataFrame:
    return pd.read_csv(PRICES, parse_dates=["date"], index_col="date").reindex(columns=list(CONTRACTS)).sort_index()


def signal(hp: pd.DataFrame) -> pd.DataFrame:
    """지연 구간을 뺀 보고의 직전 52개 평균. 각 행은 그 보고까지의 자료만 쓴다."""
    keep = np.ones(len(hp), bool)
    for lo, hi in DELAYED:
        keep &= ~((hp.index >= lo) & (hp.index <= hi))
    return hp[keep].rolling(WINDOW, min_periods=MIN_OBS).mean().where(hp[keep].notna())


def trade_index(asof: pd.Timestamp, dates: pd.DatetimeIndex, holidays: set) -> int | None:
    """체결 거래일의 위치. 자료 끝을 넘으면 None."""
    monday = asof + pd.Timedelta(days=4 - asof.weekday() + 3)
    i = int(dates.searchsorted(monday))
    if any((asof + pd.Timedelta(days=k)) in holidays for k in range(-1, 5)):
        i += 1
    return i if i < len(dates) else None


def weights(score: np.ndarray) -> np.ndarray:
    """점수(NaN=부적격) → 상위 1/3 매수, 하위 1/3 공매도. 총노출 1."""
    w = np.zeros(len(score))
    idx = np.flatnonzero(np.isfinite(score))
    if len(idx) < MIN_NAMES:
        return w
    order = idx[np.argsort(score[idx], kind="stable")]
    k = len(idx) // 3
    w[order[-k:]] = 0.5 / k
    w[order[:k]] = -0.5 / k
    return w


def targets(dates: pd.DatetimeIndex, hp: pd.DataFrame, listed: np.ndarray) -> dict[int, np.ndarray]:
    """{체결 위치: 목표 비중}. listed[i] 는 i 와 i-1 에 종가가 있는 종목."""
    if not len(dates):
        return {}
    hol = set(USFederalHolidayCalendar().holidays(start="2004-01-01", end="2027-12-31"))
    out = {}
    sig = signal(hp)
    for asof, row in zip(sig.index, sig.to_numpy(float)):
        i = trade_index(asof, dates, hol)
        if i is not None and i > 0:
            out[i] = weights(np.where(listed[i], row, np.nan))
    return out


def simulate(ret: np.ndarray, tgt: dict[int, np.ndarray], cost_mult: float = 1.0) -> dict:
    """t 종가에 목표 비중으로 바꾸고 t+1 부터 그 비중의 수익을 얻는다. 비중은 가격에 따라 흐른다."""
    n, k = ret.shape
    w = np.zeros(k)
    out, turnover = np.zeros(n), 0.0
    for t in range(n):
        gross = float(w @ ret[t])
        out[t] = gross - np.abs(w[w < 0]).sum() * BORROW * cost_mult / ANN
        w = w * (1 + ret[t]) / (1 + out[t])
        if t in tgt:
            traded = float(np.abs(tgt[t] - w).sum())
            turnover += traded
            out[t] -= traded * ONE_WAY * cost_mult
            w = tgt[t].copy()
    return {"ret": out, "turnover": turnover}


def _ann_sharpe(x: np.ndarray) -> float:
    return float(vl.sharpe(x) * math.sqrt(ANN))


def evaluate(hp: pd.DataFrame, px: pd.DataFrame, prior: int) -> dict:
    filled = px.ffill()
    ret = np.nan_to_num((filled / filled.shift(1) - 1).to_numpy(float), nan=0.0)
    if np.abs(ret).max() > 0.6:
        raise ValueError("BLOCKED: 일 수익률 60% 초과, 가격 자료 점검 필요")
    have = px.notna().to_numpy()
    listed = have & np.vstack([np.zeros((1, have.shape[1]), bool), have[:-1]])
    tgt = targets(px.index, hp, listed)
    start = min(i for i, w in tgt.items() if np.abs(w).sum() > 0)
    tgt = {i - start: w for i, w in tgt.items() if i >= start}
    ret, dates = ret[start:], px.index[start:]
    one, two, zero = (simulate(ret, tgt, m) for m in (1.0, 2.0, 0.0))
    ex = one["ret"]
    matrix = ex[:, None]
    cut = int(len(ex) * 0.8)
    rf0 = np.zeros(len(ex))
    table = {**me.performance(ex, rf0), "cost_2x": me.performance(two["ret"], rf0),
             "gross": me.performance(zero["ret"], rf0),
             "turnover_per_year": round(one["turnover"] / len(ex) * ANN, 2)}
    try:
        e = anytime_valid.e_process(ex, bound=EBOUND)
        evalue = {"final": float(e[-1]), "max": float(e.max()), "bound": EBOUND}
    except ValueError as err:             # bound 밖 손실: 값이 없으며 관문은 실패
        evalue = {"final": None, "max": None, "bound": EBOUND, "error": str(err)}
    worst_i = int(np.argmin(ex))
    stats = {"dsr_raw": vl.deflated_sharpe(ex, n_trials=prior + 1), "dsr_raw_trials": prior + 1,
             "dsr_effective": vl.dsr_effective(ex, matrix), "n_eff": vl.effective_trials(matrix),
             "pbo": None, "pbo_note": "설정 1개라 계산 불가",
             "spa_p": vl.hansen_spa(matrix)["p_value"],
             "net_sharpe": _ann_sharpe(ex), "net_sharpe_2x_cost": _ann_sharpe(two["ret"]),
             "gross_sharpe": _ann_sharpe(zero["ret"]),
             "in_sample_80_sharpe": _ann_sharpe(ex[:cut]), "last20pct_sharpe": _ann_sharpe(ex[cut:]),
             "last20pct_from": str(dates[cut].date()), "last20pct_ann_return": float(ex[cut:].mean() * ANN),
             "evalue": evalue, "worst_day": [str(dates[worst_i].date()), float(ex[worst_i])]}
    crises = me.crisis(dates, ex)
    worst = min((c["return"] for c in crises.values()), default=None)
    gates = {"dsr_raw": stats["dsr_raw"] >= 0.95, "dsr_effective": stats["dsr_effective"] >= 0.95,
             "spa": stats["spa_p"] <= 0.05, "cost_2x": stats["net_sharpe_2x_cost"] > 0,
             "last20pct": stats["last20pct_sharpe"] > 0, "crisis": worst is not None and worst >= -0.03,
             "evalue": evalue["final"] is not None and evalue["final"] >= 20}
    gates = {k: bool(v) for k, v in gates.items()}
    return {"verdict": "RESEARCH_ONLY" if all(gates.values()) else "REJECTED", "primary": PRIMARY,
            "period": [str(dates[0].date()), str(dates[-1].date())], "days": len(ex),
            "configs": {PRIMARY: table}, "statistics": stats, "gates": gates, "crisis": crises}


def register() -> str:
    import alpha_factory as af
    spec = {"declared": __doc__, "contracts": CONTRACTS, "window": WINDOW, "min_obs": MIN_OBS,
            "min_names": MIN_NAMES, "primary": PRIMARY, "one_way_cost": ONE_WAY, "borrow_annual": BORROW,
            "evalue_bound": EBOUND, "delayed": DELAYED}
    return af.register_presets({"H0045": {**HYPOTHESIS, "spec": spec}}, "scripts/cot_hedging_pressure_lab.py",
                               "human:cot_hedging_pressure_lab")["H0045"]


def run(out: Path = RESULT) -> dict:
    import alpha_factory as af
    if out.exists():
        raise SystemExit(f"이미 평가했다(한 번만 실행): {out}")
    code_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    hid = register()                      # 수익률 계산 전에 등록
    fetch_cot()
    fetch_prices()
    hp, px = load_cot(), load_prices()
    px = px[px.index < pd.Timestamp(date.today())]
    absent = [s for s in CONTRACTS if hp[s].count() < WINDOW]
    if absent:
        raise RuntimeError(f"BLOCKED: COT 계약 자료 부족 {absent}")
    res = evaluate(hp, px, int(experiments.summary()["tried"]))
    table = res["configs"][PRIMARY]
    experiments.log(f"cot_hedging_pressure:{PRIMARY}", 1, [],
                    f"{res['verdict']} excess_sharpe={table['excess_sharpe']}")
    res = {"generated_at": datetime.now().isoformat(timespec="seconds"), "scope": "research only; no orders",
           "hypothesis": hid, "label": "H0045", "code_sha256": code_hash, "declared_spec": __doc__,
           "data": {"cot_reports": [str(hp.index[0].date()), str(hp.index[-1].date())],
                    "prices_from": {s: str(px[s].first_valid_index().date()) for s in CONTRACTS},
                    "prices_sha256": hashlib.sha256(PRICES.read_bytes()).hexdigest()},
           **res,
           "limits": ["COT 파일은 정정 반영본(당시 공표값과 다를 수 있음)", "현재 상장 ETF 를 고른 유니버스(선택·생존 편향)",
                      "선물형 ETF 는 롤 비용 포함, 금속 현물형 ETF 와 섞임", "대차 가능 여부·실제 요율 미확인",
                      "공표 지연 구간은 사후에 알게 된 날짜로 제외"]}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1, allow_nan=False, default=float), encoding="utf-8")
    h = next(x for x in af.load() if x["id"] == hid)
    if res["verdict"] == "REJECTED" and h.get("status") == "specified":
        failed = ", ".join(g for g, v in res["gates"].items() if not v)
        af.reject(h, f"{PRIMARY} 초과샤프 {table['excess_sharpe']}: 미달 {failed}", "gauntlet")
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=("register", "run"))
    if ap.parse_args().step == "register":
        print(register())
    else:
        res = run()
        print(json.dumps({k: res[k] for k in ("hypothesis", "verdict", "period", "days", "gates", "data")},
                         ensure_ascii=False))
        print(json.dumps({"table": res["configs"][PRIMARY], "stats": res["statistics"], "crisis": res["crisis"]},
                         ensure_ascii=False, default=float))
