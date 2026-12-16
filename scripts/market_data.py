"""미국 상장 전 종목(NASDAQ·NYSE·AMEX·ARCA·BATS)의 과거 차트를 market_data/ 에 저장한다 (git 에 함께 보관).

  python scripts/market_data.py daily        전 종목 10년 일봉 (이미 받은 종목은 건너뜀, --refresh 로 다시)
  python scripts/market_data.py intraday     거래대금 상위 500종목의 최근 60일 5분봉 (daily 다음에)
  --exchange all|nasdaq|nyse|sp500           받을 대상 (기본 all). symbols.csv 는 항상 전체 목록이다.

- 종목 목록: nasdaqtrader.com 공개 목록 nasdaqlisted·otherlisted (ETF 포함, 시험 종목 제외). 시세: Yahoo (분할·배당 조정). 개인 연구용이며 재배포하지 않는다.
- S&P 500 구성 종목: 공개 CSV 를 market_data/sp500.csv 에 저장한다. 못 받으면 이전 파일을 쓰고, 없으면 in_sp500 은 모두 False 다.
- 호가(매수·매도 대기 물량)의 과거 기록은 제공처가 없어 저장하지 않는다.
- 한계: '지금 상장된' 종목만 있다. 상장폐지 종목이 빠져 과거 성과가 실제보다 좋게 보인다(생존 편향).
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import ROOT, yahoo_symbol  # noqa: E402

BASE = ROOT / "market_data"
LIST_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
OTHER_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"
SP500_URL = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
SP500_MIN = 450                                   # 이보다 적으면 잘린 파일로 보고 저장하지 않는다
EXCHANGE_CODES = {"N": "NYSE", "A": "AMEX", "P": "ARCA", "Z": "BATS"}
SKIP_SUFFIXES = {"W", "WS", "U", "R", "RT"}       # 워런트·유닛·권리: Yahoo 표기가 달라 받을 수 없다
COLUMNS = ["open", "high", "low", "close", "volume"]
BATCH = 100


def parse_symbols(text: str) -> list[dict]:
    """nasdaqlisted.txt 와 otherlisted.txt 를 머리글로 구분해 읽는다."""
    lines = text.strip().splitlines()
    head = lines[0].split("|")
    other = "ACT Symbol" in head
    out = []
    for line in lines[1:]:
        r = line.split("|")
        if len(r) != len(head) or r[head.index("Test Issue")] != "N":
            continue
        sym = r[head.index("ACT Symbol" if other else "Symbol")].strip()
        exchange = EXCHANGE_CODES.get(r[head.index("Exchange")].strip()) if other else "NASDAQ"
        if not exchange or (other and "." in sym and sym.rsplit(".", 1)[1] in SKIP_SUFFIXES):
            continue
        if sym and sym.replace(".", "").replace("-", "").isalnum():
            out.append({"symbol": yahoo_symbol(sym),"name": r[head.index("Security Name")][:80], "etf": r[head.index("ETF")] == "Y",
                        "status": "" if other else r[head.index("Financial Status")], "exchange": exchange, "in_sp500": False})
    return out


def _http(url: str):
    def get() -> str:
        import requests
        r = requests.get(url, timeout=30, headers={"User-Agent": "research-client"})
        r.raise_for_status()
        return r.text
    return get


def symbol_list(fetch=None, fetch_other=None, sp500: set[str] | None = None) -> list[dict]:
    """전체 상장 목록. fetch 만 주면 그 글만 읽는다(네트워크를 쓰지 않음)."""
    if fetch is None:
        fetch, fetch_other = _http(LIST_URL), fetch_other or _http(OTHER_URL)
    rows = parse_symbols(fetch()) + (parse_symbols(fetch_other()) if fetch_other else [])
    index = {yahoo_symbol(s) for s in (sp500 or ())}
    seen: dict[str, dict] = {}
    for r in rows:
        r["in_sp500"] = yahoo_symbol(r["symbol"]) in index
        seen.setdefault(r["symbol"], r)
    return list(seen.values())


def _sp500_parse(text: str) -> set[str]:
    rows = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    return {yahoo_symbol(r["Symbol"]) for r in rows if (r.get("Symbol") or "").strip()}


def sp500_symbols(fetch=None, path: Path | None = None, say=print) -> set[str]:
    """S&P 500 구성 종목(Yahoo 표기). 받기 실패면 저장해 둔 파일, 그것도 없으면 빈 집합(목록을 지어내지 않는다)."""
    path = path or BASE / "sp500.csv"
    try:
        text = (fetch or _http(SP500_URL))()
        found = _sp500_parse(text)
        if len(found) < SP500_MIN:
            raise ValueError(f"종목 수 {len(found)}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        return found
    except Exception as e:  # noqa: BLE001
        say(f"S&P 500 목록 받기 실패: {type(e).__name__}")
        return _sp500_parse(path.read_text(encoding="utf-8")) if path.exists() else set()


def filter_exchange(rows: list[dict], exchange: str = "all") -> list[dict]:
    """exchange: all | nasdaq | nyse | sp500. exchange 열이 없는 옛 목록은 NASDAQ 전용이었다."""
    if exchange == "all":
        return list(rows)
    if exchange == "sp500":
        return [r for r in rows if str(r.get("in_sp500", False)) == "True"]
    return [r for r in rows if (r.get("exchange") or "NASDAQ") == exchange.upper()]


def path_for(symbol: str, folder: Path) -> Path:
    return folder / f"{yahoo_symbol(symbol)}_.csv.gz"   # 끝의 _ 는 CON·PRN 같은 예약 이름을 피한다


def _existing(symbol: str, folder: Path) -> Path:
    """path_for 파일이 없고 옛 점 표기(BRK.B_) 파일이 있으면 그 파일."""
    p = path_for(symbol, folder)
    old = folder / p.name.replace("-", ".")
    return old if not p.exists() and old.exists() else p


def tidy(frame: pd.DataFrame, time_format: str) -> pd.DataFrame:
    d = frame.rename(columns=str.lower)
    d = d[[c for c in COLUMNS if c in d.columns]].dropna(subset=["close"])
    d = d[d["close"] > 0]
    d.index = pd.Index(d.index.strftime(time_format), name="time")
    return d.round(4)


def write(symbol: str, frame: pd.DataFrame, folder: Path, time_format: str = "%Y-%m-%d") -> int:
    d = tidy(frame, time_format)
    if d.empty:
        return 0
    folder.mkdir(parents=True, exist_ok=True)
    data = d.to_csv().encode()
    with open(path_for(symbol, folder), "wb") as f:           # mtime=0: 내용이 같으면 파일도 같아 git 이 늘지 않는다
        with gzip.GzipFile(fileobj=f, mode="wb", mtime=0, filename="") as z:
            z.write(data)
    return len(d)


def read(symbol: str, folder: Path | None = None) -> pd.DataFrame:
    p = _existing(symbol, folder or BASE / "daily")
    with gzip.open(p, "rb") as f:
        return pd.read_csv(io.BytesIO(f.read()), index_col="time", parse_dates=True)


def symbols_on_disk(folder: Path | None = None) -> list[str]:
    return sorted({yahoo_symbol(p.name[:-len("_.csv.gz")]) for p in (folder or BASE / "daily").glob("*_.csv.gz")})


def yahoo_batch(symbols: list[str], interval: str, period: str) -> dict[str, pd.DataFrame]:
    import yfinance as yf
    names = [s.replace(".", "-") for s in symbols]
    raw = yf.download(names, period=period, interval=interval, group_by="ticker", auto_adjust=True, progress=False, threads=True)
    out = {}
    for s, n in zip(symbols, names):
        try:
            d = raw[n] if isinstance(raw.columns, pd.MultiIndex) else raw
            if d["Close"].notna().any():
                out[s] = d
        except KeyError:
            continue
    return out


def collect(symbols: list[str], folder: Path, interval: str, period: str, time_format: str, refresh: bool = False,
            batch=yahoo_batch, sleep=time.sleep, say=print) -> dict:
    todo = [s for s in symbols if refresh or not _existing(s, folder).exists()]
    rows = saved = 0
    failed: list[str] = []
    for i in range(0, len(todo), BATCH):
        group = todo[i:i + BATCH]
        got: dict = {}
        for attempt in range(3):
            try:
                got = batch(group, interval, period)
                if got:
                    break
            except Exception as e:  # noqa: BLE001
                say(f"묶음 실패({attempt + 1}/3): {type(e).__name__}")
            sleep(20 * (attempt + 1))                # 제공처가 거절하면 천천히 다시
        for s in group:
            n = write(s, got[s], folder, time_format) if s in got else 0
            if n:
                rows += n
                saved += 1
            else:
                failed.append(s)
        say(f"{min(i + BATCH, len(todo))}/{len(todo)} · 저장 {saved} · 실패 {len(failed)}")
        sleep(1.5)
    return {"asked": len(todo), "saved": saved, "rows": rows, "failed": failed}


def liquid(top: int = 500, folder: Path | None = None, allowed: set[str] | None = None) -> list[str]:
    """최근 20일 평균 거래대금 상위. allowed 를 주면 그 안에서만 고른다."""
    score = []
    if allowed is not None:
        allowed = {yahoo_symbol(s) for s in allowed}       # 옛 symbols.csv 는 점 표기
    for s in symbols_on_disk(folder):
        if allowed is not None and s not in allowed:
            continue
        d = read(s, folder).tail(20)
        if len(d) >= 15 and d["close"].iloc[-1] >= 5:
            score.append((float((d["close"] * d["volume"]).mean()), s))
    return [s for _, s in sorted(score, reverse=True)[:top]]


def manifest(update: dict) -> None:
    p = BASE / "manifest.json"
    old = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    old.update(update)
    p.write_text(json.dumps(old, ensure_ascii=False, indent=1), encoding="utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["daily", "intraday"])
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--exchange", choices=["all", "nasdaq", "nyse", "sp500"], default="all")
    a = ap.parse_args(argv)
    BASE.mkdir(exist_ok=True)
    now = datetime.now().isoformat(timespec="seconds")
    if a.cmd == "daily":
        index = sp500_symbols()
        listed = symbol_list(sp500=index)
        picked = filter_exchange(listed, a.exchange)
        if not picked:
            print(f"받을 종목이 없다 (--exchange {a.exchange}). 목록 수신을 확인하세요.")
            return 1
        pd.DataFrame(listed).to_csv(BASE / "symbols.csv", index=False)     # 다른 도구가 쓰므로 항상 전체 목록
        r = collect([x["symbol"] for x in picked], BASE / "daily", "1d", "10y", "%Y-%m-%d", a.refresh)
        manifest({"daily": {"at": now, "exchange": a.exchange, "listed": len(picked), "sp500": len(index),
                            "files": len(symbols_on_disk()), "failed": r["failed"][:400],
                            "source": "Yahoo (조정주가)", "period": "10y"}})
    else:
        allowed = None
        if a.exchange != "all":
            table = pd.read_csv(BASE / "symbols.csv", dtype={"symbol": str}, keep_default_na=False)
            allowed = {x["symbol"] for x in filter_exchange(table.to_dict("records"), a.exchange)}
        names = liquid(allowed=allowed)
        r = collect(names, BASE / "m5", "5m", "60d", "%Y-%m-%d %H:%M", a.refresh)
        manifest({"intraday": {"at": now, "symbols": len(names), "files": len(symbols_on_disk(BASE / "m5")), "interval": "5m", "period": "60d"}})
    print({k: v for k, v in r.items() if k != "failed"}, "실패", len(r["failed"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
