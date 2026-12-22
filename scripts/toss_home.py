"""홈(시장) 화면 수집기: 토스 Open API 의 읽기 전용 시세만 부른다(주문·계좌 호출 없음).

  python scripts/toss_home.py            반복 실행
  python scripts/toss_home.py --once     한 바퀴만

산출물: data/toss_home.json, data/toss_panel/<SYM>.json (화면에서 고른 종목). 대시보드 서버는 이 파일을 읽기만 한다(home_view.py).
토스에 없는 해외 지수·선물·VIX·달러 인덱스만 yfinance 를 쓴다. 받지 못한 값은 비워 둔다(만들지 않는다).
"""
from __future__ import annotations

import argparse
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import home_view  # noqa: E402
from common import DATA, load_env, load_json, save_json  # noqa: E402

KST = timezone(timedelta(hours=9))
RANK_TYPES = ("TOSS_SECURITIES_TRADING_AMOUNT", "TOSS_SECURITIES_TRADING_VOLUME", "MARKET_TRADING_AMOUNT",
              "MARKET_TRADING_VOLUME", "TOP_GAINERS", "TOP_LOSERS")
NO_REALTIME = ("TOP_GAINERS", "TOP_LOSERS")
DURATIONS = ("realtime", "1d", "1w", "1mo")
INDICATORS = ("KOSPI", "KOSDAQ", "KR_BOND_3Y", "KR_BOND_10Y")
SECTOR_TYPES = ("TOP_GAINERS", "MARKET_TRADING_AMOUNT")
WORLD = ("^IXIC", "^GSPC", "NQ=F", "^DJI", "^VIX", "DX-Y.NYB")
FX_DAYS = 30
PER_TICK = 4            # 한 번에 부르는 작업 수(호출 간격 0.25초 = 초당 4회 이하, 모든 토스 한도 아래)


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_ranking(raw) -> dict:
    """/api/v1/rankings 응답 → {rankedAt, rows}. 값이 깨진 항목은 버린다."""
    rows = []
    for r in (raw or {}).get("rankings") or []:
        p = r.get("price") or {}
        last = _f(p.get("lastPrice"))
        if not r.get("symbol") or last is None:
            continue
        rows.append({"rank": r.get("rank"), "symbol": str(r["symbol"]), "currency": r.get("currency") or "KRW", "last": last,
                     "rate": _f(p.get("changeRate")), "volume": _f(r.get("tradingVolume")), "amount": _f(r.get("tradingAmount"))})
    return {"rankedAt": (raw or {}).get("rankedAt"), "rows": rows}


def parse_bars(candles) -> list[list]:
    """토스 캔들(최신순) → 오래된 순 [t,o,h,l,c,v]."""
    out = []
    for c in candles or []:
        try:
            t = int(datetime.fromisoformat(c["timestamp"]).timestamp())
            out.append([t, float(c["openPrice"]), float(c["highPrice"]), float(c["lowPrice"]), float(c["closePrice"]), float(c["volume"])])
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(out)


def indicator_card(candles) -> dict | None:
    b = parse_bars(candles)
    if len(b) < 2:
        return None
    return {"last": b[-1][4], "prev": b[-2][4], "series": [r[4] for r in b[-60:]], "high": max(r[2] for r in b),
            "low": min(r[3] for r in b), "days": len(b), "ts": b[-1][0]}


def world_card(daily_closes, daily_high, daily_low) -> dict | None:
    if len(daily_closes) < 2:
        return None
    return {"last": daily_closes[-1], "prev": daily_closes[-2], "series": daily_closes[-60:],
            "high": max(daily_high), "low": min(daily_low), "days": len(daily_closes)}


def fetch_world() -> dict:
    """토스에 없는 해외 지수·선물·VIX·달러 인덱스: yfinance 일봉 1년."""
    import yfinance as yf
    raw = yf.download(list(WORLD), period="1y", interval="1d", group_by="ticker", auto_adjust=False, progress=False, threads=True)
    out = {}
    for s in WORLD:
        try:
            d = raw[s].dropna(subset=["Close"])
            card = world_card([float(x) for x in d["Close"]], [float(x) for x in d["High"]], [float(x) for x in d["Low"]])
        except Exception:  # noqa: BLE001
            continue
        if card:
            out[s] = card
    return out


