"""호가·최근 체결에서 미시구조 지표를 결정론으로 계산한다(주문·네트워크 없음).

입력: data/orderbook/<SYM>.json (10단계 호가), data/toss/<SYM>.quote.json (최근 체결)
산출: data/microstructure/<SYM>.json. 알 수 없는 값은 None 이며 지어내지 않는다.

- obi_lN = (매수잔량 - 매도잔량) / (합), 상위 N 단계
- microprice = (최우선매도가*매수잔량 + 최우선매수가*매도잔량) / (두 잔량 합)
- 체결 방향은 틱 규칙(직전가보다 높으면 매수, 낮으면 매도, 같으면 직전 방향)으로 추정한다.
- vpin 은 근사치: 분류된 체결량을 같은 크기 버킷으로 나눠 |매수-매도| / 버킷량의 평균.
- liquidity_cliff: 상위 5단계 금액 깊이가 한쪽의 25% 미만이거나 스프레드가 50bp 이상.
"""
from __future__ import annotations

import math
import re
from datetime import datetime
from pathlib import Path

import safety
from common import DATA, load_json, save_json

SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
VPIN_BUCKETS = 5
MIN_TRADES = 5            # 방향이 분류된 체결이 이보다 적으면 vpin 은 None
CLIFF_RESILIENCE = 0.25
CLIFF_SPREAD_BPS = 50.0
BOOK_MAX_AGE_S = 900      # 이보다 오래된 호가는 '지난 값'
STATUS_NOTE = {"ok": "", "market_closed": "장 마감(호가 대기)", "stale": "지난 호가(갱신 지연)",
               "no_data": "자료 없음(호가 수집 실패 또는 미수집)", "partial": "호가 없음(체결만)"}


def _num(x) -> float | None:
    """양수이고 정상 범위인 숫자만. 그 밖은 None."""
    if isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) and 0 < v < 1e15 else None


def _rows(items) -> list[tuple[float, float, dict]]:
    out = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        p, v = _num(it.get("price")), _num(it.get("volume"))
        if p is not None and v is not None:
            out.append((p, v, it))
    return out


def _book_metrics(book) -> dict:
    book = book if isinstance(book, dict) else {}
    bids = sorted(((p, v) for p, v, _ in _rows(book.get("bids"))), key=lambda x: -x[0])[:10]
    asks = sorted((p, v) for p, v, _ in _rows(book.get("asks")))[:10]
    if not bids or not asks or asks[0][0] < bids[0][0]:      # 한쪽이 비었거나 교차 호가는 신뢰하지 않는다
        return {}
    (bp, bv), (ap, av) = bids[0], asks[0]
    mid = (bp + ap) / 2
    micro = (ap * bv + bp * av) / (bv + av)
    out = {"mid": mid, "microprice": micro, "microprice_edge_bps": (micro - mid) / mid * 1e4,
           "spread_bps": (ap - bp) / mid * 1e4}
    for n in (1, 5, 10):
        b, a = sum(v for _, v in bids[:n]), sum(v for _, v in asks[:n])
        out[f"obi_l{n}"] = (b - a) / (b + a)
    bd, ad = sum(p * v for p, v in bids[:5]), sum(p * v for p, v in asks[:5])
    res = min(bd, ad) / max(bd, ad)
    out.update(bid_depth_usd=bd, ask_depth_usd=ad, depth_resilience=res,
               liquidity_cliff=res < CLIFF_RESILIENCE or out["spread_bps"] >= CLIFF_SPREAD_BPS)
    return out


def _chronological(rows: list) -> list:
    """오래된 순. 시각을 못 읽으면 토스 응답 순서(최신 먼저)를 뒤집는다."""
    newest_first = rows[::-1]
    try:
        return sorted(newest_first, key=lambda r: datetime.fromisoformat(str(r[2].get("ts"))))
    except (TypeError, ValueError):
        return newest_first


def _vpin(signed: list[tuple[int, float]], buckets: int = VPIN_BUCKETS) -> float | None:
    if len(signed) < MIN_TRADES:
        return None
    total = sum(v for _, v in signed)
    size = total / buckets
    eps = size * 1e-9
    filled = net = acc = 0.0
    for sign, vol in signed:
        while vol > eps:
            take = min(vol, size - filled)
            filled, net, vol = filled + take, net + sign * take, vol - take
            if filled >= size - eps:
                acc, filled, net = acc + abs(net), 0.0, 0.0
    return min(1.0, (acc + abs(net)) / total)


