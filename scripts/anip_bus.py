"""ANIP 버스: 종목별 믿음·융합·스트레스를 파일 한 장(latest.json)과 이력(history.jsonl)으로 교환한다.

12(헤지)·11(배분)이 산문 대신 이 파일을 읽는다. 크기를 줄이는 방향 정보만 담고 한도 판정은 하지 않는다.
DATA 경로는 호출 시점에 common.DATA 로 정한다(테스트에서 monkeypatch 가능).
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

HISTORY_KEEP = 500


def _dir() -> Path:
    return common.DATA / "anip_bus"


def _latest_path(path=None) -> Path:
    return Path(path) if path else _dir() / "latest.json"


def _num(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def publish(symbol: str, beliefs: list, fused: dict, stress: list, path=None) -> dict:
    """종목 하나의 최신 상태를 쓴다. 다른 종목 항목은 보존. stress_multiplier·kelly 는 belief_fusion 으로 결정론 계산."""
    import belief_fusion
    sym = str(symbol).upper()
    stress = list(stress or [])
    try:
        sm = belief_fusion.stress_multiplier(stress) if stress else 1.0
    except (KeyError, TypeError):
        sm = 1.0
    try:
        kelly = belief_fusion.kelly_fraction(fused, sm) if fused and fused.get("ok") else 0.0
    except (KeyError, TypeError):
        kelly = 0.0
    entry = {"beliefs": list(beliefs or []), "fused": fused or {}, "stress": stress,
             "stress_multiplier": round(_num(sm, 1.0), 5), "kelly": round(_num(kelly), 5)}
    p = _latest_path(path)
    cur = latest(p)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    symbols = dict(cur.get("symbols") or {})
    symbols[sym] = entry
    doc = {"ts": ts, "symbols": symbols}
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)
    _append_history(p.parent / "history.jsonl", {"ts": ts, "symbol": sym, **entry})
    return doc


def _append_history(hp: Path, row: dict) -> None:
    with open(hp, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    try:
        lines = hp.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    if len(lines) > HISTORY_KEEP:
        hp.write_text("\n".join(lines[-HISTORY_KEEP:]) + "\n", encoding="utf-8")


def latest(path=None) -> dict:
    """없거나 깨졌으면 빈 껍데기({"ts": None, "symbols": {}})."""
    try:
        d = json.loads(_latest_path(path).read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("symbols"), dict):
            return d
    except (OSError, ValueError):
        pass
    return {"ts": None, "symbols": {}}
