#!/usr/bin/env python3
"""옵션 체인 스냅샷을 market_data/lake/options/ 에 추가 전용으로 쌓는다. 조회만 하며 주문·계좌와 무관하다.

    python scripts/options_snapshot.py SPY QQQ

fetcher(symbol) 는 행(dict) 목록을 돌려준다: expiry, kind(call|put), strike, bid, ask, last,
volume, open_interest, iv. 기본 fetcher 는 yfinance.
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path

LAKE = Path(__file__).resolve().parent.parent / "market_data" / "lake" / "options"
NUMERIC = {"bid": "bid", "ask": "ask", "last": "lastPrice", "volume": "volume",
           "open_interest": "openInterest", "iv": "impliedVolatility"}


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def yfinance_fetcher(symbol: str) -> list[dict]:
    import yfinance as yf

    ticker = yf.Ticker(symbol)
    rows = []
    for expiry in ticker.options:
        chain = ticker.option_chain(expiry)
        for kind, frame in (("call", chain.calls), ("put", chain.puts)):
            for r in frame.to_dict("records"):
                rows.append({"expiry": expiry, "kind": kind, "strike": r.get("strike"),
                             **{k: r.get(src) for k, src in NUMERIC.items()}})
    return rows


def snapshot(symbol: str, fetcher=yfinance_fetcher, lake: Path = LAKE, now: datetime | None = None) -> Path:
    """새 파일 하나를 만든다. 기존 파일은 덮어쓰지 않고(FileExistsError), 빈/이상 체인은 쓰지 않는다."""
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"\^?[A-Z0-9][A-Z0-9.\-]{0,14}", symbol):
        raise ValueError(f"잘못된 심볼: {symbol!r}")
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now 는 시간대가 있어야 합니다")
    now = now.astimezone(timezone.utc)
    rows = []
    for r in fetcher(symbol):
        strike = _num(r.get("strike"))
        if r.get("kind") not in ("call", "put") or strike is None or strike <= 0 or not r.get("expiry"):
            raise ValueError(f"{symbol}: 잘못된 옵션 행")
        rows.append({"expiry": str(r["expiry"]), "kind": r["kind"], "strike": strike,
                     **{k: _num(r.get(k)) for k in NUMERIC}})
    if not rows:
        raise ValueError(f"{symbol}: 빈 옵션 체인")
    path = Path(lake) / symbol / f"{now:%Y-%m-%d}" / f"{now:%H%M%S%f}Z.json.gz"
    body = {"symbol": symbol, "captured_at": now.isoformat(), "rows": rows}
    blob = gzip.compress(json.dumps(body, allow_nan=False).encode())
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "xb")
    try:
        with f:
            f.write(blob)
    except BaseException:
        path.unlink()  # 이번에 만든 반쪽 파일만 지운다
        raise
    return path


def main(argv=None, fetcher=yfinance_fetcher) -> int:
    ap = argparse.ArgumentParser(description="옵션 체인 스냅샷 적립")
    ap.add_argument("symbols", nargs="+")
    failed = 0
    for symbol in ap.parse_args(argv).symbols:
        try:
            print(snapshot(symbol, fetcher))
        except Exception as exc:  # 한 종목 실패가 나머지를 막지 않게
            print(f"{symbol}: 실패 ({type(exc).__name__}: {exc})")
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
