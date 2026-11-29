"""나스닥 상장 전 종목의 과거 차트를 market_data/ 에 저장한다 (git 에 함께 보관).

  python scripts/market_data.py daily        전 종목 10년 일봉 (이미 받은 종목은 건너뜀, --refresh 로 다시)
  python scripts/market_data.py intraday     거래대금 상위 500종목의 최근 60일 5분봉 (daily 다음에)

- 종목 목록: nasdaqtrader.com 공개 목록(ETF 포함, 시험 종목 제외). 시세: Yahoo (분할·배당 조정). 개인 연구용이며 재배포하지 않는다.
- 호가(매수·매도 대기 물량)의 과거 기록은 제공처가 없어 저장하지 않는다.
- 한계: '지금 상장된' 종목만 있다. 상장폐지 종목이 빠져 과거 성과가 실제보다 좋게 보인다(생존 편향).
"""
from __future__ import annotations

import argparse
import gzip
import io
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import ROOT  # noqa: E402

BASE = ROOT / "market_data"
LIST_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
COLUMNS = ["open", "high", "low", "close", "volume"]
BATCH = 100


def parse_symbols(text: str) -> list[dict]:
    lines = text.strip().splitlines()
    head = lines[0].split("|")
    out = []
    for line in lines[1:]:
        r = line.split("|")
        if len(r) != len(head) or r[head.index("Test Issue")] != "N":
            continue
        sym = r[head.index("Symbol")].strip()
        if sym and sym.replace(".", "").replace("-", "").isalnum():
            out.append({"symbol": sym, "name": r[head.index("Security Name")][:80], "etf": r[head.index("ETF")] == "Y",
                        "status": r[head.index("Financial Status")]})
    return out


def symbol_list(fetch=None) -> list[dict]:
    if fetch is None:
        import requests
        fetch = lambda: requests.get(LIST_URL, timeout=30, headers={"User-Agent": "research-client"}).text   # noqa: E731
    return parse_symbols(fetch())


def path_for(symbol: str, folder: Path) -> Path:
    return folder / f"{symbol}_.csv.gz"           # 끝의 _ 는 CON·PRN 같은 예약 이름을 피한다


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
    p = path_for(symbol, folder or BASE / "daily")
    with gzip.open(p, "rb") as f:
        return pd.read_csv(io.BytesIO(f.read()), index_col="time", parse_dates=True)


def symbols_on_disk(folder: Path | None = None) -> list[str]:
    return sorted(p.name[:-len("_.csv.gz")] for p in (folder or BASE / "daily").glob("*_.csv.gz"))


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
    todo = [s for s in symbols if refresh or not path_for(s, folder).exists()]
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


def liquid(top: int = 500, folder: Path | None = None) -> list[str]:
    """최근 20일 평균 거래대금 상위."""
    score = []
    for s in symbols_on_disk(folder):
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
    a = ap.parse_args(argv)
    BASE.mkdir(exist_ok=True)
    now = datetime.now().isoformat(timespec="seconds")
    if a.cmd == "daily":
        listed = symbol_list()
        pd.DataFrame(listed).to_csv(BASE / "symbols.csv", index=False)
        r = collect([x["symbol"] for x in listed], BASE / "daily", "1d", "10y", "%Y-%m-%d", a.refresh)
        manifest({"daily": {"at": now, "listed": len(listed), "files": len(symbols_on_disk()), "failed": r["failed"][:400],
                            "source": "Yahoo (조정주가)", "period": "10y"}})
    else:
        names = liquid()
        r = collect(names, BASE / "m5", "5m", "60d", "%Y-%m-%d %H:%M", a.refresh)
        manifest({"intraday": {"at": now, "symbols": len(names), "files": len(symbols_on_disk(BASE / "m5")), "interval": "5m", "period": "60d"}})
    print({k: v for k, v in r.items() if k != "failed"}, "실패", len(r["failed"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
