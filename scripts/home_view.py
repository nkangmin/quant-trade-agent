"""홈(시장) 화면 자료 조립: toss_home.py 가 저장한 파일만 읽는다(토스 키·.env 를 읽지 않는다)."""
from __future__ import annotations

import re
import time
from pathlib import Path

from common import load_json, save_json

SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$")
WANT_TTL = 45
KINDS = {"tamount": "TOSS_SECURITIES_TRADING_AMOUNT", "tvolume": "TOSS_SECURITIES_TRADING_VOLUME", "amount": "MARKET_TRADING_AMOUNT",
         "volume": "MARKET_TRADING_VOLUME", "gainers": "TOP_GAINERS", "losers": "TOP_LOSERS"}
SORT_KEY = {"tamount": "amount_krw", "amount": "amount_krw", "tvolume": "volume", "volume": "volume", "gainers": "rate", "losers": "rate"}
WORLD_CARDS = (("^IXIC", "나스닥"), ("^GSPC", "S&P 500"), ("NQ=F", "나스닥 100 선물"), ("^DJI", "다우존스"), ("^VIX", "VIX"),
               ("DX-Y.NYB", "달러 인덱스"))
KR_CARDS = (("KOSPI", "코스피"), ("KOSDAQ", "코스닥"), ("KR_BOND_3Y", "한국 국채 3년"), ("KR_BOND_10Y", "한국 국채 10년"))


def panel_path(data: Path, symbol: str) -> Path:
    return data / "toss_panel" / f"{symbol}.json"


def wanted(data: Path, now: float | None = None) -> list[str]:
    now = now or time.time()
    w = load_json(data / "toss_home_want.json", {}) or {}
    return [s for s, t in sorted(w.items(), key=lambda kv: -kv[1]) if SYMBOL_RE.match(s) and now - t < WANT_TTL][:2]


def known_symbols(data: Path) -> set[str]:
    j = load_json(data / "toss_home.json", {}) or {}
    return set((j.get("stocks") or {}).keys())


def _card(key, label, c, source, unit=""):
    c = c or {}
    last, prev = c.get("last"), c.get("prev")
    return {"key": key, "label": label, "source": source, "unit": unit, "last": last,
            "change": None if last is None or not prev else last - prev, "rate": None if last is None or not prev else last / prev - 1,
            "series": c.get("series") or [], "prev": prev, "high": c.get("high"), "low": c.get("low"), "days": c.get("days")}


def cards(j: dict, world: dict) -> list[dict]:
    w = world.get("cards") or {}
    out = [_card(k, label, w.get(k), "yfinance") for k, label in WORLD_CARDS]
    days = [v for _, v in sorted((j.get("fx_days") or {}).items()) if v]
    rate = (j.get("fx") or {}).get("rate")
    fx = {"last": rate, "prev": days[-1] if days else None, "series": days + ([rate] if rate else [])}
    out.insert(3, _card("USDKRW", "달러 환율", fx, "토스"))
    out += [_card(k, label, (j.get("indicators") or {}).get(k), "토스", "%" if "BOND" in k else "") for k, label in KR_CARDS]
    return out


def enrich(j: dict, row: dict) -> dict:
    """원화 환산(환율 없으면 None) + 이름 + 시가총액(현재가×발행주식수)."""
    s = (j.get("stocks") or {}).get(row["symbol"]) or {}
    k = 1.0 if row.get("currency") == "KRW" else (j.get("fx") or {}).get("rate")
    last, amount = row.get("last"), row.get("amount")
    krw = last * k if k and last is not None else None
    return {**row, "name": s.get("name") or row["symbol"], "market": s.get("market"), "type": s.get("type"), "leverage": s.get("leverage"),
            "price_krw": krw, "amount_krw": amount,          # 토스 순위의 거래대금은 해외 종목도 이미 원화다
            "cap_krw": krw * s["shares"] if krw is not None and s.get("shares") else None,
            "warnings": (j.get("warnings") or {}).get(row["symbol"]) or []}


