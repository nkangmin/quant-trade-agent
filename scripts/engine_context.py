"""세 엔진 보고서에 붙이는 공식 지표·학습 점수·전 종목 검증 판정. 매수 신호를 만들지 않고 정보를 더한다."""
from __future__ import annotations

import math
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import free_data  # noqa: E402
import trade_memory  # noqa: E402
import quant  # noqa: E402
from common import load_json  # noqa: E402

ENGINE_RESEARCH = {"long": "research_long.json", "swing": "research_swing.json", "day": "research_day.json"}


def daily(symbol: str, data: Path | None = None) -> pd.DataFrame | None:
    rows = (load_json((data or common.DATA) / "charts" / f"{symbol}.json", {}) or {}).get("daily") or []
    if len(rows) < 30:
        return None
    d = pd.DataFrame([r[:6] for r in rows if len(r) >= 6], columns=["t", "open", "high", "low", "close", "volume"])
    d = d[(d[["open", "high", "low", "close"]] > 0).all(axis=1)].reset_index(drop=True)
    return d if len(d) >= 30 else None


def annual_vol(symbol: str, data: Path | None = None) -> float | None:
    d = daily(symbol, data)
    if d is None:
        return None
    v = float(quant.yang_zhang_vol(d["open"], d["high"], d["low"], d["close"], 20).iloc[-1])
    return v if math.isfinite(v) and v > 0 else None


def weight_cap(symbol: str, data: Path | None = None) -> float | None:
    """변동성에 따른 종목 비중 상한. 자료가 없으면 None (다른 한도만 적용)."""
    v = annual_vol(symbol, data)
    return quant.vol_weight(v) if v else None


def metrics(symbol: str, data: Path | None = None) -> dict:
    d = daily(symbol, data)
    if d is None:
        return {}
    logc = np.log(d["close"])
    out: dict = {}
    vol = annual_vol(symbol, data)
    if vol:
        out.update(vol=vol, cap=quant.vol_weight(vol))
    if len(d) >= 140:
        out["hurst"] = float(quant.hurst(logc).iloc[-1])
    out["slope"] = float(quant.kalman_trend(logc)[1].iloc[-1])
    if len(d) >= 130:
        out["s"] = float(quant.s_score(logc).iloc[-1])
    return {k: v for k, v in out.items() if v is not None and math.isfinite(v)}


def learned_rank(symbol: str, data: Path | None = None) -> float | None:
    """전 종목 학습 점수의 백분위 (1 = 가장 높음 쪽). 학습 모델이 검증 미통과여도 참고로 보여준다."""
    return ((load_json((data or common.DATA) / "learned_scores.json", {}) or {}).get("percentile") or {}).get(symbol)


def note(symbol: str, data: Path | None = None) -> str:
    m, parts = metrics(symbol, data), []
    if "vol" in m:
        parts.append(f"연변동성 {m['vol']:.0%}(비중상한 {m['cap']:.0%})")
    if "hurst" in m:
        parts.append(f"Hurst {m['hurst']:.2f}({'추세성' if m['hurst'] > 0.55 else '되돌림성' if m['hurst'] < 0.45 else '무작위에 가까움'})")
    if "slope" in m:
        parts.append(f"칼만 추세 {m['slope'] * 252:+.0%}/년")
    if "s" in m:
        parts.append(f"s점수 {m['s']:+.1f}")
    short = ((load_json((data or common.DATA) / "free_data.json", {}) or {}).get("short") or {}).get(symbol)
    if short is not None:
        parts.append(f"공매도 거래비중 {short:.0%}")
    if data is None:
        remembered = trade_memory.line(symbol)
        if remembered:
            parts.append(remembered)
    rank = learned_rank(symbol, data)
    if rank is not None:
        parts.append(f"학습순위 상위 {1 - rank:.0%}" if rank < 1 else "학습순위 최상위")
    return " · ".join(parts)


def verdict(engine: str, data: Path | None = None) -> str:
    j = load_json((data or common.DATA) / ENGINE_RESEARCH[engine], None)
    if not j:
        return "전 종목 공식 검증: 아직 없음"
    passed = j.get("passed") or []
    table = j.get("table") or {}
    qqq = ((table.get("qqq") or {}).get("전체") or {}).get("cagr")
    others = [(v.get("전체") or {}).get("cagr") for k, v in table.items() if k not in ("qqq", "universe") and isinstance(v, dict)]
    others = [x for x in others if x is not None]
    versus = (f" · 비교: QQQ 보유 연 {qqq:.0%}, 시험한 방식 중 최고 연 {max(others):.0%}"
              if qqq is not None and others else "")
    return (f"전 종목 공식 검증({j.get('from')}~{j.get('to')}, {j.get('tried')}개 방식): "
            + (f"통과 {', '.join(passed)}" if passed else "통과한 방식 없음 → 공식 지표만으로는 사지 않는다") + versus)


def enrich(report: str, engine: str, data: Path | None = None) -> str:
    """보고서의 '- 종목:' 줄에 지표를 붙이고 맨 끝에 검증 판정을 적는다."""
    lines = []
    for line in report.rstrip("\n").split("\n"):
        m = re.match(r"^- ([A-Z][A-Z.]{0,5}):", line)
        extra = note(m.group(1), data) if m else ""
        lines.append(f"{line} | {extra}" if extra else line)
    extra = [verdict(engine, data)]
    if data is None and free_data.vix_line():
        extra.insert(0, free_data.vix_line())
    return "\n".join(lines + extra) + "\n"
