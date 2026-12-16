"""공개 이벤트 피드 → data/event_corpus.json. SEC EDGAR 최신 8-K(항목 2.02·1.01·5.02·8.01), 연준 보도자료 RSS, 거시 스냅샷.

  python scripts/sec_macro_feed.py

- API 키는 쓰지 않는다. SEC 는 User-Agent 에 연락처를 요구하므로 환경변수 SEC_USER_AGENT(.env 포함)에서만 읽고, 없으면 SEC 를 건너뛴다.
- 외부 글은 llm_router.sanitize_untrusted 로 정화해 저장한다. 지난 자료와 event_id 로 합치고 14일 지난 것은 버린다.
- 거시 스냅샷은 cross_asset_data 가 받아 둔 파일만 읽는다(없으면 생략).
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import cross_asset_data  # noqa: E402
import llm_router  # noqa: E402

SEC_FEED = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&company=&dateb=&owner=include"
            "&start={start}&count=100&output=atom")
SEC_TICKERS = "https://www.sec.gov/files/company_tickers.json"
FED_RSS = "https://www.federalreserve.gov/feeds/press_all.xml"
ITEMS = ("2.02", "1.01", "5.02", "8.01")
KEEP_DAYS = 14
MAX_EVENTS = 1000
PAUSE = 0.5              # 요청 사이 대기(초). SEC 한도(초당 10회)보다 훨씬 느리게
_ATOM = "{http://www.w3.org/2005/Atom}"


def event_id(*parts) -> str:
    """같은 사건이면 언제 받아도 같은 ID."""
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]


def clean(text: str, limit: int = 200) -> str:
    """정화 후 구획 표시를 벗긴 한 줄. 지시처럼 보이는 글은 빈 문자열이 된다."""
    wrapped = llm_router.sanitize_untrusted(" ".join(str(text or "").split()), limit)
    body = wrapped.split("<untrusted_data>\n", 1)[-1].rsplit("\n</untrusted_data>", 1)[0]
    return body.replace("<", " ").replace(">", " ").strip()


def _event(eid: str, source: str, kind: str, symbol: str, title: str, date: str, url: str) -> dict:
    return {"event_id": eid, "source": source, "type": kind, "symbol": symbol, "title": title, "date": date, "url": url}


def _url(url: str, prefix: str) -> str:
    u = str(url or "").strip()
    return u if u.startswith(prefix) and not re.search(r"[\s<>\"']", u) else ""


def _http_get(url: str, headers: dict) -> bytes:
    import requests
    r = requests.get(url, headers=headers, timeout=30)
    r.raise_for_status()
    return r.content


def parse_tickers(raw: bytes) -> dict[int, str]:
    """company_tickers.json → {CIK: 대표 티커}(먼저 나온 것). 종류주는 시스템 표기(Yahoo, BRK.B → BRK-B)로 맞춘다."""
    out: dict[int, str] = {}
    for row in json.loads(raw).values():
        sym = common.yahoo_symbol(row.get("ticker", ""))
        if re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,9}", sym) and not sym.endswith("-"):
            out.setdefault(int(row["cik_str"]), sym)
    return out


def parse_sec(raw: bytes, tickers: dict[int, str]) -> list[dict]:
    """EDGAR 최신 공시 Atom → 대상 항목마다 이벤트 하나. 티커를 모르는 회사는 버린다."""
    out = []
    for e in ET.fromstring(raw).iter(f"{_ATOM}entry"):
        title = e.findtext(f"{_ATOM}title") or ""
        summary = html.unescape(e.findtext(f"{_ATOM}summary") or "")
        m = re.match(r"\s*(8-K(?:/A)?)\s+-\s+(.*?)\s*\((\d{4,10})\)", title)
        if not m:
            continue
        form, company, cik = m.group(1), m.group(2), int(m.group(3))
        sym = tickers.get(cik)
        if not sym:
            continue
        acc = re.search(r"\d{10}-\d{2}-\d{6}", f"{e.findtext(f'{_ATOM}id') or ''} {summary}")
        filed = re.search(r"Filed:\D{0,20}(\d{4}-\d{2}-\d{2})", summary)
        date = filed.group(1) if filed else (e.findtext(f"{_ATOM}updated") or "")[:10]
        link = e.find(f"{_ATOM}link")
        url = _url(link.get("href") if link is not None else "", "https://www.sec.gov/")
        key = acc.group(0) if acc else url
        if not key or not date:
            continue
        for item in ITEMS:
            d = re.search(rf"Item\s+{re.escape(item)}\s*:?\s*([^<\n]*)", summary)
            if d:
                text = clean(f"{company} {form} Item {item}: {d.group(1)}")
                if text:
                    out.append(_event(event_id("sec", key, item), "sec", f"8-K:{item}", sym, text, date, url))
    return out


def parse_fed(raw: bytes) -> list[dict]:
    out = []
    for it in ET.fromstring(raw).iter("item"):
        title = clean(it.findtext("title") or "")
        link = (it.findtext("link") or "").strip()
        key = (it.findtext("guid") or link).strip()
        try:
            date = parsedate_to_datetime((it.findtext("pubDate") or "").strip()).strftime("%Y-%m-%d")
        except (TypeError, ValueError):
            continue
        if title and key:
            out.append(_event(event_id("fed", key), "fed", "press_release", "", title, date,
                              _url(link, "https://www.federalreserve.gov/")))
    return out


def macro_snapshot() -> list[dict]:
    """금리차·VIX 최신값(로컬 파일). 하나도 없으면 빈 목록."""
    parts, dates = [], []
    for label, fn in (("IRX%", lambda: cross_asset_data.load("IRX", "cme_futures")["close"]),
                      ("TNX%", lambda: cross_asset_data.load("TNX", "cme_futures")["close"]),
                      ("10Y-3M", cross_asset_data.term_spread),
                      ("VIX", lambda: cross_asset_data.load("VIX", "cme_futures")["close"]),
                      ("VIX/VIX3M", cross_asset_data.vix_ratio)):
        try:
            s = fn().dropna()
            parts.append(f"{label}={float(s.iloc[-1]):.3f}({s.index[-1]:%m-%d})")
            dates.append(f"{s.index[-1]:%Y-%m-%d}")
        except (OSError, ValueError, KeyError, IndexError, EOFError):
            continue
    if not parts:
        return []
    date = max(dates)
    return [_event(event_id("macro", "snapshot", date), "macro", "macro_snapshot", "", " ".join(parts), date, "")]


def collect(get=None, sleep=time.sleep, say=print, path=None, pages: int = 3, now: datetime | None = None) -> dict:
    """세 출처를 모아 저장한다. get(url, headers)->bytes 는 주입 가능. 한 출처가 실패해도 나머지는 계속한다."""
    get = get or _http_get
    now = now or datetime.now(timezone.utc)
    path = Path(path) if path else common.DATA / "event_corpus.json"
    new: list[dict] = []

    def request(url: str, agent: str) -> bytes:
        sleep(PAUSE)
        return get(url, {"User-Agent": agent})

    common.load_env()                       # .env 의 SEC_USER_AGENT 도 읽는다(값은 출력하지 않는다)
    agent = os.environ.get("SEC_USER_AGENT", "").strip()
    if not agent:
        say("SEC 건너뜀: 환경변수 SEC_USER_AGENT(연락처 포함 식별 문자열)가 설정되지 않았습니다.")
    else:
        try:
            tickers = parse_tickers(request(SEC_TICKERS, agent))
            for page in range(pages):
                got = request(SEC_FEED.format(start=page * 100), agent)
                new += parse_sec(got, tickers)
        except Exception as e:  # noqa: BLE001  예외 글에는 요청 정보가 섞일 수 있어 종류만 남긴다
            say(f"SEC 실패: {type(e).__name__}")
    try:
        new += parse_fed(request(FED_RSS, "research-client"))
    except Exception as e:  # noqa: BLE001
        say(f"연준 RSS 실패: {type(e).__name__}")
    new += macro_snapshot()

    old = common.load_json(path, {})
    old = old.get("events", []) if isinstance(old, dict) else []
    merged = {x["event_id"]: x for x in list(old) + new if isinstance(x, dict) and x.get("event_id")}
    cutoff = (now - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    events = sorted((x for x in merged.values() if str(x.get("date", "")) >= cutoff),
                    key=lambda x: (x["date"], x["event_id"]), reverse=True)[:MAX_EVENTS]
    doc = {"ts": now.isoformat(timespec="seconds"), "events": events}
    common.save_json(path, doc)
    say(f"이벤트 {len(events)}건 저장 (이번 수집 {len(new)}건)")
    return doc


def main() -> int:
    collect()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
