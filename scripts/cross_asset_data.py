"""교차자산(ETF)·지수·CME 선물·NYSE 대형주 일봉을 market_data/ 아래에 저장한다. 형식은 market_data.py 일봉과 같다.

  python scripts/cross_asset_data.py fetch [--refresh]

- 저장: market_data/cross_asset/(ETF), market_data/cme_futures/(선물 ES·NQ…, 지수 IRX·TNX·VIX·VIX3M), market_data/nyse_daily/(NYSE 주식)
- 실패한 종목은 건너뛰고, 폴더별 _coverage.json 에 확보 범위(시작·끝·봉 수)와 실패 목록을 남긴다. 값을 지어내 채우지 않는다.
- 한계: 선물은 Yahoo 근월 연결물(롤 조정 없음). NYSE 목록은 '지금의' 구성 종목을 손으로 고정한 것(생존 편향).
  0 이하 종가는 market_data.tidy 가 버린다(^IRX 의 0·음수 금리일 포함).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import market_data as md  # noqa: E402

BASE = md.BASE
PERIOD = "10y"
KINDS = ("cross_asset", "cme_futures", "nyse_daily")

ETFS = ("SPY QQQ IWM DIA TLT IEF SHY SGOV BIL GLD SLV DBC USO UUP HYG LQD EFA EEM "
        "XLK XLF XLE XLV XLI XLU XLP XLY XLB XLRE XLC SMH").split()
INDICES = ("^IRX", "^TNX", "^VIX", "^VIX3M")
FUTURES = ("ES=F", "NQ=F", "YM=F", "RTY=F", "GC=F", "CL=F", "ZB=F", "ZN=F")
NYSE = ("JPM V MA UNH XOM LLY JNJ PG HD CVX MRK ABBV KO BAC CRM ORCL TMO MCD ACN ABT DHR DIS WFC VZ PM IBM CAT GE NOW UBER "
        "GS MS RTX SPGI T NEE LOW UNP BLK PFE AXP SYK BSX C TJX SCHW BA DE LMT MDT BMY UPS CB PLD SO MO DUK CI ELV ICE SHW "
        "MCK ZTS CL EOG SLB BDX NOC ITW GD APH MMM PNC USB TFC COF FCX EMR NSC FDX GM F TGT HCA CVS NKE AON ECL WM PSA AMT "
        "SPG WELL DLR OXY COP PSX MPC VLO WMB").split()


def file_name(symbol: str) -> str:
    """Yahoo 기호 → 파일 이름. ES=F→ES, ^IRX→IRX."""
    s = str(symbol).upper()
    return s.lstrip("^").removesuffix("=F")


_INDEX_NAMES = tuple(file_name(s) for s in INDICES)


def groups() -> dict[str, dict[str, str]]:
    """폴더 → {파일 이름: Yahoo 기호}."""
    return {"cross_asset": {s: s for s in ETFS},
            "cme_futures": {file_name(s): s for s in FUTURES + INDICES},
            "nyse_daily": {s: s for s in NYSE}}


def coverage(names, folder: Path) -> dict:
    """디스크에 있는 종목의 {start, end, rows}. 없거나 읽지 못하면 뺀다."""
    out = {}
    for n in names:
        try:
            d = md.read(n, folder)
        except (OSError, ValueError, EOFError):
            continue
        if len(d):
            out[n] = {"start": d.index.min().strftime("%Y-%m-%d"), "end": d.index.max().strftime("%Y-%m-%d"), "rows": len(d)}
    return out


def fetch(refresh: bool = False, batch=None, sleep=time.sleep, say=print) -> dict:
    """모든 묶음을 받는다. 반환: {kind: {asked, saved, rows, failed, coverage}}."""
    batch = batch or md.yahoo_batch
    report = {}
    for kind, names in groups().items():
        folder = BASE / kind

        def mapped(group, interval, period, names=names):
            got = batch([names[n] for n in group], interval, period)
            return {n: got[names[n]] for n in group if names[n] in got}

        r = md.collect(list(names), folder, "1d", PERIOD, "%Y-%m-%d", refresh, batch=mapped, sleep=sleep, say=say)
        cov = coverage(names, folder)
        missing = [n for n in names if n not in cov]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "_coverage.json").write_text(json.dumps(
            {"at": datetime.now().isoformat(timespec="seconds"), "source": "Yahoo (조정주가)", "period": PERIOD,
             "failed": r["failed"], "missing": missing, "symbols": cov}, ensure_ascii=False, indent=1), encoding="utf-8")
        say(f"[{kind}] 확보 {len(cov)}/{len(names)}" + (f" · 없음: {', '.join(missing)}" if missing else ""))
        for n, c in cov.items():
            say(f"  {n}: {c['start']} ~ {c['end']} ({c['rows']}봉)")
        report[kind] = {**r, "coverage": cov}
    return report


def load(name: str, kind: str = "cross_asset") -> pd.DataFrame:
    """일봉 DataFrame(index=time; open..volume). 파일이 없으면 FileNotFoundError. 지수는 어느 kind 로 불러도 찾는다."""
    if kind not in KINDS:
        raise ValueError(f"kind 는 {KINDS} 중 하나")
    key = file_name(name)
    folder = BASE / kind
    if key in _INDEX_NAMES and not md.path_for(key, folder).exists():
        folder = BASE / "cme_futures"
    return md.read(key, folder)


def _close(name: str) -> pd.Series:
    return load(name, "cme_futures")["close"].dropna().sort_index()


def _asof(s: pd.Series, index, strict: bool) -> pd.Series:
    """index 의 각 날짜에 그날까지(strict 면 그 전날까지)의 마지막 관측값. 관측 전은 NaN(뒤 값으로 채우지 않는다)."""
    idx = s.index if index is None else pd.DatetimeIndex(index)
    pos = s.index.searchsorted(idx, side="left" if strict else "right") - 1
    vals = np.full(len(idx), np.nan)
    ok = pos >= 0
    vals[ok] = s.to_numpy(dtype=float)[pos[ok]]
    return pd.Series(vals, index=idx)


def risk_free(index=None, annual: bool = False) -> pd.Series:
    """^IRX(13주 T-bill, 연 %) → 무위험 수익률(소수). 날짜 t 의 값은 t 보다 앞선 마지막 종가만 쓴다. 기본은 일간(연/252)."""
    r = _asof(_close("IRX"), index, strict=True) / 100.0
    return (r if annual else r / 252.0).rename("rf")


def term_spread(index=None) -> pd.Series:
    """10년 − 3개월 금리차(%p, ^TNX − ^IRX). 날짜 t 의 값은 t 종가까지 쓰므로 매매 신호로 쓸 때는 하루 미뤄야 한다."""
    s = (_close("TNX") - _close("IRX")).dropna()
    return _asof(s, index, strict=False).rename("term_10y_3m")


def vix_ratio(index=None) -> pd.Series:
    """VIX / VIX3M (1 초과 = 기간구조 역전). 날짜 t 의 값은 t 종가까지 쓴다."""
    s = (_close("VIX") / _close("VIX3M")).replace([np.inf, -np.inf], np.nan).dropna()
    return _asof(s, index, strict=False).rename("vix_vix3m")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["fetch"])
    ap.add_argument("--refresh", action="store_true", help="이미 받은 종목도 다시")
    a = ap.parse_args(argv)
    rep = fetch(a.refresh)
    print({k: {"확보": len(v["coverage"]), "실패": len(v["failed"])} for k, v in rep.items()})
    return 0 if any(v["coverage"] for v in rep.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
