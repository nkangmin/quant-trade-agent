"""대시보드·차트분석용 시세 수집기 (읽기 전용 시세만; 주문 불가).

  python scripts/market_feed.py --once          후보 종목 캔들 갱신 + 호가 1회 + 차트분석 보고서 생성
  python scripts/market_feed.py --loop          장중 반복 (캔들·분석·주요 종목 호가 5분. 보고 있는 종목의 실시간 시세는 live_feed.py)

산출물: data/charts/<SYM>.json (일봉 + 5분봉), data/orderbook/<SYM>.json, data/microstructure/<SYM>.json, data/ta_report.md, data/ta/<SYM>.json
호가는 토스 Open API 의 /orderbook (매수/매도 호가별 가격·수량)를 쓴다. 키가 없거나 실패하면 해당 종목만 건너뛴다.
캔들은 토스 분봉이 KR 전용이라 미국 종목은 yfinance 를 쓴다. 네트워크 불가 시 기존 파일을 그대로 둔다(가짜 데이터 생성 안 함).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import microstructure  # noqa: E402
import modes  # noqa: E402
import ta_engine  # noqa: E402
from common import DATA, load_env, load_json, save_json  # noqa: E402

CHART_DIR, BOOK_DIR, TA_DIR = DATA / "charts", DATA / "orderbook", DATA / "ta"
FOCUS = DATA / "focus.json"
TA_REPORT = DATA / "ta_report.md"
BENCH = "QQQ"
MAX_BOOK_LEVELS = 10


def _rows(df: pd.DataFrame, keep: int) -> list[list]:
    d = df.tail(keep)
    out = []
    for ts, r in d.iterrows():
        t = int(pd.Timestamp(ts).timestamp())
        out.append([t, round(float(r["open"]), 4), round(float(r["high"]), 4), round(float(r["low"]), 4),
                    round(float(r["close"]), 4), float(r["volume"])])
    return out


def download(symbols: list[str], interval: str, period: str) -> dict[str, pd.DataFrame]:
    """yfinance 일괄 다운로드 → {심볼: 정제된 OHLCV}. 실패한 종목은 빠진다."""
    import yfinance as yf
    out: dict[str, pd.DataFrame] = {}
    if not symbols:
        return out
    raw = yf.download(symbols, period=period, interval=interval, group_by="ticker", auto_adjust=False,
                      progress=False, threads=True)
    for s in symbols:
        try:
            d = raw[s] if isinstance(raw.columns, pd.MultiIndex) else raw      # 종목이 하나여도 2단 열로 온다
            d = ta_engine.clean(d.dropna(how="all"))
            if len(d):
                out[s] = d
        except Exception:  # noqa: BLE001
            continue
    return out


def refresh_candles(symbols: list[str], dl=download, chart_dir: Path | None = None) -> dict[str, bool]:
    cd = chart_dir or CHART_DIR
    cd.mkdir(parents=True, exist_ok=True)
    daily = dl(symbols, "1d", "2y")
    intra = dl(symbols, "5m", "5d")
    ok = {}
    for s in symbols:
        if s not in daily:
            ok[s] = False
            continue
        save_json(cd / f"{s}.json", {"symbol": s, "asof": datetime.now().isoformat(timespec="seconds"), "source": "yfinance",
                                      "daily": _rows(daily[s], 260), "m5": _rows(intra[s], 400) if s in intra else []})
        ok[s] = True
    return ok


def normalize_book(raw: dict, symbol: str) -> dict:
    def side(items):
        out = []
        for it in (items or [])[:MAX_BOOK_LEVELS]:
            try:
                out.append({"price": float(it["price"]), "volume": float(it["volume"])})
            except (KeyError, TypeError, ValueError):
                continue
        return out
    asks = sorted(side(raw.get("asks")), key=lambda x: x["price"])
    bids = sorted(side(raw.get("bids")), key=lambda x: -x["price"])
    spread = round(asks[0]["price"] - bids[0]["price"], 4) if asks and bids else None
    return {"symbol": symbol, "ts": raw.get("timestamp") or datetime.now().isoformat(timespec="seconds"),
            "currency": raw.get("currency", "USD"), "asks": asks, "bids": bids, "spread": spread}


def refresh_orderbook(client, symbols: list[str], book_dir: Path | None = None) -> dict[str, str]:
    bd = book_dir or BOOK_DIR
    bd.mkdir(parents=True, exist_ok=True)
    res = {}
    for s in symbols:
        try:
            raw = client.request("GET", "/api/v1/orderbook", params={"symbol": s})
            save_json(bd / f"{s}.json", normalize_book(raw, s))
            res[s] = "ok"
        except Exception as e:  # noqa: BLE001
            res[s] = f"fail:{str(e)[:60]}"
    return res


def run_analysis(symbols: list[str], mode: str, regime: str | None = None, chart_dir: Path | None = None,
                 ta_dir: Path | None = None, report: Path | None = None, with_edge: bool = True) -> str:
    cd, td = chart_dir or CHART_DIR, ta_dir or TA_DIR
    td.mkdir(parents=True, exist_ok=True)

    def load(s):
        j = load_json(cd / f"{s}.json", None)
        if not j or not j.get("daily"):
            return None, None
        to = lambda rows: pd.DataFrame(rows, columns=["t", "open", "high", "low", "close", "volume"]).assign(
            t=lambda x: pd.to_datetime(x["t"], unit="s")).set_index("t")
        return to(j["daily"]), (to(j["m5"]) if j.get("m5") else None)
    bench, _ = load(BENCH)
    res = []
    for s in symbols:
        d, i = load(s)
        if d is None:
            continue
        a = ta_engine.analyze(d, i, bench if s != BENCH else None, mode=mode, symbol=s, with_edge=with_edge)
        save_json(td / f"{s}.json", a)
        res.append(a)
    text = ta_engine.render_report(res, mode, regime)
    p = report or TA_REPORT
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return text


def merge_prices(chart_dir: Path | None = None, meta_path: Path | None = None) -> int:
    """차트 파일의 마지막 종가를 market_meta.json 의 prices 에 합친다(모드 유니버스 종목의 평가·모의체결 가격용)."""
    cd, mp = chart_dir or CHART_DIR, meta_path or (DATA / "market_meta.json")
    meta = load_json(mp, None)
    if not isinstance(meta, dict):
        return 0
    prices = dict(meta.get("prices") or {})
    n = 0
    for f in cd.glob("*.json"):
        j = load_json(f, None)
        if j and j.get("daily"):
            prices[f.stem] = float(j["daily"][-1][4])
            n += 1
    meta["prices"] = prices
    save_json(mp, meta)
    return n


def focus_symbols() -> list[str]:
    f = load_json(FOCUS, {}) or {}
    s = f.get("symbol")
    return [s] if isinstance(s, str) and s.isupper() and len(s) <= 6 else []


def symbols_for_run(mode: str) -> list[str]:
    st = load_json(DATA / "portfolio_state.json", {}) or {}
    held = list((st.get("positions") or {}).keys())
    seen, out = set(), []
    for s in held + modes.universe_for(mode) + [BENCH]:
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--no-book", action="store_true")
    a = ap.parse_args(argv)
    load_env()
    client = None
    if not a.no_book:
        try:
            from toss_api_client import TossClient
            client = TossClient()
        except Exception as e:  # noqa: BLE001
            print(f"호가 수집 비활성(토스 키 없음/오류): {e}")

    def cycle(full: bool):
        mode = modes.get_mode()
        syms = symbols_for_run(mode)
        if full:
            ok = refresh_candles(syms)
            print(f"캔들 {sum(ok.values())}/{len(syms)}")
            merge_prices()
            run_analysis(syms, mode, regime=(load_json(DATA / "market_meta.json", {}) or {}).get("regime"))
        if client:
            targets = syms[:6] if full else []
            if targets:
                refresh_orderbook(client, targets)
                for s in targets:
                    microstructure.update(s, DATA)

    if a.once or not a.loop:
        cycle(True)
        return 0
    last_full = 0.0
    while True:
        now = time.time()
        full = now - last_full > 300
        try:
            cycle(full)
        except Exception as e:  # noqa: BLE001
            print("수집 오류:", e)
        last_full = now if full else last_full
        time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
