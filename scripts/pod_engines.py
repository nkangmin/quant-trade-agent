"""pod 별 후보를 코드로 고른다 (V5 F1). 주문·수량 계산·LLM·외부 호출 없음. 규칙: docs/PLAN_V5_E_DRAFT.md

  python scripts/pod_engines.py scan [--pod X]   data/pod_engine.md, data/pod_engine.json 을 쓴다

후보 1건: {symbol, side, reason, ref_only}. ref_only=True 는 참고 신호이며 주문에 쓰지 않는다.
자료가 없거나 오래되면 후보는 비어 있다. 임계값은 백테스트하지 않았다.
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import cross_asset_data  # noqa: E402
import engine  # noqa: E402
import market_data  # noqa: E402
import modes  # noqa: E402
from common import load_json, save_json  # noqa: E402
from quant_core.stat_econometrics import engle_granger  # noqa: E402

PAIRS = modes.STATARB_PAIRS
LOOKBACK, Z_WINDOW, Z_ENTRY = 252, 60, 2.0
MAX_AGE_DAYS = 5
_LEGACY = {"micro": "beast", "event": "scalp", "macro": "long"}
_OMNI = ("micro", "event", "macro", "statarb", "shield")


def _item(symbol: str, reason: str, side: str = "BUY", ref_only: bool = False) -> dict:
    return {"symbol": symbol, "side": side, "reason": reason, "ref_only": ref_only}


def _fresh(last, now: float) -> bool:
    return (pd.Timestamp(now, unit="s") - pd.Timestamp(last)).days <= MAX_AGE_DAYS


def pair_signal(y: str, x: str, now: float) -> list[dict]:
    """공적분 페어의 스프레드가 벌어지면 싼 쪽 BUY, 비싼 쪽은 참고용 SHORT."""
    try:
        d = pd.concat([market_data.read(s)["close"] for s in (y, x)], axis=1, join="inner").dropna().tail(LOOKBACK)
    except (OSError, KeyError, ValueError):
        return []
    if len(d) < LOOKBACK or not _fresh(d.index[-1], now):
        return []
    fit = engle_granger(d.iloc[:, 0], d.iloc[:, 1])
    if not fit["cointegrated"] or fit["beta"] <= 0:
        return []
    tail = fit["resid"][-Z_WINDOW:]
    sd = float(np.std(tail, ddof=1))
    if not sd > 0:
        return []
    z = float((tail[-1] - tail.mean()) / sd)
    if abs(z) < Z_ENTRY:
        return []
    cheap, rich = (y, x) if z < 0 else (x, y)
    why = f"{y}/{x} 스프레드 z={z:+.1f}"
    return [_item(cheap, why), _item(rich, why, side="SHORT", ref_only=True)]


def shield(now: float) -> list[dict]:
    why = []
    try:
        s = cross_asset_data.vix_ratio()
        if len(s) and _fresh(s.index[-1], now) and float(s.iloc[-1]) > 1:
            why.append(f"VIX/VIX3M {float(s.iloc[-1]):.2f}")
    except (OSError, KeyError, ValueError):
        pass
    meta = common.DATA / "market_meta.json"
    if meta.exists() and now - meta.stat().st_mtime <= MAX_AGE_DAYS * 86400 \
            and (load_json(meta, {}) or {}).get("regime") == "BEAR_CRASH":
        why.append("국면 BEAR_CRASH")
    return [_item(t, ", ".join(why)) for t in ("SGOV", "GLD")] if why else []


def candidates(pod: str, now: float | None = None) -> list[dict]:
    now = now or time.time()
    if pod in _LEGACY:
        return [_item(s, f"{pod} 엔진 신호") for s in engine.candidates(_LEGACY[pod], now)]
    if pod == "statarb":
        return [c for y, x in PAIRS for c in pair_signal(y, x, now)]
    if pod == "shield":
        return shield(now)
    if pod != "omni":
        raise ValueError(f"알 수 없는 pod: {pod!r}")
    doc = load_json(common.DATA / "pod_allocation.json", {}) or {}
    weights = doc.get("weights") or {}
    out: dict[tuple, dict] = {}
    for p in _OMNI:
        if weights and not weights.get(p):
            continue
        for c in candidates(p, now):
            out.setdefault((c["symbol"], c["side"]), c)
    return list(out.values())


def buys(found: list[dict]) -> list[str]:
    return list(dict.fromkeys(c["symbol"] for c in found if c["side"] == "BUY" and not c["ref_only"]))


def scan(pod: str, now: float | None = None) -> list[dict]:
    now = now or time.time()
    found = candidates(pod, now)
    stamp = datetime.fromtimestamp(now).isoformat(timespec="seconds")
    lines = [f"# pod 엔진 · {modes.PODS[pod]['ko']} ({stamp})"]
    lines += [f"- {c['symbol']}: {c['side']} · {c['reason']}{' (참고만, 주문 금지)' if c['ref_only'] else ''}" for c in found]
    common.DATA.mkdir(parents=True, exist_ok=True)
    (common.DATA / "pod_engine.md").write_text("\n".join(lines if found else lines + ["후보 없음"]) + "\n", encoding="utf-8")
    save_json(common.DATA / "pod_engine.json", {"pod": pod, "ts": now, "candidates": found})
    return found


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["scan"])
    ap.add_argument("--pod", default=None)
    a = ap.parse_args(argv)
    pod = modes.normalize_pod(a.pod) if a.pod else modes.get_pod()
    if not pod:
        ap.error(f"알 수 없는 pod: {a.pod}")
    scan(pod)
    print((common.DATA / "pod_engine.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
