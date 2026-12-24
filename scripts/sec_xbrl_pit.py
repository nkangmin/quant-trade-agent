"""SEC CompanyFacts(XBRL) 시점 고정 어댑터. 연간(10-K) 값만 쓴다.

as_of 질의는 filed <= as_of 인 사실만 본다(뒤의 공시·정정은 무시). filed 는 날짜뿐이라 당일 장 마감 뒤
접수분도 포함되므로, 장중 신호에는 as_of 를 전날로 준다.
네트워크는 환경변수 SEC_USER_AGENT 가 있을 때만 쓴다. 값은 코드·캐시·오류 문구에 남기지 않는다.
"""
from __future__ import annotations

import json
import os
import time
import urllib.request
from datetime import date
from pathlib import Path

URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{:010d}.json"
CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "sec_companyfacts"
ANNUAL_FORMS = ("10-K", "10-K/A")
REVENUE = ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet")
COST = ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold")


def fetch_company_facts(cik: int, cache_dir: Path | None = None, max_age_s: float = 86400, opener=None) -> dict | None:
    """캐시 우선. SEC_USER_AGENT 가 없으면 캐시(오래돼도)만 쓰고, 캐시도 없으면 None."""
    path = Path(cache_dir or CACHE_DIR) / f"CIK{int(cik):010d}.json"
    agent = os.environ.get("SEC_USER_AGENT", "").strip()
    if path.exists() and (not agent or time.time() - path.stat().st_mtime < max_age_s):
        return json.loads(path.read_text(encoding="utf-8"))
    if not agent:
        return None
    req = urllib.request.Request(URL.format(int(cik)), headers={"User-Agent": agent})
    with (opener or urllib.request.urlopen)(req, timeout=30) as res:
        facts = json.loads(res.read())
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(facts), encoding="utf-8")
    os.replace(tmp, path)
    return facts


def _series(facts: dict, tags, as_of: date, flow: bool, unit: str = "USD") -> dict[date, float]:
    """{기간 끝: 값}. 기간마다 as_of 까지 접수된 가장 최근 판. 앞선 태그가 우선."""
    out: dict[date, float] = {}
    gaap = facts.get("facts", {}).get("us-gaap", {})
    for tag in tags:
        best: dict[date, tuple] = {}
        for x in gaap.get(tag, {}).get("units", {}).get(unit, []):
            if x.get("form") not in ANNUAL_FORMS:
                continue
            filed, end = date.fromisoformat(x["filed"]), date.fromisoformat(x["end"])
            if filed > as_of or end > as_of:
                continue
            if flow and not ("start" in x and 350 <= (end - date.fromisoformat(x["start"])).days <= 380):
                continue
            if not flow and "start" in x:
                continue
            key = (filed, x.get("accn", ""))
            if end not in best or key > best[end][0]:
                best[end] = (key, float(x["val"]))
        for end, (_, val) in best.items():
            out.setdefault(end, val)
    return out


def _div(a, b):
    return None if a is None or b is None or b <= 0 else a / b


def fundamentals(facts: dict, as_of) -> dict:
    """as_of 시점에 알 수 있던 최근 회계연도 지표. 자료가 없는 값은 None(채우지 않는다).

    gross_profitability=매출총이익/총자산, roa=순이익/평균자산, leverage=부채/총자산,
    share_dilution=희석 가중주식수 전년 대비 증가율, accruals=(순이익-영업현금흐름)/평균자산.
    """
    as_of = date.fromisoformat(as_of) if isinstance(as_of, str) else as_of
    flow = lambda *tags, **kw: _series(facts, tags, as_of, True, **kw)       # noqa: E731
    stock = lambda *tags: _series(facts, tags, as_of, False)                 # noqa: E731
    assets, income = stock("Assets"), flow("NetIncomeLoss", "ProfitLoss")
    out = dict.fromkeys(("period_end", "gross_profitability", "roa", "leverage", "share_dilution", "accruals"))
    ends = set(assets) & set(income)
    if not ends:
        return out
    end = max(ends)
    prior = lambda s: next((s[e] for e in sorted(s, reverse=True) if 340 <= (end - e).days <= 390), None)  # noqa: E731

    total, before = assets[end], prior(assets)
    average = total if before is None else (total + before) / 2
    gross = flow("GrossProfit").get(end)
    if gross is None:
        rev, cost = flow(*REVENUE).get(end), flow(*COST).get(end)
        gross = None if rev is None or cost is None else rev - cost
    debt = stock("Liabilities").get(end)
    if debt is None:
        equity = stock("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
                       "StockholdersEquity").get(end)
        debt = None if equity is None else total - equity
    cfo = flow("NetCashProvidedByUsedInOperatingActivities",
               "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations").get(end)
    shares = flow("WeightedAverageNumberOfDilutedSharesOutstanding", unit="shares")
    change = _div(shares.get(end), prior(shares))
    out.update(period_end=end.isoformat(),
               gross_profitability=_div(gross, total),
               roa=_div(income[end], average),
               leverage=_div(debt, total),
               share_dilution=None if change is None else change - 1,
               accruals=None if cfo is None else _div(income[end] - cfo, average))
    return out
