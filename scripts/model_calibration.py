"""모델 가족별 롤링 OOS 교정 점수(Brier·LogLoss·Brier Skill)와 융합 가중치. data/model_calibration.json.

예측은 나온 시점의 p 만 기록하고, 결과 y(0/1)는 시계가 끝난 뒤에 붙인다(룩어헤드 없음). 가중치는 과거 기록에서만 계산한다.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

WINDOW = 200          # 롤링 표본 수
SHRINK_K = 30         # 표본이 이만큼은 있어야 점수를 절반 신뢰
EPS = 1e-6


def path() -> Path:
    return common.DATA / "model_calibration.json"


def record(family: str, p_up: float, outcome: int, ts: str = "") -> None:
    j = common.load_json(path(), {}) or {}
    rows = j.setdefault(family, [])
    rows.append([min(max(float(p_up), 0.0), 1.0), 1 if outcome else 0, ts])
    j[family] = rows[-WINDOW:]
    common.save_json(path(), j)


def scores(pairs: list) -> dict:
    n = len(pairs)
    if n == 0:
        return {"n": 0, "brier": None, "logloss": None, "bss": None}
    p = [min(max(x[0], EPS), 1 - EPS) for x in pairs]
    y = [x[1] for x in pairs]
    brier = sum((a - b) ** 2 for a, b in zip(p, y)) / n
    ll = -sum(b * math.log(a) + (1 - b) * math.log(1 - a) for a, b in zip(p, y)) / n
    base = sum(y) / n
    ref = base * (1 - base)                       # 기저율만 아는 예측의 Brier
    bss = 1 - brier / ref if ref > 1e-9 else 0.0
    return {"n": n, "brier": round(brier, 5), "logloss": round(ll, 5), "bss": round(bss, 5)}


def family_scores(family: str) -> dict:
    return scores((common.load_json(path(), {}) or {}).get(family, []))


def weight(family: str) -> float:
    """융합용 교정 가중치 c. 기록이 없으면 1(중립). 기술이 있으면 올라가고 음의 기술이면 바닥(0.05)까지 내려간다."""
    s = family_scores(family)
    if not s["n"]:
        return 1.0
    shrink = s["n"] / (s["n"] + SHRINK_K)
    return max(0.05, 1 + shrink * min(max(10 * s["bss"], -0.95), 3.0))


def weights(families) -> dict:
    return {f: weight(f) for f in families}
