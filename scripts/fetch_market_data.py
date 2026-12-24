"""시세/지표/뉴스/시장 국면/실적일 수집 → data/today_market.md (3,000자 이내) + data/market_meta.json.

데이터 소스: yfinance. 네트워크 불가 시 --offline(또는 자동 폴백)으로 합성 데이터를 쓰며,
이 경우 파일 상단에 DATA_SOURCE: SYNTHETIC 이 표기되므로 실주문 근거로 쓰면 안 된다.
"""
from __future__ import annotations

import argparse
import gzip
import ssl
import sys
from datetime import date, datetime
from pathlib import Path
from urllib.request import urlopen

import certifi
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import modes  # noqa: E402
from common import ATTACK, DATA, NAMES, REGIME_CAPS, UNIVERSE, save_json  # noqa: E402
from risk_calculator import business_days_until, is_earnings_blackout  # noqa: E402

MAX_CHARS = 3000


def rsi(close: pd.Series, n: int = 14) -> float:
    try:
        from ta.momentum import RSIIndicator
        return float(RSIIndicator(close, window=n).rsi().iloc[-1])
    except Exception:
        d = close.diff()
        up = d.clip(lower=0).rolling(n).mean()
        dn = (-d.clip(upper=0)).rolling(n).mean()
        rs = up / dn.replace(0, np.nan)
        return float((100 - 100 / (1 + rs)).iloc[-1])


def classify_regime(qqq_close: float, sma20: float, sma200: float, qqq_rsi: float,
                    vix: float, vix_chg_1d: float = 0.0) -> str:
    """우선순위: BEAR_CRASH > OVERHEATED > BULL_TREND > SIDEWAYS"""
    if qqq_close < sma200 or vix >= 28:
        return "BEAR_CRASH"
    if qqq_rsi > 72 or vix_chg_1d >= 0.20 or vix >= 25:
        return "OVERHEATED"
    if qqq_close > sma200 and vix < 20:
        return "BULL_TREND"
    return "SIDEWAYS"


# ---------- 데이터 소스 ----------
def _synthetic(seed: int = 7) -> dict:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=260)
    hist = {}
    for i, t in enumerate(UNIVERSE + ["^VIX"]):
        if t == "^VIX":
            c = 16 + np.cumsum(rng.normal(0, 0.4, len(idx)))
            c = np.clip(c, 11, 40)
        else:
            drift = 0.0006 if t not in ("SGOV",) else 0.00001
            vol = {"SGOV": 0.0001, "TLT": 0.008, "GLD": 0.009}.get(t, 0.018)
            c = (50 + 20 * i) * np.exp(np.cumsum(rng.normal(drift, vol, len(idx))))
        hist[t] = pd.DataFrame({"Close": c}, index=idx)
    earnings = {t: (date.today() + pd.Timedelta(days=int(rng.integers(5, 60)))).isoformat() for t in ATTACK}
    earnings["NVDA"] = (date.today() + pd.Timedelta(days=2)).isoformat()  # 블랙아웃 시연용
    news = {t: ["(synthetic) no real news"] for t in ATTACK}
    return {"hist": hist, "earnings": earnings, "news": news, "source": "SYNTHETIC"}


def _live() -> dict:
    import yfinance as yf
    extra = [t for t in modes.STATARB_SYMBOLS if t not in UNIVERSE] if modes.get_pod() == "statarb" else []
    tickers = UNIVERSE + extra + ["^VIX"]
    df = yf.download(tickers, period="1y", interval="1d", auto_adjust=True, progress=False, group_by="ticker", threads=True)
    hist = {}
    for t in tickers:
        try:
            s = df[t]["Close"].dropna()
        except Exception:
            continue
        if len(s) > 30:
            hist[t] = pd.DataFrame({"Close": s})
    if "QQQ" not in hist or "^VIX" not in hist or len(hist["QQQ"]) < 200:
        raise RuntimeError("QQQ/VIX 데이터 부족 (네트워크 또는 야후 응답 문제)")
    earnings, news = {}, {}
    for t in ATTACK + extra:
        tk = yf.Ticker(t)
        try:
            ed = tk.get_earnings_dates(limit=8)
            fut = [d.date() for d in ed.index if d.date() >= date.today()]
            earnings[t] = min(fut).isoformat() if fut else None
        except Exception:
            earnings[t] = None
        if t in extra:                      # 페어 종목은 실적일만 필요하다
            continue
        try:
            items = tk.news or []
            titles = []
            for it in items[:2]:
                title = it.get("title") or (it.get("content") or {}).get("title")
                if title:
                    titles.append(title[:70])
            news[t] = titles
        except Exception:
            news[t] = []
    return {"hist": hist, "earnings": earnings, "news": news, "source": "YFINANCE"}


