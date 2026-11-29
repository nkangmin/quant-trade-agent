"""키 없이 쓰는 무료 공개 자료. 파이썬이 받아 짧게 요약한다 (에이전트가 직접 부르지 않아 토큰이 들지 않는다).

  python scripts/free_data.py      data/free_data.json 갱신

- CBOE VIX 일별 이력: 지금 수준과 1년 안에서의 위치
- FINRA 일별 공매도 거래량: 종목별 공매도 거래 비중 (시장조성 물량이 섞여 있어 40~60% 가 보통)
- Nasdaq 거래정지 목록: 정지 중인 종목은 매수를 막는다
"""
from __future__ import annotations

import csv
import io
import re
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
from common import load_json, save_json  # noqa: E402

VIX_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
SHORT_URL = "https://cdn.finra.org/equity/regsho/daily/CNMSshvol{day}.txt"
HALT_URL = "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts"
AGENT = {"User-Agent": "swarm-research-client"}


def path() -> Path:
    return common.DATA / "free_data.json"


def get(url: str, timeout: int = 20) -> str:
    import requests
    r = requests.get(url, timeout=timeout, headers=AGENT)
    r.raise_for_status()
    return r.text


def parse_vix(text: str) -> dict | None:
    rows = [r for r in csv.DictReader(io.StringIO(text)) if r.get("CLOSE")]
    if len(rows) < 30:
        return None
    last, year = float(rows[-1]["CLOSE"]), [float(r["CLOSE"]) for r in rows[-252:]]
    return {"date": rows[-1]["DATE"], "close": last, "avg20": round(sum(year[-20:]) / len(year[-20:]), 2),
            "percentile_1y": round(sum(v <= last for v in year) / len(year), 2)}


def parse_short(text: str) -> dict[str, float]:
    out = {}
    for line in text.splitlines()[1:]:
        p = line.split("|")
        if len(p) >= 5:
            try:
                total = float(p[4])
                if total > 0:
                    out[p[1]] = round(float(p[2]) / total, 3)
            except ValueError:
                continue
    return out


def parse_halts(text: str) -> list[str]:
    """재개 시각이 없는(아직 정지 중인) 종목."""
    out = []
    for item in re.findall(r"<item>(.*?)</item>", text, re.S):
        symbol = re.search(r"<ndaq:IssueSymbol>\s*([A-Z.]{1,6})\s*</ndaq:IssueSymbol>", item)
        resumed = re.search(r"<ndaq:ResumptionTradeTime>\s*(\d[\d:.]*)\s*</ndaq:ResumptionTradeTime>", item)
        if symbol and not resumed:
            out.append(symbol.group(1))
    return sorted(set(out))


def collect(fetch=get, today: date | None = None, now: float | None = None) -> dict:
    old = load_json(path(), {}) or {}
    out = {"ts": now or time.time(), "vix": old.get("vix"), "short": old.get("short") or {}, "short_date": old.get("short_date"),
           "halts": [], "halts_ok": False, "errors": []}
    try:
        out["vix"] = parse_vix(fetch(VIX_URL)) or out["vix"]
    except Exception as e:  # noqa: BLE001
        out["errors"].append(f"VIX:{type(e).__name__}")
    day = today or date.today()
    for back in range(6):                                   # 휴장일이면 앞 거래일 파일
        d = (day - timedelta(days=back)).strftime("%Y%m%d")
        try:
            ratios = parse_short(fetch(SHORT_URL.format(day=d)))
        except Exception:  # noqa: BLE001
            continue
        if ratios:
            out["short"], out["short_date"] = ratios, d
            break
    try:
        out["halts"], out["halts_ok"] = parse_halts(fetch(HALT_URL)), True
    except Exception as e:  # noqa: BLE001
        out["errors"].append(f"거래정지:{type(e).__name__}")
    save_json(path(), out)
    return out


def halted(symbol: str, now: float | None = None) -> bool:
    j = load_json(path(), {}) or {}
    return bool(j.get("halts_ok")) and (now or time.time()) - float(j.get("ts", 0)) < 3600 and symbol in (j.get("halts") or [])


def vix_line() -> str:
    v = (load_json(path(), {}) or {}).get("vix")
    return f"VIX {v['close']:.1f} (20일 평균 {v['avg20']:.1f}, 1년 중 상위 {1 - v['percentile_1y']:.0%}, {v['date']})" if v else ""


if __name__ == "__main__":
    r = collect()
    print("VIX", r["vix"], "\n공매도 비중 종목", len(r["short"]), r["short_date"], "· 거래정지", len(r["halts"]), "· 오류", r["errors"])
