"""모드별 종목 선별기: 후보 풀 → 유동성·가격 필터 → 모드 성격에 맞는 순위 → data/universe_dynamic.json.

- 야수: 당일 등락률·거래량 급증 상위 (고변동). 레버리지 ETF 는 후보에 있으면 허용(야수 전용).
- 횡보 스캘핑: 추세가 약하고(ADX 낮음) 변동폭이 일정한 종목.
- 장기: 고정 유니버스를 쓰므로 선별하지 않는다.
실적 발표일은 yfinance 에서 가져와 earnings 에 기록한다(risk_calculator 의 D-2 블랙아웃이 사용). 조회 실패 종목은 표시만 하고 막지 않는다.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import modes  # noqa: E402
import ta_engine  # noqa: E402
from common import BLUE_CHIPS, BROAD_ETFS, DATA, SECTOR_ETFS, load_json, save_json  # noqa: E402

TOP_N = {"beast": 14, "scalp": 16}
MIN_PRICE = {m: modes.MODES[m]["min_price"] for m in TOP_N}                  # 하한의 원본은 modes.MODES
MIN_DOLLAR_VOL = {m: modes.MODES[m]["min_dollar_volume"] for m in TOP_N}


def metrics(df: pd.DataFrame) -> dict | None:
    try:
        d = ta_engine.clean(df)
    except ValueError:
        return None
    if len(d) < 60:
        return None
    f = ta_engine.features(d).f
    last = f.iloc[-1]
    c = float(d["close"].iloc[-1])
    return {"price": c, "chg": float(last["ret1"]) * 100, "rvol": float(last["rvol"]) if last["rvol"] == last["rvol"] else 0.0,
            "adx": float(last["adx"]), "atrp": float(last["atrp"]) * 100,
            "dollar_vol": float((d["close"] * d["volume"]).iloc[-20:].mean())}


def rank(mode: str, table: dict[str, dict]) -> list[str]:
    keep = {s: m for s, m in table.items()
            if m and m["price"] >= MIN_PRICE[mode] and m["dollar_vol"] >= MIN_DOLLAR_VOL[mode]}
    if mode == "beast":
        key = lambda s: -(abs(keep[s]["chg"]) * 0.5 + min(keep[s]["rvol"], 6) * 2 + keep[s]["atrp"])
    else:
        keep = {s: m for s, m in keep.items() if m["adx"] < 25 and 0.8 <= m["atrp"] <= 3.5 and s not in modes.LEVERAGED}
        key = lambda s: keep[s]["adx"] + abs(keep[s]["atrp"] - 1.8) * 3
    return sorted(keep, key=key)[:TOP_N[mode]]


TREND_N = 8


def trending_candidates(path: Path | None = None) -> list[str]:
    """커뮤니티 화제 심볼(상위 20). 아직 후보가 아니다: 아래 build 에서 가격·거래대금 필터를 통과해야 한다."""
    j = load_json(path or (DATA / "community_trends.json"), {}) or {}
    trend = [r["symbol"] for r in (j.get("trending") or [])[:20] if str(r.get("symbol", "")).isalpha()]
    if path is None:                      # 나스닥 급등락 목록(catalyst_scan)도 후보에 올린다
        movers = (load_json(DATA / "movers.json", {}) or {}).get("movers") or []
        trend = list(dict.fromkeys([m["symbol"] for m in movers[:12]] + trend))
    return trend


def pick_trending(mode: str, trend: list[str], table: dict, already: list[str]) -> list[str]:
    """펌프성 소형주를 거르기 위해 모드 후보와 같은 가격·거래대금 하한을 적용한다. 레버리지 상품은 제외."""
    ok = [s for s in trend if s not in already and s not in modes.UNIVERSE and s not in modes.LEVERAGED and table.get(s)
          and table[s]["price"] >= MIN_PRICE[mode] and table[s]["dollar_vol"] >= MIN_DOLLAR_VOL[mode]]
    return ok[:TREND_N]


def earnings_dates(symbols: list[str]) -> dict[str, str]:
    out = {}
    try:
        import yfinance as yf
    except ImportError:
        return out
    for s in symbols:
        try:
            cal = yf.Ticker(s).calendar
            dt = (cal.get("Earnings Date") or [None])[0] if isinstance(cal, dict) else None
            if dt:
                out[s] = str(dt)[:10]
        except Exception:  # noqa: BLE001
            continue
    return out


def build(downloader, with_earnings: bool = True, path: Path | None = None, trend: list[str] | None = None) -> dict:
    """downloader(symbols) -> {sym: DataFrame}. 결과를 universe_dynamic.json 으로 저장."""
    # 거래소 제한 없음: NYSE·S&P500 대형주를 후보에 더한다(ETF 는 변동이 작아 스윙 후보에만)
    pool = {"beast": list(dict.fromkeys(modes.BEAST_CANDIDATES + BLUE_CHIPS)),
            "scalp": list(dict.fromkeys(modes.SCALP_CANDIDATES + BLUE_CHIPS + BROAD_ETFS + SECTOR_ETFS))}
    trend = trend or []
    allsyms = sorted(set(pool["beast"]) | set(pool["scalp"]) | set(trend))
    dfs = downloader(allsyms)
    table = {s: metrics(dfs[s]) for s in dfs}
    symbols = {m: rank(m, {s: table.get(s) for s in pool[m]}) for m in pool}
    for m in symbols:                                   # 필터 결과가 너무 적으면 기본 후보로 채우지 않고 그대로 둔다(빈 목록이면 modes 가 기본값 사용)
        if len(symbols[m]) < 5:
            symbols[m] = []
    trending = {m: pick_trending(m, trend, table, symbols[m]) for m in pool}
    chosen = sorted({s for v in symbols.values() for s in v} | {s for v in trending.values() for s in v} | set(modes.UNIVERSE))
    rec = {"built_at": datetime.now().isoformat(timespec="seconds"), "symbols": symbols, "trending": trending,
           "earnings": earnings_dates(chosen) if with_earnings else {},
           "notes": {s: {"chg": round(m["chg"], 1), "rvol": round(m["rvol"], 1)} for s, m in table.items() if m and s in chosen}}
    save_json(path or modes.DYNAMIC_FILE, rec)
    return rec


def main() -> int:
    import market_feed
    rec = build(lambda syms: market_feed.download(syms, "1d", "1y"), trend=trending_candidates())
    for m, v in rec["symbols"].items():
        print(m, v, "화제:", rec["trending"][m])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
