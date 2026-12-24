"""ANIP Belief Tensor 융합: 다수결 대신 정밀도 가중 베이지안 로그오즈 풀링, 모델 가족 간 JSD, 반증 페널티.

모든 결과는 크기를 '줄이는' 방향(size_multiplier ≤ 1)으로만 쓰인다. 한도·VETO 는 risk_calculator 가 정한다.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import anip  # noqa: E402

LAMBDA = 3.0              # size_multiplier = exp(-LAMBDA * JSD)
JSD_FLAG = 0.35           # 이 이상이면 추가 자료 수집
MISSING_PENALTY = 0.25    # 모델 가족 하나가 빠질 때마다 더하는 불확실성
KELLY_CAP = 0.25
_P_EPS = 1e-4
CLIFF_PENALTY = 0.5       # 유동성 절벽이면 liquidity_cliff 페널티 하한
VPIN_FLOOR = 0.5          # vpin 이 이 값을 넘는 만큼 최대 0.5 까지 페널티


def logit(p: float) -> float:
    p = min(max(p, _P_EPS), 1 - _P_EPS)
    return math.log(p / (1 - p))


def sigmoid(z: float) -> float:
    return 1 / (1 + math.exp(-z))


def _kl(p, q) -> float:
    return sum(a * math.log2(a / b) for a, b in zip(p, q) if a > 0)


def jsd(p, q) -> float:
    """Jensen-Shannon 발산, 밑 2 → [0,1]."""
    m = [(a + b) / 2 for a, b in zip(p, q)]
    return max(0.0, min(1.0, 0.5 * _kl(p, m) + 0.5 * _kl(q, m)))


def belief_dist(b: dict) -> list[float]:
    """믿음을 비교용 분포로: 방향(상승/하락)과 국면 사후확률을 반반 섞은 6-결과 분포."""
    return [0.5 * b["p_up"], 0.5 * (1 - b["p_up"])] + [0.5 * x for x in anip.regime_vector(b)]


def _pool(beliefs: list[dict], cal: dict) -> dict:
    """한 묶음의 믿음을 정밀도 가중으로 합친다. w_i = c_family · (1 - u_i)."""
    w = [max(1e-6, cal.get(b["model_family"], 1.0) * (1 - b["epistemic_uncertainty"])) for b in beliefs]
    sw = sum(w)
    z = sum(wi * logit(b["p_up"]) for wi, b in zip(w, beliefs)) / sw
    pw = [wi / (b["return_std_bps"] ** 2) for wi, b in zip(w, beliefs)]
    spw = sum(pw)
    mu = sum(x * b["expected_return_bps"] for x, b in zip(pw, beliefs)) / spw
    between = sum(x * (b["expected_return_bps"] - mu) ** 2 for x, b in zip(pw, beliefs)) / spw
    within = sum(x * b["return_std_bps"] ** 2 for x, b in zip(pw, beliefs)) / spw
    regime = {r: sum(wi * b["regime_posterior"][r] for wi, b in zip(w, beliefs)) / sw for r in anip.REGIMES}
    return {"p_up": sigmoid(z), "expected_return_bps": mu, "return_std_bps": math.sqrt(within + between),
            "tail_left_5pct_bps": sum(wi * b["tail_left_5pct_bps"] for wi, b in zip(w, beliefs)) / sw,
            "epistemic_uncertainty": sum(wi * b["epistemic_uncertainty"] for wi, b in zip(w, beliefs)) / sw,
            "regime_posterior": regime, "weights": [round(x / sw, 4) for x in w]}


def fuse(beliefs: list[dict], calibration: dict | None = None, expected_families=("claude", "gemini"), lam: float = LAMBDA) -> dict:
    """같은 종목·시계의 믿음들을 합친다. 검증 실패한 텐서는 rejected 로 분리한다. 믿음이 하나도 없으면 ok=False."""
    good, rejected = [], []
    for b in beliefs or []:
        try:
            good.append(anip.validate_belief(b))
        except anip.AnipError as e:
            rejected.append(str(e))
    if not good:
        return {"ok": False, "reason": "유효한 믿음 없음", "rejected": rejected, "size_multiplier": 0.0}
    cal = calibration or {}
    fused = _pool(good, cal)
    by_fam: dict[str, list] = {}
    for b in good:
        by_fam.setdefault(b["model_family"], []).append(b)
    fam_fused = {f: _pool(bs, cal) for f, bs in by_fam.items()}
    dists = [belief_dist({"p_up": v["p_up"], "regime_posterior": v["regime_posterior"]}) for v in fam_fused.values()]
    pair = [jsd(dists[i], dists[j]) for i in range(len(dists)) for j in range(i + 1, len(dists))]
    d = sum(pair) / len(pair) if pair else 0.0
    missing = [f for f in expected_families if f not in by_fam]
    u = min(1.0, fused["epistemic_uncertainty"] + MISSING_PENALTY * len(missing))
    fused["epistemic_uncertainty"] = u
    size = math.exp(-lam * d)
    return {"ok": True, "symbol": good[0]["symbol"], "horizon_bars": good[0]["horizon_bars"], **fused,
            "jsd": round(d, 5), "size_multiplier": round(size, 5), "need_more_data": d > JSD_FLAG,
            "families_present": sorted(by_fam), "families_missing": missing, "rejected": rejected,
            "family_p_up": {f: round(v["p_up"], 4) for f, v in fam_fused.items()}}


def red_team_cap(fused: dict, beliefs: list[dict], red: dict, veto: bool = False, lam: float = LAMBDA) -> dict:
    """SOLO 반증: (a) quant_core 사전확률, (b) Claude 구조 믿음, (c) 격리된 Claude 레드팀의 쌍별 JSD 평균.
    레드팀은 p_up·기대수익에 섞이지 않고 size_multiplier 를 낮추거나(min) 0 으로 거부만 한다."""
    groups = [[b for b in beliefs if b["model_family"] == f] for f in ("quant_core", "claude")]
    views = [_pool(g, {}) for g in groups if g] + [red]
    dists = [belief_dist(v) for v in views]
    pair = [jsd(dists[i], dists[j]) for i in range(len(dists)) for j in range(i + 1, len(dists))]
    d = sum(pair) / len(pair) if pair else 0.0
    size = 0.0 if veto else min(fused["size_multiplier"], math.exp(-lam * d))
    return {**fused, "size_multiplier": round(size, 5), "jsd": max(fused["jsd"], round(d, 5)),
            "red_team": {"status": "ok", "veto": veto, "p_up": round(red["p_up"], 4), "jsd_triad": round(d, 5)}}


def direction(fused: dict) -> str:
    """기대수익과 p_up 이 같은 쪽일 때만 LONG/SHORT, 엇갈리면 FLAT. SHORT 는 주문 권한이 아니다(현물은 롱 전용)."""
    mu, p = fused.get("expected_return_bps", 0.0), fused.get("p_up", 0.5)
    if mu > 0 and p > 0.5:
        return "LONG"
    if mu < 0 and p < 0.5:
        return "SHORT"
    return "FLAT"


# ── Falsification Engine ────────────────────────────────────────────────────
def deterministic_stress(fused: dict, feats: dict | None = None, side: str = "LONG") -> dict:
    """결정론 기본 스트레스. feats(옵션): tail_corr, spread_bps, liquidity_cliff, vpin, factor_crowding, event_risk.
    side=SHORT 면 국면 취약성을 상승 국면 쪽으로 본다."""
    f = feats or {}
    r = fused.get("regime_posterior", {})
    against = "BULL" if side == "SHORT" else "CRASH"
    liq = max(float(f.get("spread_bps", 0.0)) / 100, CLIFF_PENALTY if f.get("liquidity_cliff") else 0.0,
              float(f.get("vpin", 0.0)) - VPIN_FLOOR)
    pen = {"regime_fragility": min(1.0, r.get(against, 0) + 0.5 * r.get("VOLATILE", 0)),
           "tail_correlation": min(1.0, max(0.0, float(f.get("tail_corr", 0.0)))),
           "liquidity_cliff": min(1.0, max(0.0, liq)),
           "factor_crowding": min(1.0, max(0.0, float(f.get("factor_crowding", 0.0)))),
           "hidden_event": min(1.0, max(0.0, float(f.get("event_risk", 0.0))))}
    return {"attacker_family": "quant_core", "target_family": "quant_core", "symbol": fused.get("symbol", "?"),
            "penalties": pen, "veto_request": False, "evidence_ids": ["deterministic"]}


def opposite_family(fused: dict) -> str:
    """가장 가중이 큰 가족의 반대편이 공격자. 단일 가족이면 남은 가족."""
    present = fused.get("families_present") or []
    target = "claude" if "claude" in present and "gemini" not in present else ("gemini" if "gemini" in present and "claude" not in present else None)
    if target:
        return "gemini" if target == "claude" else "claude"
    p = fused.get("family_p_up", {})
    lead = max((f for f in p if f != "quant_core"), key=lambda f: abs(p[f] - 0.5), default="claude")
    return "gemini" if lead == "claude" else "claude"


def falsify(fused: dict, attacker=None, feats: dict | None = None, side: str = "LONG") -> list[dict]:
    """반대 모델 가족이 공격한다. attacker(fused, family) → StressPenaltyTensor dict. 실패하면 결정론 스트레스만 남는다."""
    out = [anip.validate_stress(deterministic_stress(fused, feats, side))]
    if attacker is not None:
        fam = opposite_family(fused)
        try:
            t = attacker(fused, fam)
            t.setdefault("attacker_family", fam)
            t.setdefault("target_family", "gemini" if fam == "claude" else "claude")
            t.setdefault("symbol", fused.get("symbol", "?"))
            out.append(anip.validate_stress(t))
        except Exception:                      # 공격자 장애·형식 오류는 거래를 늘리지 않는다 — 결정론 스트레스만 적용
            pass
    return out


def stress_multiplier(tensors: list[dict]) -> float:
    """키별 최대 페널티를 곱셈으로 합친다. veto_request 는 크기를 절반으로 줄일 뿐 늘리지는 못한다."""
    mult = 1.0
    for k in anip.PENALTY_KEYS:
        mult *= 1 - max((t["penalties"][k] for t in tensors), default=0.0) * 0.8
    if any(t.get("veto_request") for t in tensors):
        mult *= 0.5
    return max(0.0, min(1.0, mult))


def kelly_fraction(fused: dict, stress_mult: float = 1.0, cap: float = KELLY_CAP, side: str = "LONG") -> float:
    """분수 켈리 비율(자산 대비). 불확실성·JSD·스트레스로 축소하며 그 방향(side)의 우위가 없으면 0."""
    sd = fused["return_std_bps"]
    mu = fused["expected_return_bps"] * (-1 if side == "SHORT" else 1)
    if sd <= 0 or mu <= 0:
        return 0.0
    f = (mu / sd ** 2) * 1e4 * (1 - fused["epistemic_uncertainty"]) * fused["size_multiplier"] * stress_mult
    return max(0.0, min(f * cap, 1.0))     # 무레버리지 상한 1.0, 최종 수량은 risk_calculator 가 정한다
