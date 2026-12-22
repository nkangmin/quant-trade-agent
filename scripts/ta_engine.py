"""차트분석 엔진: 일봉(+분봉) → 추세·구조·지지저항·패턴·거래량·상대강도·진입/손절/목표 + 과거 적중률 검증.

설계 원칙
- 모든 신호는 '그 시점까지의 데이터만' 쓰는 롤링 규칙이다(미래 정보 누수 없음). 그래서 같은 규칙을 과거 전 구간에
  적용해 이 종목에서 실제로 통했는지(승률, 평균 R, 손익비)를 바로 검증할 수 있다.
- 검증 표본이 모자라면 "미검증"으로 표시한다. 이 엔진은 수익을 보장하지 않으며 '근거 있는 후보'를 걸러내는 도구다.
- 숏은 지원하지 않는다(매수/매도만). 순수 pandas/numpy 라서 맥(Intel)에서도 추가 설치 없이 동작한다.

개념 출처(코드 복사 아님): Minervini 추세 템플릿/VCP, Stockbee 모멘텀 버스트, 고전 캔들·구조(HH/HL) 분석.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

MIN_BARS = 60
COST_ROUND_TRIP = 0.002          # 왕복 비용+슬리피지 0.2% 를 검증에 반영
EDGE_MIN_N = 12
HORIZON = {"beast": 3, "scalp": 7, "long": 30}    # 일봉 기준 최대 보유 봉 수. 운영은 scalp(단일 규칙) 키만 쓰고 나머지는 backtest_rules.py 비교용
SETUP_KO = {
    "BREAKOUT": "돌파", "PULLBACK": "눌림목", "MOMENTUM_BURST": "모멘텀 버스트",
    "OVERSOLD_BOUNCE": "과매도 반등", "RANGE_REVERSION": "박스권 하단 매수",
}
# 2020-11~2026-11 일봉 검증(backtest_rules.py)에서 앞·뒤 기간 모두 손실이던 진입 방식은 뺐다:
# scalp 의 눌림목·박스권 하단 매수, long 의 과매도 반등. scalp 는 남은 방식도 평균이 마이너스라 비중을 작게 둔다.
MODE_SETUPS = {
    "beast": ["MOMENTUM_BURST", "BREAKOUT", "OVERSOLD_BOUNCE"],
    "scalp": ["OVERSOLD_BOUNCE", "BREAKOUT"],
    "long": ["PULLBACK", "BREAKOUT"],
}


# ---------------------------------------------------------------- 지표
def _rma(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up, dn = _rma(d.clip(lower=0), n), _rma((-d).clip(lower=0), n)
    rs = up / dn.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.where(dn != 0, 100.0).where(up.notna())


def true_range(df: pd.DataFrame) -> pd.Series:
    pc = df["close"].shift(1)
    return pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return _rma(true_range(df), n)


def adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    up, dn = df["high"].diff(), -df["low"].diff()
    plus = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    minus = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    tr = _rma(true_range(df), n)
    pdi, mdi = 100 * _rma(plus, n) / tr, 100 * _rma(minus, n) / tr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return _rma(dx.fillna(0), n)


def macd_hist(close: pd.Series) -> pd.Series:
    line = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    return line - line.ewm(span=9, adjust=False).mean()


def clean(df: pd.DataFrame) -> pd.DataFrame:
    """열 이름 소문자화, 결측/비정상 봉 제거, 시간 오름차순."""
    d = df.copy()
    d.columns = [str(c).lower() for c in d.columns]
    need = ["open", "high", "low", "close", "volume"]
    if any(c not in d.columns for c in need):
        raise ValueError(f"필수 열 없음: {need}")
    d = d[need].astype(float).replace([np.inf, -np.inf], np.nan).dropna()
    d = d[(d["high"] >= d["low"]) & (d["close"] > 0)]
    return d.sort_index()


@dataclass
class Features:
    df: pd.DataFrame
    f: pd.DataFrame


def features(df: pd.DataFrame) -> Features:
    c, h, l, o, v = df["close"], df["high"], df["low"], df["open"], df["volume"]
    f = pd.DataFrame(index=df.index)
    f["sma20"], f["sma50"], f["sma200"] = c.rolling(20).mean(), c.rolling(50).mean(), c.rolling(200).mean()
    f["ema20"] = c.ewm(span=20, adjust=False).mean()
    f["rsi"], f["atr"], f["adx"], f["macdh"] = rsi(c), atr(df), adx(df), macd_hist(c)
    f["atrp"] = f["atr"] / c
    f["hh20"], f["ll20"] = h.rolling(20).max().shift(1), l.rolling(20).min().shift(1)
    f["hh55"] = h.rolling(55).max().shift(1)
    f["hh10"] = h.rolling(10).max()
    f["low5"] = l.rolling(5).min()
    f["vol20"] = v.rolling(20).mean().shift(1)
    f["rvol"] = v / f["vol20"].replace(0, np.nan)
    f["ret1"] = c.pct_change()
    rng = (h - l)
    f["rng"], f["rng10"] = rng, rng.rolling(10).mean().shift(1)
    f["loc"] = (c - l) / rng.replace(0, np.nan)
    sd = c.rolling(20).std()
    f["bbw"] = (4 * sd) / f["sma20"]
    f["bbw_pct"] = f["bbw"].rolling(120, min_periods=40).rank(pct=True)
    return Features(df, f)


# ---------------------------------------------------------------- 신호(인과적 규칙) + 손절/목표
def _clamp_stop(c: pd.Series, stop: pd.Series, a: pd.Series, lo_atr=0.5, hi_atr=3.0) -> pd.Series:
    """손절을 진입가 아래 [0.5, 3.0] ATR 안으로 제한 (너무 좁으면 잡음에 털리고 너무 넓으면 손익비가 무너진다)."""
    return np.minimum(np.maximum(stop, c - hi_atr * a), c - lo_atr * a)


def signals(ft: Features, rr: float = 2.0) -> dict[str, pd.DataFrame]:
    d, f = ft.df, ft.f
    c, o, h, l, v = d["close"], d["open"], d["high"], d["low"], d["volume"]
    a = f["atr"]
    out: dict[str, pd.DataFrame] = {}

    def pack(sig: pd.Series, stop: pd.Series, target: pd.Series | None = None) -> pd.DataFrame:
        stop = _clamp_stop(c, stop, a)
        tgt = target if target is not None else c + rr * (c - stop)
        return pd.DataFrame({"sig": sig.fillna(False).astype(bool), "stop": stop, "target": tgt})

    out["BREAKOUT"] = pack((c > f["hh20"]) & (f["rvol"] >= 1.4) & (f["loc"] >= 0.6) & (c > f["sma50"]),
                           f["low5"] - 0.2 * a)
    uptrend = (f["sma50"] > f["sma200"]) & (c > f["sma200"]) & (f["sma50"] > f["sma50"].shift(10))
    pulled = (f["hh10"] - c) / f["hh10"] >= 0.03
    near = ((c - f["ema20"]).abs() <= a) | ((c - f["sma50"]).abs() <= a)
    out["PULLBACK"] = pack(uptrend & pulled & near & f["rsi"].between(35, 58) & (c > o) & (c > c.shift(1)),
                           pd.concat([l, l.shift(1), l.shift(2)], axis=1).min(axis=1) - 0.3 * a)
    out["MOMENTUM_BURST"] = pack((f["ret1"] >= 0.04) & (v > v.shift(1)) & (f["rvol"] >= 1.2) & (f["rng"] >= 1.2 * f["rng10"])
                                 & (f["loc"] >= 0.7) & (c >= 5), l)
    out["OVERSOLD_BOUNCE"] = pack((f["rsi"] < 32) & (c > o) & (c > c.shift(1)) & ((c - f["ll20"]) <= 1.2 * a),
                                  l - 0.3 * a)
    flat = (f["sma20"] / f["sma20"].shift(10) - 1).abs() < 0.015
    width = (f["hh20"] - f["ll20"]).replace(0, np.nan)
    low_zone = ((c - f["ll20"]) / width) <= 0.25
    mid = (f["hh20"] + f["ll20"]) / 2
    out["RANGE_REVERSION"] = pack((f["adx"] < 20) & flat & low_zone & (f["rsi"] < 45) & (c > o),
                                  f["ll20"] - 0.5 * a, target=mid)
    return out


def simulate(d: pd.DataFrame, sg: pd.DataFrame, horizon: int, cost: float = COST_ROUND_TRIP, last_n: int | None = None) -> dict:
    """신호 다음 봉 시가 진입 → 손절/목표/시간청산. 같은 봉에서 둘 다 닿으면 손절을 먼저로 본다(보수적)."""
    o, h, l, c = d["open"].to_numpy(), d["high"].to_numpy(), d["low"].to_numpy(), d["close"].to_numpy()
    sig = sg["sig"].to_numpy()
    stop, tgt = sg["stop"].to_numpy(), sg["target"].to_numpy()
    n = len(d)
    start = max(60, n - last_n) if last_n else 60
    rs: list[float] = []
    i = start
    while i < n - 1:
        if not sig[i] or not (stop[i] < c[i] < tgt[i]) or np.isnan(stop[i]) or np.isnan(tgt[i]):
            i += 1
            continue
        entry = o[i + 1] * 1.0005                      # 슬리피지 0.05%
        s, t = stop[i], tgt[i]
        if not (s < entry < t):
            i += 1
            continue
        risk = entry - s
        exit_px, j = None, i + 1
        end = min(n - 1, i + horizon)
        while j <= end:
            if o[j] <= s:
                exit_px = o[j]
            elif l[j] <= s:
                exit_px = s
            elif o[j] >= t:
                exit_px = o[j]
            elif h[j] >= t:
                exit_px = t
            if exit_px is not None:
                break
            j += 1
        if exit_px is None:
            if j > n - 1:                               # 아직 끝나지 않은 최근 신호는 통계에서 제외
                i += 1
                continue
            exit_px = c[end]
        r = (exit_px - entry) / risk - cost * entry / risk
        rs.append(float(r))
        i = max(i + 1, j)                                # 같은 포지션 중복 진입 방지
    return _edge_stats(rs)


def _edge_stats(rs: list[float]) -> dict:
    n = len(rs)
    if n == 0:
        return {"n": 0, "win": None, "avg_r": None, "pf": None, "verdict": "UNPROVEN"}
    arr = np.array(rs)
    wins, losses = arr[arr > 0].sum(), -arr[arr <= 0].sum()
    pf = float(wins / losses) if losses > 0 else (float("inf") if wins > 0 else 0.0)
    avg = float(arr.mean())
    if n < EDGE_MIN_N:
        verdict = "UNPROVEN"
    elif avg > 0.15 and pf > 1.2:
        verdict = "VERIFIED"
    else:
        verdict = "WEAK"
    return {"n": n, "win": round(float((arr > 0).mean()), 3), "avg_r": round(avg, 3),
            "pf": None if math.isinf(pf) else round(pf, 2), "verdict": verdict}


# ---------------------------------------------------------------- 구조 / 지지저항 / 패턴
def pivots(df: pd.DataFrame, left: int = 3, right: int = 3) -> tuple[list[int], list[int]]:
    h, l = df["high"].to_numpy(), df["low"].to_numpy()
    hi, lo = [], []
    for i in range(left, len(df) - right):
        if h[i] == h[i - left:i + right + 1].max() and h[i] > h[i - 1]:
            hi.append(i)
        if l[i] == l[i - left:i + right + 1].min() and l[i] < l[i - 1]:
            lo.append(i)
    return hi, lo


def structure(df: pd.DataFrame, hi: list[int], lo: list[int]) -> dict:
    c = float(df["close"].iloc[-1])
    hv = [float(df["high"].iloc[i]) for i in hi[-3:]]
    lv = [float(df["low"].iloc[i]) for i in lo[-3:]]
    state = "RANGE"
    if len(hv) >= 2 and len(lv) >= 2:
        if hv[-1] > hv[-2] and lv[-1] > lv[-2]:
            state = "UPTREND"
        elif hv[-1] < hv[-2] and lv[-1] < lv[-2]:
            state = "DOWNTREND"
    bos = None
    if hv and c > hv[-1]:
        bos = "BOS_UP"
    elif lv and c < lv[-1]:
        bos = "BOS_DOWN"
    return {"state": state, "bos": bos, "last_high": hv[-1] if hv else None, "last_low": lv[-1] if lv else None}


def levels(df: pd.DataFrame, hi: list[int], lo: list[int], a: float, price: float, max_each: int = 3) -> dict:
    pts = [(float(df["high"].iloc[i]), i) for i in hi[-12:]] + [(float(df["low"].iloc[i]), i) for i in lo[-12:]]
    tol = max(0.6 * a, price * 0.004)
    clusters: list[list[tuple[float, int]]] = []
    for p, i in sorted(pts):
        if clusters and abs(p - np.mean([x[0] for x in clusters[-1]])) <= tol:
            clusters[-1].append((p, i))
        else:
            clusters.append([(p, i)])
    n = len(df)
    scored = []
    for cl in clusters:
        lvl = float(np.mean([x[0] for x in cl]))
        recency = max(x[1] for x in cl) / n
        scored.append((lvl, len(cl) + recency))
    sup = sorted([s for s in scored if s[0] < price], key=lambda x: -x[0])[:max_each]
    res = sorted([s for s in scored if s[0] > price], key=lambda x: x[0])[:max_each]
    return {"support": [round(s[0], 2) for s in sup], "resistance": [round(r[0], 2) for r in res]}


def candle_patterns(df: pd.DataFrame, f: pd.DataFrame) -> list[dict]:
    o, h, l, c = (df[k].to_numpy() for k in ("open", "high", "low", "close"))
    if len(df) < 5:
        return []
    out = []
    i = len(df) - 1
    rng = max(h[i] - l[i], 1e-9)
    body = abs(c[i] - o[i])
    up_w, lo_w = h[i] - max(o[i], c[i]), min(o[i], c[i]) - l[i]
    down = f["sma20"].iloc[i] > c[i] if not np.isnan(f["sma20"].iloc[i]) else False
    up = not down
    if body <= 0.1 * rng:
        out.append({"name": "도지", "dir": 0, "strength": 1})
    if lo_w >= 2 * body and up_w <= 0.35 * max(body, 1e-9) + 0.1 * rng and down:
        out.append({"name": "망치형", "dir": 1, "strength": 2})
    if up_w >= 2 * body and lo_w <= 0.35 * max(body, 1e-9) + 0.1 * rng and up:
        out.append({"name": "유성형", "dir": -1, "strength": 2})
    pb_top, pb_bot = max(o[i - 1], c[i - 1]), min(o[i - 1], c[i - 1])
    if c[i - 1] < o[i - 1] and c[i] > o[i] and c[i] >= pb_top and o[i] <= pb_bot:
        out.append({"name": "상승 장악형", "dir": 1, "strength": 3})
    if c[i - 1] > o[i - 1] and c[i] < o[i] and o[i] >= pb_top and c[i] <= pb_bot:
        out.append({"name": "하락 장악형", "dir": -1, "strength": 3})
    if len(df) >= 3 and c[i - 2] < o[i - 2] and abs(c[i - 1] - o[i - 1]) < 0.3 * (h[i - 1] - l[i - 1] + 1e-9) \
            and c[i] > o[i] and c[i] > (o[i - 2] + c[i - 2]) / 2:
        out.append({"name": "샛별형", "dir": 1, "strength": 3})
    if len(df) >= 3 and c[i - 2] > o[i - 2] and abs(c[i - 1] - o[i - 1]) < 0.3 * (h[i - 1] - l[i - 1] + 1e-9) \
            and c[i] < o[i] and c[i] < (o[i - 2] + c[i - 2]) / 2:
        out.append({"name": "석별형", "dir": -1, "strength": 3})
    if h[i] < h[i - 1] and l[i] > l[i - 1]:
        out.append({"name": "인사이드 바", "dir": 0, "strength": 1})
    if body >= 0.8 * rng and c[i] > o[i]:
        out.append({"name": "장대양봉", "dir": 1, "strength": 2})
    if body >= 0.8 * rng and c[i] < o[i]:
        out.append({"name": "장대음봉", "dir": -1, "strength": 2})
    return out


def chart_patterns(df: pd.DataFrame, hi: list[int], lo: list[int], f: pd.DataFrame) -> list[dict]:
    out = []
    c = float(df["close"].iloc[-1])
    if len(lo) >= 2:
        i1, i2 = lo[-2], lo[-1]
        p1, p2 = float(df["low"].iloc[i1]), float(df["low"].iloc[i2])
        neck = float(df["high"].iloc[i1:i2 + 1].max())
        if i2 - i1 >= 8 and abs(p1 - p2) / p1 <= 0.02 and neck / max(p1, p2) - 1 >= 0.03 and len(df) - i2 <= 25:
            out.append({"name": "이중바닥", "dir": 1, "strength": 3 if c > neck else 2, "level": round(neck, 2)})
    if len(hi) >= 2:
        i1, i2 = hi[-2], hi[-1]
        p1, p2 = float(df["high"].iloc[i1]), float(df["high"].iloc[i2])
        neck = float(df["low"].iloc[i1:i2 + 1].min())
        if i2 - i1 >= 8 and abs(p1 - p2) / p1 <= 0.02 and 1 - neck / min(p1, p2) >= 0.03 and len(df) - i2 <= 25:
            out.append({"name": "이중천장", "dir": -1, "strength": 3 if c < neck else 2, "level": round(neck, 2)})
    # 박스권 돌파 / 이탈 (15봉 박스, 폭 7% 이하)
    if len(df) > 20:
        box = df.iloc[-16:-1]
        top, bot = float(box["high"].max()), float(box["low"].min())
        if (top - bot) / float(box["close"].mean()) <= 0.07:
            rv = f["rvol"].iloc[-1]
            if c > top:
                out.append({"name": "박스권 상향 돌파", "dir": 1, "strength": 3 if rv >= 1.3 else 2, "level": round(top, 2)})
            elif c < bot:
                out.append({"name": "박스권 하향 이탈", "dir": -1, "strength": 3, "level": round(bot, 2)})
    # VCP-lite: 되돌림 깊이가 점점 줄고 거래량이 마름
    if len(hi) >= 3 and len(lo) >= 3:
        depths = []
        for hh in hi[-3:]:
            nxt = [x for x in lo if x > hh]
            if nxt:
                top = float(df["high"].iloc[hh])
                depths.append((top - float(df["low"].iloc[nxt[0]])) / top)
        v5, v50 = df["volume"].iloc[-5:].mean(), df["volume"].iloc[-50:].mean()
        if len(depths) >= 3 and depths[0] > depths[1] > depths[2] and v5 < v50 * 0.85 \
                and f["sma50"].iloc[-1] > f["sma200"].iloc[-1]:
            out.append({"name": "변동성 수축(VCP)", "dir": 1, "strength": 3})
    return out


# ---------------------------------------------------------------- 분봉 편향
def intraday_bias(di: pd.DataFrame | None) -> dict | None:
    if di is None or len(di) < 60:
        return None
    d = clean(di)
    c = d["close"]
    e20, e50 = c.ewm(span=20, adjust=False).mean(), c.ewm(span=50, adjust=False).mean()
    last_day = d.index[-1].date() if hasattr(d.index[-1], "date") else None
    day = d[[x.date() == last_day for x in d.index]] if last_day else d
    vwap = float((day["close"] * day["volume"]).sum() / max(day["volume"].sum(), 1.0))
    r = float(rsi(c).iloc[-1])
    score = (1 if e20.iloc[-1] > e50.iloc[-1] else -1) + (1 if c.iloc[-1] > vwap else -1) + (1 if r > 50 else -1)
    return {"bias": "UP" if score >= 2 else "DOWN" if score <= -2 else "FLAT", "vwap": round(vwap, 2), "rsi": round(r, 1)}


# ---------------------------------------------------------------- 종합
def _num(x, nd=2):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), nd)


def analyze(df_daily: pd.DataFrame, df_intraday: pd.DataFrame | None = None, bench: pd.DataFrame | None = None,
            mode: str = "scalp", symbol: str = "", with_edge: bool = True) -> dict:
    try:
        d = clean(df_daily)
    except ValueError as e:
        return {"symbol": symbol, "error": str(e)}
    if len(d) < MIN_BARS:
        return {"symbol": symbol, "error": f"일봉 {len(d)}개 (최소 {MIN_BARS}개 필요)"}
    ft = features(d)
    f = ft.f
    last = f.iloc[-1]
    price = float(d["close"].iloc[-1])
    a = float(last["atr"])
    hi, lo = pivots(d)
    st = structure(d, hi, lo)
    lv = levels(d, hi, lo, a, price)
    pats = candle_patterns(d, f) + chart_patterns(d, hi, lo, f)

    sma50, sma200 = last["sma50"], last["sma200"]
    slope200 = (f["sma200"].iloc[-1] / f["sma200"].iloc[-21] - 1) if len(d) > 221 and not np.isnan(f["sma200"].iloc[-21]) else None
    if not np.isnan(sma200) and price > sma50 > sma200 and (slope200 or 0) > 0:
        stage = "STAGE2_UP"
    elif not np.isnan(sma200) and price < sma50 < sma200:
        stage = "STAGE4_DOWN"
    elif not np.isnan(sma50) and price > sma50:
        stage = "ABOVE_50"
    else:
        stage = "BELOW_50"
    trend = {"stage": stage, "adx": _num(last["adx"], 1), "above_sma20": bool(price > last["sma20"]),
             "sma50": _num(sma50), "sma200": _num(sma200)}

    rv = _num(last["rvol"], 2)
    up_vol = d["volume"][d["close"].diff() > 0].iloc[-20:].sum()
    dn_vol = d["volume"][d["close"].diff() < 0].iloc[-20:].sum()
    volume = {"rvol": rv, "up_down_ratio": _num(up_vol / dn_vol, 2) if dn_vol else None}
    mom = {"rsi": _num(last["rsi"], 1), "macd_hist": _num(last["macdh"], 3), "roc20": _num(d["close"].pct_change(20).iloc[-1] * 100, 1)}
    vola = {"atr": _num(a), "atr_pct": _num(last["atrp"] * 100, 2), "squeeze": bool(last["bbw_pct"] <= 0.15) if not np.isnan(last["bbw_pct"]) else False}

    rs = None
    if bench is not None:
        try:
            b = clean(bench)["close"].reindex(d.index).ffill()
            rs = {"vs20": _num((d["close"].pct_change(20).iloc[-1] - b.pct_change(20).iloc[-1]) * 100, 1),
                  "vs60": _num((d["close"].pct_change(60).iloc[-1] - b.pct_change(60).iloc[-1]) * 100, 1)}
        except Exception:
            rs = None
    intr = intraday_bias(df_intraday)

    # 점수 (-100..100)
    sc = {"STAGE2_UP": 25, "ABOVE_50": 8, "BELOW_50": -10, "STAGE4_DOWN": -25}[stage]
    sc += {"UPTREND": 15, "DOWNTREND": -15, "RANGE": 0}[st["state"]]
    sc += {"BOS_UP": 5, "BOS_DOWN": -5, None: 0}[st["bos"]]
    r = float(last["rsi"]) if not np.isnan(last["rsi"]) else 50
    sc += 8 if 50 <= r <= 70 else -4 if r > 78 else 4 if r < 30 else -6 if r < 45 else 0
    sc += 7 if (last["macdh"] or 0) > 0 else -7
    sc += 6 if (volume["up_down_ratio"] or 1) > 1.2 else -6 if (volume["up_down_ratio"] or 1) < 0.8 else 0
    if rs and rs["vs20"] is not None:
        sc += 8 if rs["vs20"] > 2 else -8 if rs["vs20"] < -2 else 0
    sc += sum(p["dir"] * p["strength"] for p in pats) * 2
    if intr:
        sc += {"UP": 8, "DOWN": -8, "FLAT": 0}[intr["bias"]]
    score = int(max(-100, min(100, sc)))

    # 셋업 + 검증
    names = MODE_SETUPS.get(mode, MODE_SETUPS["long"])
    sg = signals(ft, rr=2.5 if mode == "long" else 2.0)
    setups = []
    for nme in names:
        row = sg[nme].iloc[-1]
        if not bool(row["sig"]) or not (row["stop"] < price < row["target"]):
            continue
        entry, stop, target = price, float(row["stop"]), float(row["target"])
        rr_ = (target - entry) / (entry - stop)
        edge = simulate(d, sg[nme], HORIZON.get(mode, 30)) if with_edge else {"n": 0, "verdict": "UNPROVEN"}
        conf = 40 + (10 if stage in ("STAGE2_UP", "ABOVE_50") else -10) + (10 if (rv or 0) >= 1.5 else 0) \
            + (10 if intr and intr["bias"] == "UP" else -10 if intr and intr["bias"] == "DOWN" else 0) \
            + {"VERIFIED": 20, "WEAK": -15, "UNPROVEN": 0}[edge["verdict"]]
        # 가까운 저항이 1R 안에 있으면 목표 도달이 어렵다
        nr = lv["resistance"][0] if lv["resistance"] else None
        note = f"저항 {nr}이 1R 안" if nr and nr < entry + (entry - stop) else ""
        setups.append({"type": nme, "ko": SETUP_KO[nme], "entry": _num(entry), "stop": _num(stop), "target": _num(target),
                       "rr": _num(rr_, 2), "stop_pct": _num((entry - stop) / entry * 100, 2), "confidence": int(max(0, min(100, conf))),
                       "edge": edge, "note": note})
    setups.sort(key=lambda s: -s["confidence"])

    edges = {nme: simulate(d, sg[nme], HORIZON.get(mode, 30)) for nme in names} if with_edge else {}
    return {"symbol": symbol, "asof": str(d.index[-1])[:10], "price": _num(price), "mode": mode, "score": score,
            "trend": trend, "structure": st, "levels": lv, "momentum": mom, "volatility": vola, "volume": volume,
            "rs": rs, "intraday": intr, "patterns": pats, "setups": setups, "edge_by_setup": edges}


# ---------------------------------------------------------------- 에이전트용 보고서
STAGE_KO = {"STAGE2_UP": "상승추세(2단계)", "ABOVE_50": "50일선 위", "BELOW_50": "50일선 아래", "STAGE4_DOWN": "하락추세(4단계)"}
EDGE_MARK = {"VERIFIED": "검증✓", "WEAK": "검증약함", "UNPROVEN": "미검증"}


def one_line(a: dict) -> str:
    if a.get("error"):
        return f"{a.get('symbol')}: 분석 불가({a['error']})"
    s = a["setups"][0] if a["setups"] else None
    head = f"{a['symbol']} {a['price']} 점수{a['score']:+d} {STAGE_KO[a['trend']['stage']]}"
    if a["patterns"]:
        head += " " + "/".join(p["name"] for p in a["patterns"][:2])
    if s:
        e = s["edge"]
        ev = EDGE_MARK[e["verdict"]] + (f"(n{e['n']},승률{e['win'] * 100:.0f}%,R{e['avg_r']:+.2f})" if e["n"] else "")
        head += f" | {s['ko']} 진입{s['entry']} 손절{s['stop']} 목표{s['target']} RR{s['rr']} {ev}"
    lv = a["levels"]
    if lv["support"] or lv["resistance"]:
        head += f" | 지지{lv['support'][:1]} 저항{lv['resistance'][:1]}"
    return head


def render_report(analyses: list[dict], mode: str, regime: str | None = None, max_chars: int = 2500) -> str:
    ok = [a for a in analyses if not a.get("error")]
    def rank(a):
        s = a["setups"][0] if a["setups"] else None
        bonus = {"VERIFIED": 30, "WEAK": -20, "UNPROVEN": 0}[s["edge"]["verdict"]] + s["confidence"] if s else -50
        return bonus + a["score"] / 2
    ok.sort(key=rank, reverse=True)
    head = f"[차트분석 {mode}{' '+regime if regime else ''}] 일봉 기준. 검증✓=과거 n≥{EDGE_MIN_N}, 평균R>0.15, PF>1.2. 미검증/약함은 비중 축소.\n"
    lines = [head]
    for a in ok:
        ln = one_line(a)
        if sum(len(x) + 1 for x in lines) + len(ln) + 1 > max_chars:
            break
        lines.append(ln)
    bad = [a for a in analyses if a.get("error")]
    if bad and sum(len(x) + 1 for x in lines) + 40 < max_chars:
        lines.append("분석 불가: " + ", ".join(str(a.get("symbol")) for a in bad[:8]))
    return "\n".join(lines)[:max_chars]
