"""Point-in-time 데이터 어댑터: 생존편향·룩어헤드 완화.

- universe_asof(date): 그 날짜에 거래되던 종목(상장폐지 종목 포함, 폐지일 이전까지, 상장일 이후부터).
- prices(symbols, start, end, asof): asof 시점에 이미 알려진 행만(기록일 known_at <= asof, 날짜 <= asof).
- delisted(date): 그 날짜까지 상장폐지된 종목.
CSV 규격(디렉터리): listings.csv(symbol,listed,delisted[빈칸=현존]) , prices_<SYMBOL>.csv(date,close[,known_at]).
known_at 이 없으면 date 당일에 알려진 것으로 본다. 외부 네트워크 호출 없음.
"""
from __future__ import annotations

import csv
from abc import ABC, abstractmethod
from datetime import date
from pathlib import Path


def _d(x) -> date | None:
    if x is None or x == "":
        return None
    if isinstance(x, date):
        return x
    return date.fromisoformat(str(x)[:10])


class PointInTimeProvider(ABC):
    @abstractmethod
    def universe_asof(self, day) -> list[str]: ...

    @abstractmethod
    def prices(self, symbols, start, end, asof) -> dict[str, list[tuple[str, float]]]: ...

    @abstractmethod
    def delisted(self, day) -> list[str]: ...


class _BaseProvider(PointInTimeProvider):
    """listings: {sym: (listed, delisted|None)}, rows: {sym: [(date, close, known_at)]}."""
    listings: dict
    rows: dict

    def universe_asof(self, day) -> list[str]:
        t = _d(day)
        return sorted(s for s, (a, b) in self.listings.items() if (a is None or a <= t) and (b is None or t < b))

    def delisted(self, day) -> list[str]:
        t = _d(day)
        return sorted(s for s, (_, b) in self.listings.items() if b is not None and b <= t)

    def prices(self, symbols, start, end, asof) -> dict[str, list[tuple[str, float]]]:
        s, e, a = _d(start), _d(end), _d(asof)
        out = {}
        for sym in symbols:
            seq = []
            for d, px, known in self.rows.get(sym, []):
                if s <= d <= e and d <= a and known <= a:
                    seq.append((d.isoformat(), px))
            out[sym] = sorted(seq)
        return out


class InMemoryPitProvider(_BaseProvider):
    def __init__(self, listings: dict, rows: dict):
        self.listings = {k: (_d(v[0]), _d(v[1])) for k, v in listings.items()}
        self.rows = {k: [(_d(r[0]), float(r[1]), _d(r[2]) if len(r) > 2 and r[2] else _d(r[0])) for r in v] for k, v in rows.items()}


class CsvPitProvider(_BaseProvider):
    def __init__(self, directory):
        base = Path(directory)
        self.listings, self.rows = {}, {}
        with open(base / "listings.csv", newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                self.listings[r["symbol"].strip().upper()] = (_d(r.get("listed")), _d(r.get("delisted")))
        for p in sorted(base.glob("prices_*.csv")):
            sym = p.stem[len("prices_"):].upper()
            with open(p, newline="", encoding="utf-8") as f:
                self.rows[sym] = [(_d(r["date"]), float(r["close"]), _d(r.get("known_at")) or _d(r["date"])) for r in csv.DictReader(f)]