def ranking(j: dict, country: str, kind: str, duration: str) -> dict:
    """country=all 은 국내·해외 상위를 원화 기준으로 합쳐 다시 순위를 매긴다."""
    kind = kind if kind in KINDS else "tamount"
    duration = duration if duration in ("realtime", "1d", "1w", "1mo") else "realtime"
    if duration == "realtime" and kind in ("gainers", "losers"):
        duration = "1d"
    rows, stamps = [], []
    for c in ("US", "KR"):
        if country not in ("all", c.lower()):
            continue
        r = (j.get("rankings") or {}).get(f"{c}|{KINDS[kind]}|{duration}") or {}
        rows += [enrich(j, x) for x in r.get("rows") or []]
        if r.get("rankedAt"):
            stamps.append(r["rankedAt"])
    if country == "all":
        key = SORT_KEY[kind]
        rows.sort(key=lambda x: (x.get(key) is None, (x.get(key) or 0) * (1 if kind == "losers" else -1)))
    rows = [{**x, "rank": i + 1} for i, x in enumerate(rows[:50])]
    return {"country": country, "kind": kind, "duration": duration, "rankedAt": max(stamps) if stamps else None, "rows": rows}


def schedule(j: dict, meta: dict, today: str) -> list[dict]:
    """토스 장 운영 달력 + 실적 발표 예정일(market_meta.json). 경제지표 일정은 수집원이 없다."""
    out = []
    for c, label in (("KR", "국내"), ("US", "해외")):
        nxt = (j.get(f"cal_{c}") or {}).get("nextBusinessDay") or {}
        if nxt.get("date"):
            out.append({"date": nxt["date"], "text": f"{label} 다음 거래일", "source": "토스 장 운영 달력"})
    for s, d in (meta.get("earnings") or {}).items():
        if isinstance(d, str) and d >= today:
            out.append({"date": d, "text": f"{s} 실적 발표 예정", "source": "yfinance(market_meta)"})
    return sorted(out, key=lambda x: (x["date"], x["text"]))[:8]


def build_home(data: Path, country="all", kind="tamount", duration="realtime", today: str | None = None) -> dict:
    j = load_json(data / "toss_home.json", {}) or {}
    world = load_json(data / "toss_home_world.json", {}) or {}
    stocks = j.get("stocks") or {}
    named = lambda rows: [{**r, "name": (stocks.get(r.get("symbol")) or {}).get("name") or r.get("symbol")} for r in rows]
    inv_rank = {who: {**(v or {}), **{k: named((v or {}).get(k) or []) for k in ("netBuyRankings", "netSellRankings")}}
                for who, v in (j.get("investor_rank") or {}).items()}
    return {"asof": j.get("asof"), "fx": j.get("fx"), "cards": cards(j, world), "calendar": {"KR": j.get("cal_KR"), "US": j.get("cal_US")},
            "schedule": schedule(j, load_json(data / "market_meta.json", {}) or {}, today or time.strftime("%Y-%m-%d")),
            "ranking": ranking(j, country if country in ("all", "kr", "us") else "all", kind, duration),
            "sectors": j.get("sectors") or {}, "sector_stocks": j.get("sector_stocks") or {},
            "investor": j.get("investor") or {}, "investor_rank": inv_rank,
            "errors": {k: v for k, v in (j.get("errors") or {}).items() if time.time() - v.get("at", 0) < 120}}


def build_stock(data: Path, symbol: str, now: float | None = None) -> dict | None:
    """고른 종목. 수집기에 '이 종목을 받아 달라'고 적어 둔다(홈 자료에 있는 종목만)."""
    s = (symbol or "").strip().upper()
    if not SYMBOL_RE.match(s) or s not in known_symbols(data):
        return None
    now = now or time.time()
    want = load_json(data / "toss_home_want.json", {}) or {}
    want = dict(sorted({**want, s: now}.items(), key=lambda kv: -kv[1])[:5])
    save_json(data / "toss_home_want.json", want)
    j = load_json(data / "toss_home.json", {}) or {}
    p = load_json(panel_path(data, s), {}) or {}
    price = p.get("price") or {}
    return {"symbol": s, "info": (j.get("stocks") or {}).get(s), "fx": (j.get("fx") or {}).get("rate"),
            "currency": price.get("currency"), "last": float(price["lastPrice"]) if price.get("lastPrice") else None,
            "candles": p.get("candles") or [], "book": p.get("book"), "trades": p.get("trades") or [],
            "limits": p.get("limits"), "warnings": p.get("warnings") or [], "investor": p.get("investor") or []}
