"""모의투자 일일 성적표: 거래일마다 평가자산을 QQQ·'규칙만' 그림자 장부와 나란히 기록한다.

  python scripts/scorecard.py record     오늘(뉴욕) 성적을 한 줄 남긴다 (장 마감 뒤). 같은 날은 덮어쓴다.
  python scripts/scorecard.py            지금까지의 요약

기록하지 않은 날은 나중에 지어 채우지 않는다. 재현·연습 장부는 쓰지 않고 실제 모의 장부만 쓴다.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import shadow  # noqa: E402
from common import load_json, save_json  # noqa: E402
from safety import NY, market_open_local  # noqa: E402

MIN_DAYS = 60                # 이보다 적으면 실력과 운을 구분할 수 없다고 표시한다
KEEP = 1500


def path() -> Path:
    return common.DATA / "scorecard.json"


def rows() -> list[dict]:
    return load_json(path(), []) or []


def trading_day(now: datetime) -> bool:
    return market_open_local(now.replace(hour=10, minute=0, second=0, microsecond=0))[0]


def qqq_close(day: str, download=None) -> float | None:
    return _close("QQQ", day, download)


def spy_close(day: str, download=None) -> float | None:
    """SPY 종가 (QQQ 와 같은 수집 방식: market_feed.download 일봉 → 시세 수집기 charts/SPY.json). 없으면 None."""
    return _close("SPY", day, download)


def _close(sym: str, day: str, download=None) -> float | None:
    import market_feed
    data = (download or market_feed.download)([sym], "1d", "10d")
    d = data.get(sym)
    if d is not None:
        hit = d[d.index.strftime("%Y-%m-%d") == day]
        if len(hit):
            return float(hit["close"].iloc[-1])
    # 제공처가 마지막 날 일봉을 비워 주는 때가 있다. 앞서 시세 수집기가 저장한 같은 날 종가를 쓴다 (없으면 기록하지 않는다).
    for row in reversed((load_json(common.DATA / "charts" / f"{sym}.json", {}) or {}).get("daily", [])):
        if datetime.fromtimestamp(row[0], timezone.utc).date().isoformat() == day:
            return float(row[4])
    return None


def record(day: str, qqq: float, state: dict | None = None, rules: dict | None = None, spy: float | None = None) -> dict:
    state = state if state is not None else common.load_state()
    rules = rules if rules is not None else shadow.load()
    prices = state.get("last_prices") or {}
    row = {"date": day, "equity": round(common.equity(state, prices), 4), "qqq": round(float(qqq), 4),
           "rules": round(common.equity(rules, {**(rules.get("last_prices") or {}), **prices}), 4),
           "positions": len(state.get("positions") or {})}
    if spy:                       # 구 행에는 spy 가 없다 (하위호환: 지어 채우지 않는다)
        row["spy"] = round(float(spy), 4)
    kept = [r for r in rows() if r.get("date") != day]
    save_json(path(), sorted(kept + [row], key=lambda r: r["date"])[-KEEP:])
    return row


def _stats(values: list[float]) -> dict:
    if not values or values[0] <= 0:
        return {"total": None, "mdd": None, "sharpe": None}
    peak, mdd = values[0], 0.0
    for v in values:
        peak = max(peak, v)
        mdd = max(mdd, 1 - v / peak)
    daily = [b / a - 1 for a, b in zip(values, values[1:]) if a]
    sharpe = None
    if len(daily) >= 20:
        mean = sum(daily) / len(daily)
        var = sum((x - mean) ** 2 for x in daily) / (len(daily) - 1)
        sharpe = round(mean / var ** 0.5 * 252 ** 0.5, 2) if var > 0 else None
    return {"total": round(values[-1] / values[0] - 1, 6), "mdd": round(mdd, 6), "sharpe": sharpe}


def summary(data: list[dict] | None = None) -> dict:
    data = rows() if data is None else data
    n = max(len(data) - 1, 0)                     # 첫 줄은 출발점
    out = {"days": n, "from": data[0]["date"] if data else None, "to": data[-1]["date"] if data else None,
           "agents": _stats([r["equity"] for r in data]), "rules": _stats([r["rules"] for r in data]),
           "qqq": _stats([r["qqq"] for r in data])}
    if data and all(r.get("spy") for r in data):
        out["spy"] = _stats([r["spy"] for r in data])
    if n < 1:
        out["verdict"] = "기록이 아직 없습니다."
        return out
    excess = out["agents"]["total"] - out["qqq"]["total"]
    helped = out["agents"]["total"] - out["rules"]["total"]
    out["excess_vs_qqq"], out["agents_vs_rules"] = round(excess, 6), round(helped, 6)
    out["verdict"] = (f"{n}거래일: 표본이 부족해 실력과 운을 구분할 수 없습니다 (최소 {MIN_DAYS}일)." if n < MIN_DAYS else
                      f"{n}거래일: QQQ 대비 {excess:+.2%}, 규칙만 대비 {helped:+.2%}")
    return out


def line() -> str:
    """보고서에 넣는 한 줄."""
    s = summary()
    if not s["days"]:
        return "성적표: 기록을 시작했습니다."
    return (f"누적 {s['days']}일 · 에이전트 {s['agents']['total']:+.2%} / 규칙만 {s['rules']['total']:+.2%} / QQQ {s['qqq']['total']:+.2%}"
            + ("" if s["days"] >= MIN_DAYS else " (표본 부족)"))


def record_today(now: datetime | None = None, download=None) -> dict | None:
    now = now or datetime.now(NY)
    if not common.is_paper() or not trading_day(now):
        return None
    day = now.date().isoformat()
    price = qqq_close(day, download)
    try:
        spy = spy_close(day, download)
    except Exception:             # SPY 는 보조 기록: 실패해도 QQQ 성적표는 남긴다
        spy = None
    return record(day, price, spy=spy) if price else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", nargs="?", default="show", choices=["record", "show"])
    a = ap.parse_args(argv)
    common.load_env()
    if a.cmd == "record":
        r = record_today()
        print(r or "기록하지 않았습니다 (거래일이 아니거나 종가가 아직 없음)")
        return 0
    print(line())
    print(summary()["verdict"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
