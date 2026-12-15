"""ANIP: 에이전트 간 내부 통신용 타입 확률 스키마. 산문 대신 숫자와 검증 가능한 조건만 오간다."""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone

REGIMES = ("BULL", "SIDEWAYS", "VOLATILE", "CRASH")
FAMILIES = ("claude", "gemini", "quant_core")
PENALTY_KEYS = ("regime_fragility", "tail_correlation", "liquidity_cliff", "factor_crowding", "hidden_event")
VERSION = "1"
_NUM = ("horizon_bars", "expected_return_bps", "return_std_bps", "tail_left_5pct_bps", "p_up", "epistemic_uncertainty", "information_gain_kl")
_STR_MAX = 200


class AnipError(ValueError):
    pass


def _fin(v, name):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise AnipError(f"{name}: 숫자가 아님")
    if not math.isfinite(x):
        raise AnipError(f"{name}: 유한하지 않음")
    return x


def _clean(s, limit=_STR_MAX) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(s))[:limit]


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validate_belief(d: dict) -> dict:
    """검증 후 정규화한 새 dict 를 돌려준다. 위반이면 AnipError."""
    if not isinstance(d, dict):
        raise AnipError("dict 가 아님")
    out = {"anip_version": VERSION}
    fam = d.get("model_family")
    if fam not in FAMILIES:
        raise AnipError(f"model_family: {fam!r}")
    for k in ("agent_id", "model_id", "symbol"):
        if not d.get(k):
            raise AnipError(f"{k}: 누락")
        out[k] = _clean(d[k], 80)
    out["model_family"] = fam
    out["ts_utc"] = _clean(d.get("ts_utc") or now_utc(), 40)
    for k in _NUM:
        out[k] = _fin(d.get(k, 0.0 if k == "information_gain_kl" else None), k)
    if not 0 <= out["p_up"] <= 1:
        raise AnipError("p_up 범위")
    if not 0 <= out["epistemic_uncertainty"] <= 1:
        raise AnipError("epistemic_uncertainty 범위")
    if out["return_std_bps"] <= 0:
        raise AnipError("return_std_bps 는 양수")
    if out["tail_left_5pct_bps"] > 0:
        raise AnipError("tail_left_5pct_bps 는 0 이하")
    if out["horizon_bars"] < 1:
        raise AnipError("horizon_bars")
    if out["information_gain_kl"] < 0:
        raise AnipError("information_gain_kl 음수")
    rp = d.get("regime_posterior")
    if not isinstance(rp, dict):
        raise AnipError("regime_posterior 누락")
    post = {r: _fin(rp.get(r, 0.0), f"regime.{r}") for r in REGIMES}
    if min(post.values()) < 0 or abs(sum(post.values()) - 1) > 1e-6:
        raise AnipError("regime_posterior 합이 1이 아님")
    out["regime_posterior"] = post
    lin = d.get("signal_lineage") or []
    if not isinstance(lin, list):
        raise AnipError("signal_lineage 는 배열")
    out["signal_lineage"] = [_clean(x, 80) for x in lin[:20]]
    out["falsification_trigger"] = _clean(d.get("falsification_trigger", ""))
    return out


def make_belief(**kw) -> dict:
    return validate_belief(kw)


def validate_stress(d: dict) -> dict:
    if not isinstance(d, dict):
        raise AnipError("dict 가 아님")
    pen = d.get("penalties") or {}
    out_pen = {}
    for k in PENALTY_KEYS:
        v = _fin(pen.get(k, 0.0), k)
        if not 0 <= v <= 1:
            raise AnipError(f"{k} 범위")
        out_pen[k] = v
    for k in ("attacker_family", "target_family"):
        if d.get(k) not in FAMILIES:
            raise AnipError(f"{k}: {d.get(k)!r}")
    if not d.get("symbol"):
        raise AnipError("symbol 누락")
    return {"attacker_family": d["attacker_family"], "target_family": d["target_family"], "symbol": _clean(d["symbol"], 40),
            "penalties": out_pen, "veto_request": bool(d.get("veto_request", False)),
            "evidence_ids": [_clean(x, 80) for x in (d.get("evidence_ids") or [])[:20]]}


def parse_belief_json(text: str) -> dict:
    """LLM 이 낸 문자열에서 JSON 객체 하나를 뽑아 검증한다(코드펜스·앞뒤 잡글 허용). 실패하면 AnipError."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise AnipError("JSON 없음")
    try:
        return validate_belief(json.loads(m.group(0)))
    except ValueError as e:
        if isinstance(e, AnipError):
            raise
        raise AnipError(f"JSON 해석 실패: {e}")


def regime_vector(b: dict) -> list[float]:
    return [b["regime_posterior"][r] for r in REGIMES]