class Collector:
    def __init__(self, client, data: Path = DATA, clock=time.time):
        self.client, self.data, self.clock = client, data, clock
        self.path = data / "toss_home.json"
        self.state = load_json(self.path, None) or {}
        for k in ("rankings", "stocks", "indicators", "sectors", "sector_stocks", "investor", "world", "fx_days", "warnings", "errors"):
            self.state.setdefault(k, {})
        self.done: dict[str, float] = {}
        self.panel_done: dict[str, float] = {}

    def get(self, path: str, **params):
        return self.client.request("GET", path, params=params or None)

    # ---------- 작업 목록: (키, 갱신 간격초, 함수) ----------
    def jobs(self) -> list:
        out = [("fx", 60, self.fx), ("cal_KR", 600, lambda: self.calendar("KR")), ("cal_US", 600, lambda: self.calendar("US")),
               ("indicator_prices", 15, self.indicator_prices), ("investor_rank", 120, self.investor_rank)]
        out += [(f"ind_{s}", 300, lambda s=s: self.indicator_candles(s)) for s in INDICATORS]
        out += [(f"inv_{s}", 120, lambda s=s: self.investor_market(s)) for s in ("KOSPI", "KOSDAQ")]
        for d in DURATIONS:
            for c in ("US", "KR"):
                for t in RANK_TYPES:
                    if d == "realtime" and t in NO_REALTIME:
                        continue
                    ttl = 15 if d == "realtime" else 60 if d == "1d" else 600
                    out.append((f"rank_{c}|{t}|{d}", ttl, lambda c=c, t=t, d=d: self.ranking(c, t, d)))
        for c in ("US", "KR"):
            out += [(f"sec_{c}|{t}", 300, lambda c=c, t=t: self.sector_rank(c, t)) for t in SECTOR_TYPES]
            for row in (self.state["sectors"].get(f"{c}|TOP_GAINERS") or [])[:10]:
                sid = row["sectorId"]
                out.append((f"secst_{c}|{sid}", 600, lambda c=c, sid=sid: self.sector_stocks(c, sid)))
        today = datetime.fromtimestamp(self.clock(), KST).date()
        for i in range(1, FX_DAYS + 1):
            day = (today - timedelta(days=i)).isoformat()
            if day not in self.state["fx_days"]:
                out.append((f"fxday_{day}", 86400, lambda day=day: self.fx_day(day)))
        ranked = [r["symbol"] for k, v in self.state["rankings"].items() if k.endswith("|realtime") for r in v["rows"][:10]]
        for s in list(dict.fromkeys(ranked))[:30]:
            out.append((f"warn_{s}", 600, lambda s=s: self.warning(s)))
        return out

    def fx(self):
        r = self.get("/api/v1/exchange-rate", baseCurrency="USD", quoteCurrency="KRW")
        self.state["fx"] = {"rate": _f(r.get("rate")), "ts": r.get("validFrom")}

    def fx_day(self, day: str):
        r = self.get("/api/v1/exchange-rate", dateTime=f"{day}T15:30:00+09:00", baseCurrency="USD", quoteCurrency="KRW")
        self.state["fx_days"][day] = _f(r.get("rate"))
        for old in sorted(self.state["fx_days"])[:-FX_DAYS]:
            del self.state["fx_days"][old]

    def calendar(self, c: str):
        self.state[f"cal_{c}"] = self.get(f"/api/v1/market-calendar/{c}")

    def indicator_prices(self):
        for r in self.get("/api/v1/market-indicators/prices", symbols=",".join(INDICATORS)) or []:
            card = self.state["indicators"].setdefault(r["symbol"], {})
            card["last"] = _f(r.get("lastPrice"))

    def indicator_candles(self, s: str):
        r = self.get(f"/api/v1/market-indicators/{s}/candles", interval="1d", count=200)
        card = indicator_card(r.get("candles"))
        if card:
            self.state["indicators"][s] = card

    def investor_market(self, s: str):
        r = self.get(f"/api/v1/market-indicators/{s}/investor-trading", interval="1d", count=10)
        out = []
        for rec in r.get("records") or []:
            net = {}
            for who in ("individual", "foreigner", "institution", "otherCorporation"):
                x = rec.get(who) or {}
                b, a = _f(x.get("buyAmount")), _f(x.get("sellAmount"))
                net[who] = None if b is None or a is None else b - a
            out.append({"date": rec.get("date"), **net})
        self.state["investor"][s] = out

    def investor_rank(self):
        self.state["investor_rank"] = self.get("/api/v1/rankings/investor-trading", count=10)

    def ranking(self, country: str, kind: str, duration: str):
        r = self.get("/api/v1/rankings", type=kind, marketCountry=country, duration=duration, count=50)
        self.state["rankings"][f"{country}|{kind}|{duration}"] = parse_ranking(r)

    def sector_rank(self, country: str, kind: str):
        r = self.get("/api/v1/sectors/rankings", type=kind, marketCountry=country, duration="1d")
        self.state["sectors"][f"{country}|{kind}"] = (r.get("rankings") or [])[:30]

    def sector_stocks(self, country: str, sid: str):
        r = self.get(f"/api/v1/sectors/{sid}/stocks", marketCountry=country)
        self.state["sector_stocks"][f"{country}|{sid}"] = (r.get("stocks") or [])[:10]

    def wanted_stock_symbols(self) -> list[str]:
        syms = [r["symbol"] for v in self.state["rankings"].values() for r in v["rows"]]
        ir = self.state.get("investor_rank") or {}
        syms += [r["symbol"] for v in ir.values() for k in ("netBuyRankings", "netSellRankings") for r in (v or {}).get(k) or []]
        return list(dict.fromkeys(syms))

    def stocks(self):
        """이름·시장·발행주식수: 없는 종목만 200개씩 묶어 부른다(하루 지나면 다시)."""
        now = self.clock()
        missing = [s for s in self.wanted_stock_symbols() if now - self.state["stocks"].get(s, {}).get("at", 0) > 86400][:200]
        if not missing:
            return
        for r in self.get("/api/v1/stocks", symbols=",".join(missing)) or []:
            self.state["stocks"][r["symbol"]] = {"name": r.get("name"), "english": r.get("englishName"), "market": r.get("market"),
                                                 "type": r.get("securityType"), "shares": _f(r.get("sharesOutstanding")),
                                                 "leverage": _f(r.get("leverageFactor")), "status": r.get("status"), "at": now}

    def warning(self, s: str):
        r = self.get(f"/api/v1/stocks/{s}/warnings")
        self.state["warnings"][s] = [w.get("warningType") for w in r or []]

    # ---------- 고른 종목 ----------
    def panel(self, symbol: str):
        path = home_view.panel_path(self.data, symbol)
        j = load_json(path, None) or {"symbol": symbol}
        now = self.clock()

        def due(key, ttl):
            if now - self.panel_done.get(f"{symbol}:{key}", 0) < ttl:
                return False
            self.panel_done[f"{symbol}:{key}"] = now
            return True

        def attempt(key, fn):
            try:
                j[key] = fn()
            except Exception as e:  # noqa: BLE001
                self.note(f"panel_{key}", e)

        if due("candles", 30):
            attempt("candles", lambda: parse_bars(self.get("/api/v1/candles", symbol=symbol, interval="1d", count=200).get("candles")))
        if due("book", 3):
            attempt("book", lambda: self.get("/api/v1/orderbook", symbol=symbol))
            attempt("trades", lambda: self.get("/api/v1/trades", symbol=symbol, count=15))
            attempt("price", lambda: (self.get("/api/v1/prices", symbols=symbol) or [None])[0])
        if due("limits", 600):
            attempt("limits", lambda: self.get("/api/v1/price-limits", symbol=symbol))
            attempt("warnings", lambda: [w.get("warningType") for w in self.get(f"/api/v1/stocks/{symbol}/warnings") or []])
            if symbol.isdigit():      # 투자자별 매매동향은 국내 종목만 지원
                attempt("investor", lambda: (self.get(f"/api/v1/stocks/{symbol}/investor-trading", count=5).get("records") or []))
        path.parent.mkdir(parents=True, exist_ok=True)
        save_json(path, j)

    def note(self, key: str, e: Exception):
        msg = f"HTTP {e.status}" if getattr(e, "status", None) else type(e).__name__
        self.state["errors"][key.split("_")[0]] = {"message": msg, "at": self.clock()}
        print(f"{key}: {msg}", flush=True)

    def tick(self, limit: int = PER_TICK) -> int:
        """기한이 지난 작업을 오래된 순으로 최대 limit 개 실행한다."""
        now = self.clock()
        for s in home_view.wanted(self.data, now):
            self.panel(s)
        jobs = self.jobs()
        ttls = {k: ttl for k, ttl, _ in jobs}
        due = [(self.done.get(k, 0) + ttl - now, i, k, fn) for i, (k, ttl, fn) in enumerate(jobs) if now - self.done.get(k, 0) >= ttl]
        try:
            self.stocks()                       # 이름이 없으면 순위표가 코드만 보이므로 매 바퀴 먼저(없으면 호출 0)
        except Exception as e:  # noqa: BLE001
            self.note("stocks", e)
        picked = sorted(due)[:limit]
        picked = [p for i, p in enumerate(picked) if not p[2].startswith("fxday_") or not any(q[2].startswith("fxday_") for q in picked[:i])]
        for _, _, key, fn in picked:       # 환율 과거값은 한 바퀴에 하나(MARKET_INFO 초당 3회)
            self.done[key] = now
            ttl = ttls[key]
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                self.done[key] = now - ttl + min(ttl, 30)     # 실패하면 30초 뒤 다시
                self.note(key, e)
                if getattr(e, "status", None) == 429:
                    time.sleep(2)
                    break
        self.state["asof"] = self.clock()
        save_json(self.path, self.state)
        return len(due)


def world_loop(data: Path, stop: threading.Event):
    while not stop.is_set():
        try:
            w = fetch_world()
            if w:
                save_json(data / "toss_home_world.json", {"at": time.time(), "cards": w})
        except Exception as e:  # noqa: BLE001
            print("yfinance:", type(e).__name__, flush=True)
        stop.wait(60)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args(argv)
    load_env()
    from toss_api_client import TossClient
    col = Collector(TossClient(cooldown=0.25))
    stop = threading.Event()
    if a.once:
        save_json(DATA / "toss_home_world.json", {"at": time.time(), "cards": fetch_world()})
        while col.tick(1000):
            pass
        return 0
    threading.Thread(target=world_loop, args=(DATA, stop), daemon=True).start()
    while True:
        try:
            col.tick()
        except Exception as e:  # noqa: BLE001
            print("수집 오류:", type(e).__name__, flush=True)
        time.sleep(0.3)


if __name__ == "__main__":
    raise SystemExit(main())