# ---------- 렌더링 ----------
def build(data: dict, today: date | None = None) -> tuple[str, dict]:
    today = today or date.today()
    h = data["hist"]
    q = h["QQQ"]["Close"]
    vix_s = h["^VIX"]["Close"]
    qc, s20, s200 = float(q.iloc[-1]), float(q.rolling(20).mean().iloc[-1]), float(q.rolling(200).mean().iloc[-1])
    qr = rsi(q)
    vix = float(vix_s.iloc[-1])
    vchg = float(vix_s.iloc[-1] / vix_s.iloc[-2] - 1) if len(vix_s) > 1 else 0.0
    regime = classify_regime(qc, s20, s200, qr, vix, vchg)
    cap = REGIME_CAPS[regime]

    prices, rows = {}, []
    for t in UNIVERSE:
        if t not in h:
            continue
        c = h[t]["Close"]
        px = float(c.iloc[-1])
        prices[t] = round(px, 2)
        d1 = px / float(c.iloc[-2]) - 1 if len(c) > 1 else 0
        d5 = px / float(c.iloc[-6]) - 1 if len(c) > 5 else 0
        r = rsi(c) if len(c) > 20 else float("nan")
        trend = "↑" if px > float(c.rolling(20).mean().iloc[-1]) else "↓"
        rows.append(f"{t} {px:.2f} {d1:+.1%} 5d{d5:+.1%} RSI{r:.0f}{trend}")

    earn_lines, blackout = [], []
    for t in ATTACK:
        ed = data["earnings"].get(t)
        if not ed:
            continue
        day = datetime.strptime(ed[:10], "%Y-%m-%d").date()
        if day < today:                      # 지난 발표일은 표시하지 않는다
            continue
        n = business_days_until(day, today)
        flag = ""
        if is_earnings_blackout(ed, today):
            flag = " ⛔BLOCK"
            blackout.append(t)
        earn_lines.append(f"{t} {ed[5:]}(D-{n}){flag}")

    news_lines = [f"{t}: " + " | ".join(v[:2]) for t, v in data["news"].items() if v]

    head = [
        f"REGIME: {regime} (주식상한 {cap:.0%})",
        f"DATE: {today} | DATA_SOURCE: {data['source']} | VIX {vix:.1f} ({vchg:+.1%}) | "
        f"QQQ {qc:.2f} SMA20 {s20:.2f} SMA200 {s200:.2f} RSI {qr:.0f}",
        f"BLACKOUT(신규매수차단): {', '.join(blackout) if blackout else '없음'}",
        "",
        "## 시세/지표 (종가 1d 5d RSI 20일선대비)",
        *rows,
        "",
        "## 실적발표일",
        " ; ".join(earn_lines) if earn_lines else "정보없음",
        "",
        "## 뉴스",
        *news_lines,
    ]
    md = "\n".join(head)
    if len(md) > MAX_CHARS:  # 뉴스부터 줄이고, 그래도 넘으면 하드컷
        head = head[:-len(news_lines)] if news_lines else head
        md = "\n".join(head)
    md = md[:MAX_CHARS]

    for t in modes.STATARB_SYMBOLS:          # 받아 온 경우(statarb pod)만 가격을 넘긴다
        if t in h and t not in prices:
            prices[t] = round(float(h[t]["Close"].iloc[-1]), 2)

    try:                                     # 가격을 낸 종목 중 가장 오래된 마지막 봉(보수적). 알 수 없으면 None
        price_asof = min(h[t].index[-1].date() for t in prices).isoformat()
    except (AttributeError, ValueError):
        price_asof = None

    meta = {"date": today.isoformat(), "price_asof": price_asof, "regime": regime, "regime_cap": cap, "vix": round(vix, 2),
            "qqq": {"close": round(qc, 2), "sma20": round(s20, 2), "sma200": round(s200, 2), "rsi": round(qr, 1)},
            "prices": prices, "earnings": {k: v for k, v in data["earnings"].items() if v},
            "blackout": blackout, "data_source": data["source"]}
    return md, meta


def fetch_lob_sample(day: str, symbol: str = "BTCUSDT", hours: float = 6.0) -> Path:
    """Tardis 공개 표본(매월 1일, 키 불필요)의 5단계 호가를 앞 hours 시간만 받는다. 연구용, 주문 없음."""
    d = date.fromisoformat(day)
    if d.day != 1 or not symbol.isalnum():
        raise ValueError("표본은 매월 1일만 공개, 종목은 영문·숫자만")
    url = f"https://datasets.tardis.dev/v1/binance-futures/book_snapshot_5/{d:%Y/%m/%d}/{symbol}.csv.gz"
    out = DATA / "lake" / "tardis" / f"{symbol}_{d}.csv.gz"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part")
    ctx = ssl.create_default_context(cafile=certifi.where())
    with urlopen(url, timeout=60, context=ctx) as r, gzip.open(r, "rt") as src, gzip.open(tmp, "wt") as dst:
        dst.write(src.readline())
        end = None
        for line in src:
            us = int(line.split(",", 3)[2])
            end = end or us + int(hours * 3600e6)
            if us >= end:
                break
            dst.write(line)
    tmp.replace(out)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="합성 데이터 사용(테스트용)")
    ap.add_argument("--lob-sample", nargs="+", metavar="YYYY-MM-01", help="공개 호가 표본만 받기(연구용)")
    a = ap.parse_args(argv)
    if a.lob_sample:
        for day in a.lob_sample:
            print(fetch_lob_sample(day))
        return 0
    if a.offline:
        data = _synthetic()
    else:
        try:
            data = _live()
        except Exception as e:
            print(f"[경고] 실데이터 수집 실패 → 합성 데이터로 대체: {e}", file=sys.stderr)
            data = _synthetic()
    md, meta = build(data)
    DATA.mkdir(exist_ok=True)
    (DATA / "today_market.md").write_text(md, encoding="utf-8")
    save_json(DATA / "market_meta.json", meta)
    print(md)
    print(f"\n[{len(md)}자 저장: data/today_market.md, data/market_meta.json]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
