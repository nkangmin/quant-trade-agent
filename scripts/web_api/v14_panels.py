"""V14 읽기 전용 패널: Tier A 탐색 결과(V14-63)와 행동·위상 지표(V14-21). 주문·한도·판정에 연결하지 않는다.

통계는 docs/quant_research/ 저장 결과에서 읽고, 지표는 scripts/quant_core/ 함수로 계산한다. 없으면 None(자료 없음).
"""
from __future__ import annotations

import json
import math
import re
import threading
from datetime import date
from pathlib import Path

MAX_SYMBOLS = 6
BASE_SYMBOLS = ("SPY", "QQQ")
COT_MARKETS = ("ES", "NQ", "GC", "CL", "ZN")
TDA_WINDOW, TDA_BASELINE = 50, 120  # 250 이면 첫 계산이 약 50초
FR_RECENT, FR_PAST = 63, 252

_lock = threading.Lock()
_cache: dict = {}
_worker: threading.Thread | None = None


def _json(path: Path):
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _finite(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


# ---------- V14-63: Tier A 저장 결과 ----------
def _h0039(d):
    stats = [f"{k} IC {s['ic']:+.4f} (t {s['t']:+.2f}, p {s['p']:.4f}, {s['months']}개월"
             + (f", e {s['e_last']:.3f}·최대 {s['e_max']:.3f}" if _finite(s.get("e_last")) is not None
                and _finite(s.get("e_max")) is not None else "") + ")" for k, s in d["signals"].items()]
    passed = any(s["pass"] for s in d["signals"].values())
    notes = [f"{d['names']}종목"] + (["생존 편향"] if d.get("survivorship_biased") else []) + (["회전율 대용치"] if d.get("turnover_proxy") else [])
    return stats, passed, notes


def _h0040(d):
    f, p = d["credit_to_spy"], d["placebo_spy_to_credit"]
    return ([f"신용→SPY θ {f['theta']:+.4f} (SE {f['se']:.4f}, p {f['p_two_sided']:.4f}, n {f['n']})",
             f"위약 SPY→신용 θ {p['theta']:+.4f} (p {p['p_two_sided']:.4f})"], d["pass"], [f"{d['horizon_days']}일 선행"])


def _h0041(d):
    e, m, c = d["month_end"], d["placebo_mid_month"], d["net_of_cost"]
    return ([f"월말 기울기 {e['slope']:+.4f} (SE {e['se']:.4f}, p {e['p_one_sided']:.4f}, n {e['n']})",
             f"위약(월중) 기울기 {m['slope']:+.4f} (p {m['p_one_sided']:.4f})",
             f"비용 차감 {c['net_bps']:+.2f}bps (t {c['net_t']:+.2f})"], d["pass"], [d["note"]] if d.get("note") else [])


TIER_A = (("H0039", "CGO·52주 고가·MAX 횡단면 IC", "behavioral_tier_a.json", _h0039),
          ("H0040", "신용(HYG-IEF)의 SPY 선행", "credit_lead_tier_a.json", _h0040),
          ("H0041", "월말 60/40 리밸런싱 흐름", "rebalance_flow_tier_a.json", _h0041))


def tier_a(folder: Path) -> list[dict]:
    """판정은 '기각'(기준 미달) 또는 '미채택'(기준을 넘었어도 탐색 결과)뿐이다. 채택은 없다."""
    rows = []
    for hid, name, filename, parse in TIER_A:
        row = {"id": hid, "name": name, "stats": [], "verdict": None, "notes": []}
        d = _json(folder / filename)
        try:
            if d and d.get("hypothesis") == hid:
                stats, passed, notes = parse(d)
                row.update(stats=stats, verdict="not_adopted" if passed else "rejected", notes=notes)
        except (KeyError, TypeError, ValueError, AttributeError):
            pass  # 형식이 다른 파일은 자료 없음
        rows.append(row)
    return rows


# ---------- V14-21: 행동·위상 지표 ----------
def _symbols(data: Path) -> list[str]:
    held = (_json(data / "portfolio_state.json") or {}).get("positions")
    names = [s for s in held if re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", s)] if isinstance(held, dict) else []
    return list(dict.fromkeys([*BASE_SYMBOLS, *sorted(names)]))[:MAX_SYMBOLS]


def _price_file(market: Path, symbol: str) -> Path | None:
    names = dict.fromkeys((symbol, symbol.replace(".", "-")))
    return next((p for d in ("cross_asset", "daily") for s in names if (p := market / d / f"{s}_.csv.gz").exists()), None)


def _try(fn):
    """지표 하나가 계산되지 않아도 나머지는 보인다. 값을 지어내지 않고 None."""
    try:
        return fn()
    except Exception:  # noqa: BLE001
        return None


def _symbol_row(symbol: str, path: Path | None) -> dict:
    row = {"symbol": symbol, "date": None, "cgo": None, "max5": None, "max_pct": None,
           "lppls": None, "tda": None, "fisher_rao": None}
    if path is None:
        return row
    try:
        import pandas as pd
        df = pd.read_csv(path, parse_dates=["time"], index_col="time").tail(800)
        close = df["close"].astype(float)
        ret = close.pct_change().to_numpy()[1:]
        row["date"] = close.index[-1].date().isoformat()
    except Exception:  # noqa: BLE001
        return row

    def cgo():
        from behavioral_ic_report import features  # 회전율 대용치 정의를 H0039 와 같게 쓴다
        return _finite(features(df)["cgo"].iloc[-1])

    def max_effect():
        from quant_core.behavioral_psych import max_effect as mx
        v = mx(ret)
        past = v[-252:]
        past = past[past == past]
        last = _finite(v[-1])
        row["max_pct"] = float((past <= last).mean()) if last is not None and past.size >= 60 else None
        return last

    def lppls():
        from quant_core.lppls import ds_lppls_confidence
        if len(close) < 252:
            return None
        return _finite(ds_lppls_confidence(close.to_numpy()[-252:])[-1])

    def tda():
        from quant_core.tda_topology import rolling_early_warning
        r = ret[-(TDA_WINDOW + TDA_BASELINE):]
        return _finite(rolling_early_warning(r, window=TDA_WINDOW, baseline=TDA_BASELINE)["index"][-1])

    def fisher():
        from quant_core.info_geometry import fisher_rao_1d
        if ret.size < FR_RECENT + FR_PAST:
            return None
        a, b = ret[-FR_RECENT:], ret[-(FR_RECENT + FR_PAST):-FR_RECENT]
        return _finite(fisher_rao_1d(a.mean(), a.std(ddof=1), b.mean(), b.std(ddof=1)))

    for key, fn in (("cgo", cgo), ("max5", max_effect), ("lppls", lppls), ("tda", tda), ("fisher_rao", fisher)):
        row[key] = _try(fn)
    return row


def _cot_row(market: str, lake: Path, today: date) -> dict:
    def latest():
        from cot_crowding_report import positioning_z
        z = positioning_z(market, today, lake)["z"].dropna()
        return {"market": market, "date": z.index[-1].date().isoformat(), "z": _finite(z.iloc[-1])}
    return _try(latest) or {"market": market, "date": None, "z": None}


def _stamp(path: Path | None):
    try:
        return (str(path), path.stat().st_mtime_ns) if path else None
    except OSError:
        return None


def behavior(data: Path, wait: bool = True) -> dict:
    """입력 파일(경로·mtime)과 날짜가 같으면 캐시. wait=False 면 무거운 계산은 뒤에서 하고 pending 을 돌려준다."""
    market, lake = data.parent / "market_data", data / "lake"
    files = [(s, _price_file(market, s)) for s in _symbols(data)]
    today = date.today()
    key = (today, str(data), tuple((s, _stamp(p)) for s, p in files), tuple(map(_stamp, sorted(lake.glob("*manifest*")))))

    def compute():
        with _lock:
            if _cache.get("key") != key:
                value = {"pending": False, "symbols": [_symbol_row(s, p) for s, p in files],
                         "cot": [_cot_row(m, lake, today) for m in COT_MARKETS]}
                _cache.update(key=key, value=value)
            return _cache["value"]

    global _worker
    if wait or _cache.get("key") == key or not any(p for _, p in files):
        return compute()
    if _worker is None or not _worker.is_alive():
        _worker = threading.Thread(target=compute, daemon=True)
        _worker.start()
    return {"pending": True, "symbols": [], "cot": []}


def build(data: Path) -> dict:
    return {"tier_a": tier_a(data.parent / "docs" / "quant_research"), "behavior": behavior(data, wait=False)}
