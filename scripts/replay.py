"""과거 시점 재현 모의투자: 지정한 시각까지의 데이터만으로 파일을 만들고, 그 가격으로 가상 체결한다.

  python scripts/replay.py snapshot --cutoff "2026-11-25 23:31"     (한국시간) 그 시각까지의 시세·차트·뉴스·커뮤니티
  python scripts/replay.py execute                                  data/proposal.json 을 컷오프 가격으로 가상 체결
  python scripts/replay.py report --lesson "..."                    텔레그램 보고서 + 매매일지 엑셀
  python scripts/replay.py end                                      재현 종료 (실시간 수집은 services.py start 로 다시 켠다)

컷오프 이후의 봉·글은 저장하지 않는다. 과거 호가와 과거 Reddit 언급 집계는 제공처가 없어 비워 둔다.
모의투자 전용이며 주문 API 를 부르지 않는다.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import execute_order  # noqa: E402
import fees  # noqa: E402
import fetch_market_data as fmd  # noqa: E402
import live_feed  # noqa: E402
import log_step  # noqa: E402
import market_feed  # noqa: E402
import modes  # noqa: E402
import news_feed  # noqa: E402
import risk_calculator  # noqa: E402
import screener  # noqa: E402
import ta_engine  # noqa: E402
import trade_journal  # noqa: E402
from common import DATA, load_json, save_json  # noqa: E402

KST = timezone(timedelta(hours=9))
NY = trade_journal.NY
FLAG = DATA / "replay_active.json"
SIM = DATA / "sim_state.json"                                   # 재현 전용 가상 장부
LIVE_ONLY = ["charts", "ta", "toss", "news", "orderbook"]          # 현재 시세가 든 폴더
LIVE_FILES = ["news_raw.json", "community_trends.json", "news_digest.md", "ta_report.md", "today_market.md",
              "market_meta.json", "universe_dynamic.json", "focus.json"]


def parse_cutoff(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=KST)


def bars_before(rows: list[list], cutoff_ts: float, seconds: int = 60) -> list[list]:
    """컷오프 시각까지 '마감된' 봉만. rows = [[시작시각, o, h, l, c, v]]."""
    return [r for r in rows if r[0] + seconds <= cutoff_ts]


def items_before(items: list[dict], cutoff_ts: float, hours: float = 36) -> list[dict]:
    """시각이 확인되는 글 중 컷오프 이전 것만. 시각을 모르는 글은 버린다."""
    return [i for i in items if i.get("ts") and cutoff_ts - hours * 3600 <= i["ts"] <= cutoff_ts]


# ---------------------------------------------------------------- 수집
def daily_history(symbols: list[str], ny_day: date) -> dict[str, pd.DataFrame]:
    """컷오프 날짜 '이전' 일봉만 (당일 일봉은 종가가 들어 있으므로 제외)."""
    out = market_feed.download(symbols, "1d", "2y")
    return {s: d[[ix.date() < ny_day for ix in d.index]] for s, d in out.items()}


def minute_bars(client, symbol: str, cutoff: datetime) -> list[list]:
    before = (cutoff - timedelta(minutes=1)).isoformat(timespec="milliseconds")
    r = client.request("GET", "/api/v1/candles", params={"symbol": symbol, "interval": "1m", "count": 200, "before": before})
    rows = sorted(live_feed.parse_candles(r.get("candles")), key=lambda x: x[0])
    return bars_before(rows, cutoff.timestamp())


def google_news(query: str, ny_day: date, limit: int = 30) -> list[dict]:
    q = f"{query} after:{ny_day - timedelta(days=1)} before:{ny_day + timedelta(days=1)}"
    url = f"https://news.google.com/rss/search?q={urllib.parse.quote(q)}&hl=en-US&gl=US&ceid=US:en"
    return news_feed.parse_rss(news_feed._get(url), "Google News", limit=100)[:100]


def stocktwits_before(symbols: list[str], cutoff_ts: float, fetch=None) -> tuple[dict[str, list], list[str]]:
    """글 번호는 시간순으로 커지므로, 번호당 시간을 추정해 컷오프 직전 글부터 받는다."""
    fetch = fetch or news_feed._get
    base = "https://api.stocktwits.com/api/2/streams/symbol/{s}.json"

    def page(sym, max_id=None):
        url = base.format(s=sym) + (f"?max={max_id}" if max_id else "")
        return json.loads(fetch(url)).get("messages") or []

    ts_of = lambda m: news_feed._parse_ts(m.get("created_at") or "")   # noqa: E731
    out, errors = {}, []
    try:
        now_msg = page("SPY")[0]
        far = page("SPY", now_msg["id"] - 3_000_000)[0]
        rate = (now_msg["id"] - far["id"]) / max(ts_of(now_msg) - ts_of(far), 1)     # 초당 글 번호 증가량
        guess = int(now_msg["id"] - (ts_of(now_msg) - cutoff_ts) * rate)
        probe = page("SPY", guess)[0]
        guess += int((cutoff_ts - ts_of(probe)) * rate)
    except Exception as e:  # noqa: BLE001
        return {}, [f"StockTwits 과거 위치 추정 실패({type(e).__name__})"]
    for s in symbols:
        try:
            msgs = page(s, guess)
            got = news_feed.parse_stocktwits({"messages": msgs}, limit=30)
            out[s] = items_before(got, cutoff_ts, hours=24)
        except Exception:  # noqa: BLE001
            errors.append(s)
        time.sleep(0.4)
    return out, errors


# ---------------------------------------------------------------- 스냅샷
def archive_live(dest: Path) -> None:
    """현재 시세·뉴스를 재현 폴더로 옮겨, 에이전트와 화면에 미래 정보가 섞이지 않게 한다."""
    dest.mkdir(parents=True, exist_ok=True)
    for name in LIVE_ONLY + LIVE_FILES:
        src = DATA / name
        if src.exists():
            target = dest / name
            if target.exists():
                shutil.rmtree(target) if target.is_dir() else target.unlink()
            shutil.move(str(src), str(target))


def snapshot(cutoff: datetime) -> dict:
    cutoff_ts = cutoff.timestamp()
    ny_day = cutoff.astimezone(NY).date()
    mode = modes.get_mode()
    old_dyn = load_json(DATA / "universe_dynamic.json", {}) or {}
    old_meta = load_json(DATA / "market_meta.json", {}) or {}
    earnings = {**(old_meta.get("earnings") or {}), **(old_dyn.get("earnings") or {})}    # 발표 '예정일'은 미리 공개된 정보
    pool = sorted(set(common.UNIVERSE) | set(modes.SCALP_CANDIDATES if mode != "beast" else modes.BEAST_CANDIDATES))
    archive_live(DATA / "replay" / "live_before")
    save_json(FLAG, {"cutoff_kst": cutoff.strftime("%Y-%m-%d %H:%M"), "cutoff_ny": cutoff.astimezone(NY).strftime("%Y-%m-%d %H:%M"),
                     "ts": cutoff_ts, "ny_day": ny_day.isoformat()})

    daily = daily_history(pool + ["^VIX"], ny_day)
    assert all(d.index[-1].date() < ny_day for d in daily.values() if len(d)), "당일 이후 일봉이 섞였습니다"

    from toss_api_client import TossClient
    client = TossClient(cooldown=0.25)
    minutes, failed = {}, []
    for s in pool:
        try:
            rows = minute_bars(client, s, cutoff)
            if rows:
                minutes[s] = rows
        except Exception as e:  # noqa: BLE001
            failed.append(f"{s}:{str(e)[:40]}")

    table = {s: screener.metrics(daily[s]) for s in pool if s in daily}
    ranked = screener.rank("scalp" if mode == "long" else mode, {s: table.get(s) for s in pool})
    dynamic = {"built_at": cutoff.isoformat(), "symbols": {mode: ranked if len(ranked) >= 5 else []},
               "earnings": earnings, "notes": {}, "trending": {}}
    tradable = [s for s in modes.universe_for(mode, dynamic) if s in minutes]
    open_ts = datetime.combine(ny_day, datetime.min.time(), NY).replace(hour=9, minute=30).timestamp()
    prices, quotes, analyses = {}, [], []
    to_rows = lambda d: [[int(pd.Timestamp(ix).timestamp()) + 5 * 3600] + [float(r[k]) for k in ("open", "high", "low", "close", "volume")]   # noqa: E731
                         for ix, r in d.iterrows()]
    (DATA / "charts").mkdir(exist_ok=True)
    (DATA / "toss").mkdir(exist_ok=True)
    (DATA / "ta").mkdir(exist_ok=True)
    bench = daily.get("QQQ")
    for s in tradable:
        d, m = daily.get(s), minutes.get(s)
        if d is None or len(d) < 60 or not m:
            continue
        px, prev = m[-1][4], float(d["close"].iloc[-1])
        prices[s] = round(px, 2)
        pre = [r for r in m if r[0] < open_ts]
        first = [r for r in m if r[0] >= open_ts]
        quotes.append((s, px, px / prev - 1, min((r[3] for r in pre), default=None), max((r[2] for r in pre), default=None),
                       sum(r[5] for r in first)))
        frame = pd.DataFrame(m, columns=["t", "open", "high", "low", "close", "volume"])
        frame.index = pd.to_datetime(frame.pop("t"), unit="s")
        five = frame.resample("5min").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
        a = ta_engine.analyze(d, five, bench if s != "QQQ" else None, mode=mode, symbol=s)
        analyses.append(a)
        save_json(DATA / "ta" / f"{s}.json", a)
        d_rows = to_rows(d)
        if first:                                     # 당일 봉은 개장 후 컷오프까지의 값만
            d_rows.append([int(open_ts), first[0][1], max(r[2] for r in first), min(r[3] for r in first), first[-1][4], sum(r[5] for r in first)])
        save_json(DATA / "toss" / f"{s}.json", {"symbol": s, "asof": cutoff.strftime("%Y-%m-%dT%H:%M:00"), "m1": m, "d1": d_rows,
                                                "pages": {}, "cursor": {}})
        save_json(DATA / "toss" / f"{s}.quote.json", {"price": {"last": px, "ts": cutoff.isoformat()}, "trades": []})

    # 시장 요약(컷오프 가격을 '현재가'로)
    hist = {}
    for t in common.UNIVERSE + ["^VIX"]:
        if t in daily:
            close = daily[t]["close"].copy()
            if t in prices:
                close.loc[pd.Timestamp(ny_day)] = prices[t]
            hist[t] = pd.DataFrame({"Close": close})

    # 뉴스
    items, errors = news_feed.collect()
    for q in ["stock market", "stocks (site:reuters.com OR site:bloomberg.com OR site:cnbc.com)", "premarket movers"]:
        try:
            items += google_news(q, ny_day)
        except Exception:  # noqa: BLE001
            errors.append(f"Google:{q[:20]}")
    items = items_before(items, cutoff_ts)
    focus = [s for s, *_ in sorted(quotes, key=lambda q: -abs(q[2]))[:10]]
    focus = list(dict.fromkeys(common.ATTACK + focus))[:18]
    sym_news = {}
    for s in focus:
        try:
            got = items_before(google_news(f"{s} stock", ny_day), cutoff_ts)
        except Exception:  # noqa: BLE001
            errors.append(f"Google:{s}")
            got = []
        sym_news[s] = sorted(got, key=lambda x: -x["ts"])[:20]
    community, c_errors = stocktwits_before(focus, cutoff_ts)

    (DATA / "news").mkdir(exist_ok=True)
    for s in focus:
        save_json(DATA / "news" / f"{s}.json", {
            "symbol": s, "ts": cutoff_ts, "news": [{k: i[k] for k in ("src", "title", "ts")} for i in sym_news.get(s, [])],
            "community": sorted(community.get(s, []), key=lambda x: -x["ts"])[:20], "errors": []})
    allnews = items + [{**i, "title": f"[{s}] {i['title']}"} for s, v in sym_news.items() for i in v[:4]]
    save_json(DATA / "news_raw.json", {"ts": cutoff_ts, "items": sorted(allnews, key=lambda x: -x["ts"])[:300], "errors": errors})
    save_json(DATA / "community_trends.json", {"ts": cutoff_ts, "trending": [], "errors": ["과거 시점의 언급 집계는 제공되지 않음"]})

    mood = []
    for s, v in community.items():
        if v:
            bull, bear = sum(i["mood"] == "Bullish" for i in v), sum(i["mood"] == "Bearish" for i in v)
            mood.append((s, len(v), bull, bear))
    digest = news_feed.build_digest(items, modes.all_known_symbols() | set(pool), now=cutoff_ts, max_chars=1500)
    extra = ["커뮤니티(StockTwits, 컷오프 직전 최대 30글): " + ", ".join(f"{s} 강세{b}/약세{r}" for s, _, b, r in mood)]
    for s in focus:
        heads = [f"{news_feed.when(i['ts'])} {i['title'][:80]}" for i in sym_news.get(s, [])[:2]]
        if heads:
            extra.append(f"{s}: " + " | ".join(heads))
    (DATA / "news_digest.md").write_text((digest + "\n" + "\n".join(extra))[:5000], encoding="utf-8")

    data = {"hist": hist, "earnings": earnings, "source": "REPLAY(YFINANCE+TOSS)",
            "news": {t: [i["title"][:70] for i in sym_news.get(t, [])[:2]] for t in common.ATTACK}}
    md, meta = fmd.build(data, today=ny_day)
    note = (f"\n\n## 재현 기준\n한국 {cutoff:%Y-%m-%d %H:%M} (뉴욕 {cutoff.astimezone(NY):%H:%M}, 개장 1분 후). 이 시각 이후 정보는 없다. "
            "시세는 컷오프 가격, VIX·지표는 전일 마감 기준. 호가 정보 없음.")
    (DATA / "today_market.md").write_text(md + note, encoding="utf-8")
    meta["prices"] = {**meta.get("prices", {}), **prices}
    meta["replay"] = cutoff.strftime("%Y-%m-%d %H:%M")
    save_json(DATA / "market_meta.json", meta)

    report = ta_engine.render_report(analyses, mode, meta["regime"], max_chars=2600)
    lines = ["", f"## 개장 직후 시세 (한국 {cutoff:%H:%M} 기준: 현재가, 전일 종가 대비, 장전 저가~고가, 첫 1분 거래량)"]
    for s, px, chg, lo, hi, vol in sorted(quotes, key=lambda q: -abs(q[2])):
        rng = f"{lo:.2f}~{hi:.2f}" if lo is not None else "-"
        lines.append(f"{s} {px:.2f} {chg:+.2%} | {rng} | {vol:,.0f}")
    (DATA / "ta_report.md").write_text(report + "\n".join(lines) + "\n", encoding="utf-8")

    save_json(DATA / "universe_dynamic.json", dynamic)
    modes.write_brief(mode)
    reset_sim(ny_day.isoformat())
    return {"mode": mode, "regime": meta["regime"], "symbols": len(prices), "news": len(items),
            "symbol_news": sum(map(len, sym_news.values())), "community": sum(map(len, community.values())),
            "failed": failed[:5], "news_errors": errors[:8], "community_errors": c_errors[:5],
            "latest_bar_kst": datetime.fromtimestamp(max(r[-1][0] for r in minutes.values()), KST).strftime("%H:%M:%S"),
            "latest_item_kst": news_feed.when(max((i["ts"] for i in allnews), default=0))}


def reset_sim(ny_day: str, capital: float = 1000.0) -> None:
    """가상 장부를 새로 만들고, 같은 날짜의 이전 재현 매매 기록은 지운다."""
    common.save_state(common.default_state(capital), SIM)
    p = trade_journal.log_path()
    if p.exists():
        keep = [ln for ln in p.read_text(encoding="utf-8").splitlines()
                if not (f'"date": "{ny_day}"' in ln and "모의(재현)" in ln)]
        p.write_text("".join(ln + "\n" for ln in keep), encoding="utf-8")


def _journal_fill(state: dict, order: dict, res: dict, when: datetime, mode: str) -> None:
    qty, px = float(res["filled_qty"]), float(res["avg_price"])
    entry = {"ticker": order["ticker"], "side": order["side"].upper(), "status": "체결" if qty else "거부",
             "qty": qty or order.get("qty"), "price": px or order.get("limit_price"), "amount": round(qty * px, 2),
             "fee": res.get("fee"), "realized_pnl": round(res["realized_pnl"], 2) if res.get("realized_pnl") is not None else None,
             "method": "과거시점 가상체결", "stop_loss": order.get("stop_loss"), "target": order.get("target"), "mode": mode,
             "reason": order.get("reason", ""), "book": "모의(재현)"}
    trade_journal.record(entry, now=when)
    if qty:
        state["trades_today"].append({**{k: entry[k] for k in ("ticker", "side", "qty", "price", "amount", "method", "stop_loss", "target", "reason")},
                                      "time": when.strftime("%H:%M:%S")})


def exit_price(bar: list, stop: float | None, target: float | None) -> tuple[str, float] | None:
    """1분봉 [t,o,h,l,c,v] 에서 손절·목표 체결. 둘 다 닿으면 불리한 손절이 먼저라고 본다. 갭이면 시가에 체결."""
    o, h, low = bar[1], bar[2], bar[3]
    if stop and low <= stop:
        return "손절", min(o, stop)
    if target and h >= target:
        return "목표 도달", max(o, target)
    return None


def session_bars(client, symbol: str, start_ts: float, end_ts: float) -> list[list]:
    before = datetime.fromtimestamp(end_ts - 60, KST).isoformat(timespec="milliseconds")
    rows: list[list] = []
    for _ in range(8):
        r = client.request("GET", "/api/v1/candles", params={"symbol": symbol, "interval": "1m", "count": 200, "before": before})
        got = live_feed.parse_candles(r.get("candles"))
        rows = live_feed.merge(rows, got, 3000)
        before = r.get("nextBefore")
        if not before or (rows and rows[0][0] <= start_ts):
            break
    return [x for x in rows if start_ts <= x[0] < end_ts]


def play(seconds: float = 180, client=None, sleep=time.sleep, bars: dict | None = None) -> dict:
    """결정 시각 이후의 정규장을 빠르게 재생한다: 손절·목표 체결, 남은 것은 장 마감가에 청산. 비용·미끄러짐 반영."""
    flag = load_json(FLAG, None)
    if not flag:
        raise SystemExit("재현 중이 아닙니다.")
    ny_day = date.fromisoformat(flag["ny_day"])
    start = float(flag["ts"])
    close = datetime.combine(ny_day, datetime.min.time(), NY).replace(hour=16).timestamp()
    state = common.load_state(SIM)
    mode = modes.get_mode()
    held = list(state["positions"])
    if bars is None:
        if client is None:
            from toss_api_client import TossClient
            client = TossClient(cooldown=0.25)
        bars = {s: session_bars(client, s, start - 30, close) for s in held}
    by_time: dict[float, dict] = {}
    for s, rows in bars.items():
        for r in rows:
            if r[0] >= start - 30:
                by_time.setdefault(r[0], {})[s] = r
    times = sorted(by_time)
    frames = max(1, int(seconds / 0.5))
    step = max(1, len(times) // frames + 1)
    files = {s: load_json(DATA / "toss" / f"{s}.json", {"symbol": s, "m1": [], "d1": []}) for s in held}
    last = {s: state["positions"][s]["avg_price"] for s in held}
    events, curve = [], []

    def sell(sym, price, why, ts):
        pos = state["positions"][sym]
        order = {"ticker": sym, "side": "SELL", "qty": pos["qty"], "limit_price": fees.slipped("SELL", price),
                 "stop_loss": pos.get("stop_loss"), "target": pos.get("target"), "reason": why}
        res = execute_order.paper_fill(state, order, mode)
        when = datetime.fromtimestamp(ts + 59, KST)
        _journal_fill(state, order, res, when, mode)
        pnl = res.get("realized_pnl") or 0
        events.append({"time": when.strftime("%H:%M"), "symbol": sym, "why": why, "price": res["avg_price"], "pnl": round(pnl, 2)})
        log_step.say("19", f"[{when:%H:%M}] {sym} {why} 매도 ${res['avg_price']:,.2f} · 손익 {pnl:+.2f}$ (비용 반영)")

    for i, ts in enumerate(times):
        for s, bar in by_time[ts].items():
            last[s] = bar[4]
            f = files[s]
            f["m1"] = live_feed.merge(f["m1"], [bar], 3000)
            if f["d1"]:
                d = f["d1"][-1]
                d[2], d[3], d[4], d[5] = max(d[2], bar[2]), min(d[3], bar[3]), bar[4], d[5] + bar[5]
            if s in state["positions"]:
                pos = state["positions"][s]
                hit = exit_price(bar, pos.get("stop_loss"), pos.get("target"))
                if hit:
                    sell(s, hit[1], hit[0], ts)
        if i % step == 0 or i == len(times) - 1:
            sim = datetime.fromtimestamp(ts, KST)
            state["last_prices"].update(last)
            common.save_state(state, SIM)
            for s, f in files.items():
                f["asof"] = sim.strftime("%Y-%m-%dT%H:%M:00")
                save_json(DATA / "toss" / f"{s}.json", f)
                save_json(DATA / "toss" / f"{s}.quote.json", {"price": {"last": last[s], "ts": sim.isoformat()}, "trades": []})
            save_json(FLAG, {**flag, "sim_time": sim.strftime("%m-%d %H:%M")})
            curve.append((sim.strftime("%H:%M"), round(common.equity(state, state["last_prices"]), 2)))
            log_step.stage(f"장 재생 {sim:%H:%M} · 평가자산 ${curve[-1][1]:,.2f}")
            sleep(0.5)
    end_ts = times[-1] if times else start
    for s in list(state["positions"]):
        sell(s, last[s], "장 마감 청산", end_ts)
    state["last_prices"].update(last)
    equity = round(common.equity(state, state["last_prices"]), 2)
    state["history"] = [{"date": (ny_day - timedelta(days=1)).isoformat(), "equity": state["initial_capital"]},
                        {"date": ny_day.isoformat(), "equity": equity}]
    common.save_state(state, SIM)
    log_step.stage(f"장 마감: 평가자산 ${equity:,.2f}")
    return {"bars": len(times), "events": events, "final_equity": equity, "pnl": round(equity - state["initial_capital"], 2),
            "low": min((v for _, v in curve), default=equity), "high": max((v for _, v in curve), default=equity)}


# ---------------------------------------------------------------- 체결·보고
def execute(proposal_path: Path | None = None) -> dict:
    common.load_env()
    if not common.is_paper():
        raise SystemExit("재현 체결은 모의투자에서만 합니다.")
    flag = load_json(FLAG, None)
    if not flag:
        raise SystemExit("재현 중이 아닙니다. 먼저 snapshot 을 실행하세요.")
    proposal = load_json(proposal_path or (DATA / "proposal.json"), {}) or {}
    market = risk_calculator.load_market_meta()
    state = common.load_state(SIM)
    mode = modes.get_mode()
    at = datetime.fromtimestamp(flag["ts"], KST)
    orders = []
    for o in proposal.get("orders", []):
        px = market["prices"].get(o.get("ticker"))
        # 컷오프 가격에 미끄러짐을 더해 체결한다 (제안가가 아니라)
        orders.append({**o, "limit_price": fees.slipped(o["side"], px)} if px else o)
    verdict = risk_calculator.validate_orders({"orders": orders}, state, market, today=date.fromisoformat(flag["ny_day"]), mode=mode)
    results = []
    if verdict["verdict"] == "APPROVED":
        for i, o in enumerate(sorted(orders, key=lambda x: 0 if x["side"].upper() == "SELL" else 1)):
            res = execute_order.paper_fill(state, o, mode)
            _journal_fill(state, o, res, at + timedelta(seconds=i + 1), mode)
            results.append({"ticker": o["ticker"], "side": o["side"], **res})
        state["last_prices"].update(market["prices"])
        common.save_state(state, SIM)
    out = {"executed": verdict["verdict"] == "APPROVED", "verdict": verdict, "results": results, "mode": "PAPER", "invest_mode": mode}
    save_json(DATA / "executions.json", out)
    return out


def report(lesson: str, outcome: str = "SUCCESS", send: bool = True) -> str:
    import send_telegram as st
    flag = load_json(FLAG, {}) or {}
    state = common.load_state(SIM)
    market = load_json(DATA / "market_meta.json", {}) or {}
    exe = load_json(DATA / "executions.json", {}) or {}
    if lesson and send:
        common.add_lesson(lesson, outcome)
    import letter
    text = "[과거 시점 모의투자 · 가상 자금]\n" + letter.build(
        state, market, {"mode": modes.get_mode(), "start_equity": state.get("initial_capital")}, trade_journal.load(flag["ny_day"]),
        lesson, now=datetime.strptime(flag["cutoff_kst"], "%Y-%m-%d %H:%M"))
    if not send:
        return text
    n = st.send_telegram(text)
    journal = st.send_journal(state, flag["ny_day"])
    return f"보고서 {n}개 메시지 전송 · 매매일지 {journal}"


def end() -> str:
    try:
        FLAG.unlink()
    except OSError:
        return "재현 중이 아닙니다."
    return "재현을 끝냈습니다. 실시간 수집은 python scripts/services.py start 로 다시 켜세요."


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["snapshot", "execute", "play", "report", "end"])
    ap.add_argument("--cutoff", help="한국시간 'YYYY-MM-DD HH:MM'")
    ap.add_argument("--lesson", default="")
    ap.add_argument("--outcome", default="SUCCESS")
    ap.add_argument("--no-send", action="store_true")
    ap.add_argument("--seconds", type=float, default=180, help="play: 장 재생에 쓸 시간")
    a = ap.parse_args(argv)
    common.load_env()
    if a.cmd == "snapshot":
        print(json.dumps(snapshot(parse_cutoff(a.cutoff)), ensure_ascii=False, indent=2))
    elif a.cmd == "execute":
        print(json.dumps(execute(), ensure_ascii=False, indent=2))
    elif a.cmd == "play":
        print(json.dumps(play(a.seconds), ensure_ascii=False, indent=2))
    elif a.cmd == "report":
        print(report(a.lesson, a.outcome, send=not a.no_send))
    else:
        print(end())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