def bvc_vpin(bars, window: int = 390, buckets: int = 50) -> float | None:
    """분봉 [t,o,h,l,c,v] 의 BVC 근사 VPIN: 매수 비율 = Φ(Δ종가/σ). 체결 자료가 아닌 추정치다."""
    rows = []
    for b in bars[-(window + 1):] if isinstance(bars, list) else []:
        try:
            c, v = _num(b[4]), _num(b[5])
        except (TypeError, IndexError, KeyError):
            continue
        if c is not None and v is not None:
            rows.append((c, v))
    if len(rows) <= buckets:
        return None
    diffs = [b[0] - a[0] for a, b in zip(rows, rows[1:])]
    sd = math.sqrt(sum(d * d for d in diffs) / len(diffs))
    if sd <= 0:
        return None
    signed = []
    for d, (_, v) in zip(diffs, rows[1:]):
        buy = v * 0.5 * (1 + math.erf(d / sd / math.sqrt(2)))
        signed += [(1, buy), (-1, v - buy)]
    return _vpin(signed, buckets)


def _trade_metrics(quote) -> dict:
    quote = quote if isinstance(quote, dict) else {}
    rows = _chronological(_rows(quote.get("trades")))
    signed, last, sign = [], None, 0
    for price, vol, _ in rows:
        if last is not None and price != last:
            sign = 1 if price > last else -1
        last = price
        if sign:
            signed.append((sign, vol))
    out = {"n_trades": len(rows)}
    if rows:
        out["trade_ts"] = rows[-1][2].get("ts")
    if signed:
        out["trade_flow_imbalance"] = sum(s * v for s, v in signed) / sum(v for _, v in signed)
        out["vpin"] = _vpin(signed)
    return out


KEYS = ("obi_l1", "obi_l5", "obi_l10", "mid", "microprice", "microprice_edge_bps", "spread_bps", "bid_depth_usd",
        "ask_depth_usd", "depth_resilience", "liquidity_cliff", "trade_flow_imbalance", "vpin", "trade_ts")


def _status(out: dict, now: datetime) -> str:
    """지표가 왜 비었거나 낡았는지. 장 시간은 safety 의 정규장 판정(휴장일 미반영)을 쓴다."""
    try:
        ts = datetime.fromisoformat(str(out.get("book_ts")))
        age = now.astimezone().timestamp() - ts.astimezone().timestamp()
    except (TypeError, ValueError):
        age = None
    if out.get("mid") is not None and age is not None and age <= BOOK_MAX_AGE_S:
        return "ok"
    if not safety.market_open_local(now.astimezone())[0]:
        return "market_closed"
    if out.get("mid") is not None:
        return "stale"
    return "partial" if out.get("n_trades") else "no_data"


def compute(symbol: str, book=None, quote=None, now: datetime | None = None) -> dict:
    """호가·체결 dict → 지표 dict. 자료가 없거나 잘못된 항목은 None."""
    out = {"symbol": symbol, "asof": datetime.now().isoformat(timespec="seconds"),
           "book_ts": book.get("ts") if isinstance(book, dict) else None, "n_trades": 0, **dict.fromkeys(KEYS)}
    out.update(_book_metrics(book))
    out.update(_trade_metrics(quote))
    out["status"] = _status(out, now or datetime.now())
    out["status_note"] = STATUS_NOTE[out["status"]]
    return out


def feats(metrics: dict | None) -> dict:
    """belief_fusion.deterministic_stress 의 feats 인자. 모르는 값은 키를 뺀다(float(None) 방지)."""
    m = metrics if isinstance(metrics, dict) else {}
    return {k: float(m[k]) for k in ("spread_bps", "liquidity_cliff", "vpin") if m.get(k) is not None}


def _read(path: Path):
    try:
        return load_json(path, None)
    except (OSError, ValueError, RecursionError):
        return None


def update(sym: str, data_dir: Path | None = None) -> dict | None:
    """파일에서 계산해 data/microstructure/<SYM>.json 에 저장. 예외를 올리지 않는다."""
    if not isinstance(sym, str) or not SYMBOL_RE.match(sym):
        return None
    d = Path(data_dir) if data_dir is not None else DATA
    try:
        out = compute(sym, _read(d / "orderbook" / f"{sym}.json"), _read(d / "toss" / f"{sym}.quote.json"))
        save_json(d / "microstructure" / f"{sym}.json", out)
    except Exception as e:  # noqa: BLE001  수집 반복을 지표 계산 때문에 멈추지 않는다
        print(f"{sym} 미시구조 계산 오류: {str(e)[:120]}", flush=True)
        return None
    return out


def load(sym: str, data_dir: Path | None = None) -> dict | None:
    """저장된 지표. 없거나 깨졌으면 None. 신선도는 호출자가 asof/book_ts 로 판단한다."""
    if not isinstance(sym, str) or not SYMBOL_RE.match(sym):
        return None
    d = Path(data_dir) if data_dir is not None else DATA
    j = _read(d / "microstructure" / f"{sym}.json")
    return j if isinstance(j, dict) else None
