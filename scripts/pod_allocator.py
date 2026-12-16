"""pod 비중 배분(결정론, LLM 호출 없음). 지금 시점의 지표 한 장만 쓰므로 미래 자료를 보지 않는다.

  python scripts/pod_allocator.py [--telemetry 파일] [--vix-term VIX/VIX3M] [--dry-run]

결과: data/pod_allocation.json. 비중은 0 이상, 합 1 이하(남는 것은 현금), omni 는 제외.
자료가 없으면 보수적인 값으로 대신한다. 이 비중은 참고 배분이며 리스크 계산기의 한도를 늘리지 않는다.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

PODS = ("micro", "event", "macro", "statarb", "shield")
REGIMES = ("BULL", "SIDEWAYS", "VOLATILE", "CRASH")
BASE = np.array([                      # 행: 국면, 열: PODS
    [0.15, 0.30, 0.35, 0.15, 0.05],
    [0.10, 0.20, 0.25, 0.30, 0.10],
    [0.05, 0.10, 0.20, 0.20, 0.25],
    [0.00, 0.00, 0.10, 0.10, 0.40],
])
MAX_AGE_H = 72                         # 이보다 오래된 텔레메트리는 없는 것으로 본다


def _num(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _posterior(p) -> np.ndarray | None:
    if not isinstance(p, dict):
        return None
    vals = [_num(p.get(k)) for k in REGIMES]
    if any(v is None or v < 0 for v in vals) or sum(vals) <= 0:
        return None
    a = np.array(vals) / sum(vals)
    return None if np.allclose(a, 0.25) else a      # 균등값은 telemetry 의 '모름' 표시다


def _brier(b) -> float | None:
    """숫자, {모델: brier}, {모델: {"brier": x}} 를 받아 평균을 낸다."""
    items = b.values() if isinstance(b, dict) else [b]
    vals = [_num(v.get("brier") if isinstance(v, dict) else v) for v in items]
    vals = [v for v in vals if v is not None and 0 <= v <= 1]
    return float(np.mean(vals)) if vals else None


def compute(regime_posterior=None, absorption=None, bocpd_prob=None, brier=None, vix_term_ratio=None) -> dict:
    reasons: list[str] = []
    post = _posterior(regime_posterior)
    if post is None:
        post = np.array([0.0, 0.0, 0.5, 0.5])
        reasons.append("국면 확률 없음: 변동·급락 반반으로 가정")
    ar, cp, vr, bs = _num(absorption), _num(bocpd_prob), _num(vix_term_ratio), _brier(brier)
    for label, v, sub in (("흡수비", ar, "0.8"), ("변화점 확률", cp, "0.5"), ("VIX 기간구조", vr, "1.0"), ("Brier", bs, "0.25")):
        if v is None:
            reasons.append(f"{label} 없음: 보수값 {sub} 사용")
    ar_u, cp_u = 0.8 if ar is None else ar, 0.5 if cp is None else cp
    vr_u, bs_u = 1.0 if vr is None else vr, 0.25 if bs is None else bs

    w = post @ BASE
    g_abs = 1 - 0.5 * float(np.clip((ar_u - 0.4) / 0.4, 0, 1))
    g_cp = 1 - 0.5 * float(np.clip(cp_u, 0, 1))
    g_vix = 1 - 0.5 * float(np.clip((vr_u - 0.9) / 0.2, 0, 1))
    g_skill = 1 - 0.5 * float(np.clip((bs_u - 0.20) / 0.05, 0, 1))
    stress = g_abs * g_cp * g_vix
    gross = np.array([stress * g_skill, stress * g_skill, stress, stress * g_skill, 1.0])   # shield 는 줄이지 않는다
    out = w * gross
    out[4] += 0.5 * float(np.sum(w - out))          # 줄인 몫의 절반만 방어로, 나머지는 현금 (합은 늘지 않는다)
    out = np.clip(out, 0, 1)
    if out.sum() > 1:
        out = out / out.sum()
    out = np.floor(out * 10000) / 10000             # 내림: 반올림으로 합이 1을 넘지 않게
    reasons.append(f"위험 배수 {stress:.2f} (흡수 {g_abs:.2f} x 변화점 {g_cp:.2f} x VIX {g_vix:.2f}), 예측력 배수 {g_skill:.2f}")
    return {
        "weights": {p: float(v) for p, v in zip(PODS, out)},
        "regime": {k: round(float(v), 5) for k, v in zip(REGIMES, post)},
        "absorption": ar, "bocpd": cp, "reasons": reasons,
    }


def allocate(regime_posterior=None, absorption=None, bocpd_prob=None, brier=None, vix_term_ratio=None,
             path: Path | None = None, write: bool = True, now: datetime | None = None) -> dict:
    doc = {"ts": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
           **compute(regime_posterior, absorption, bocpd_prob, brier, vix_term_ratio)}
    if write:
        common.save_json(Path(path) if path else common.DATA / "pod_allocation.json", doc)
    return doc


def inputs_from_telemetry(doc, now: datetime | None = None) -> dict:
    """telemetry.json → allocate 인자. 없거나 낡았으면 빈 dict (= 보수적 배분)."""
    if not isinstance(doc, dict):
        return {}
    try:
        t = datetime.strptime(str(doc["ts"])[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except (KeyError, ValueError):
        return {}
    if ((now or datetime.now(timezone.utc)) - t).total_seconds() > MAX_AGE_H * 3600:
        return {}
    return {"regime_posterior": doc.get("regime_posterior"),
            "absorption": (doc.get("rmt") or {}).get("absorption_ratio"),
            "bocpd_prob": doc.get("bocpd_change_prob"),
            "brier": doc.get("model_scores"),
            "vix_term_ratio": doc.get("vix_term_ratio")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="pod 비중 배분")
    ap.add_argument("--telemetry", default=None, help="기본 data/telemetry.json")
    ap.add_argument("--vix-term", type=float, default=None, help="VIX / VIX3M")
    ap.add_argument("--dry-run", action="store_true", help="파일을 쓰지 않는다")
    a = ap.parse_args(argv)
    kw = inputs_from_telemetry(common.load_json(Path(a.telemetry) if a.telemetry else common.DATA / "telemetry.json", {}))
    if a.vix_term is not None:
        kw["vix_term_ratio"] = a.vix_term
    print(json.dumps(allocate(write=not a.dry_run, **kw), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
