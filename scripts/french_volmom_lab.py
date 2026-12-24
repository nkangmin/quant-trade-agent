"""변동성 관리 모멘텀 (Tier A 탐색, 주문 없음, 봉인 holdout 미사용).

기제(백테스트 전에 고정): 상대방=BEHAVIORAL_BIAS(과소반응, 패자 공매도 쪽의 복권 선호) +
LIQUIDITY_&_RISK_TRANSFER(모멘텀 폭락 위험의 인수). 모멘텀 분산은 지속되지만 기대수익은 분산에
비례해 오르지 않으므로(Barroso & Santa-Clara 2015, Daniel & Moskowitz 2016)
w_t = min(cap, sigma*/sigma_{t-1}) 가 샤프를 높여야 한다. 부호: diff(관리-원본 샤프) > 0.
반증: diff <= 0 이 한 시대(1926-62, 1963-99, 2000-) 중 둘 이상에서 나오면 기제 폐기.
문헌이 알려 준 규칙이라 2015년 이전은 표본 밖이 아니다.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import data_lake  # noqa: E402
from quant_core.anytime_valid import e_process  # noqa: E402

WINDOW, TARGET, CAP, BPS = 126, 0.12, 2.0, 10.0
BLOCK, REPS, SEED, BOUND = 21, 2000, 7, 0.25  # 결과를 보기 전에 고정
FACTOR_COSTS = (0.0, 0.01, 0.02, 0.04)  # 팩터 내부 회전 비용 가정(연, 비중 1 기준). 실측 아님
ERAS = (("1926-1962", "1926", "1962"), ("1963-1999", "1963", "1999"), ("2000-", "2000", "2100"))


def managed(mom: pd.Series, window: int = WINDOW, target: float = TARGET, cap: float = CAP,
            bps: float = BPS) -> pd.DataFrame:
    """w_t 는 t-1 까지의 수익률만 쓴다. 비용은 비중 변화에만 매긴다(팩터 내부 회전 비용 미반영: 관리형에 유리한 누락)."""
    var = (mom ** 2).rolling(window).mean().shift(1) * 252
    w = (target / np.sqrt(var)).clip(upper=cap)
    net = w * mom - w.diff().abs().fillna(0.0) * bps / 1e4
    return pd.DataFrame({"raw": mom, "managed": net, "w": w}).dropna()


def stats(r: pd.Series) -> dict:
    curve = (1.0 + r).cumprod()
    return {"sharpe": float(r.mean() / r.std() * np.sqrt(252)),
            "mdd": float((curve / curve.cummax().clip(lower=1.0) - 1.0).min()),
            "skew": float(r.skew())}


def sharpe_diff_ci(raw, man, block: int = BLOCK, reps: int = REPS, seed: int = SEED) -> list[float]:
    """쌍을 유지하는 원형 블록 부트스트랩의 샤프 차이 95% 구간."""
    x = np.column_stack([raw, man])
    n = len(x)
    rng = np.random.default_rng(seed)
    diffs = np.empty(reps)
    for i in range(reps):
        start = rng.integers(0, n, size=-(-n // block))
        s = x[((start[:, None] + np.arange(block)).ravel()[:n]) % n]
        sh = s.mean(axis=0) / s.std(axis=0, ddof=1) * np.sqrt(252)
        diffs[i] = sh[1] - sh[0]
    return [float(q) for q in np.quantile(diffs, [0.025, 0.975])]


def cost_sensitivity(df: pd.DataFrame, costs=FACTOR_COSTS) -> dict:
    """팩터 회전 비용 c(연)를 원본에는 c, 관리형에는 w*c 로 매긴 샤프 차이."""
    return {f"{c:.2f}": stats(df["managed"] - df["w"] * c / 252)["sharpe"] - stats(df["raw"] - c / 252)["sharpe"]
            for c in costs}


def report(mom: pd.Series) -> dict:
    df = managed(mom)
    out = {}
    for name, a, b in ERAS:
        part = df.loc[a:b]
        if len(part) < 252:
            continue
        raw, man = stats(part["raw"]), stats(part["managed"])
        out[name] = {"days": len(part), "raw": raw, "managed": man, "sharpe_diff": man["sharpe"] - raw["sharpe"],
                     "sharpe_diff_ci95": sharpe_diff_ci(part["raw"], part["managed"]),
                     "sharpe_diff_by_factor_cost": cost_sensitivity(part)}
    bad = sum(v["sharpe_diff"] <= 0 for v in out.values())
    valid = [v for v in out.values() if np.isfinite(v["sharpe_diff"])]
    verdict = "INSUFFICIENT" if len(valid) < 2 else "FALSIFIED" if bad >= 2 else "NOT_FALSIFIED"
    # e-process 는 샤프가 아니라 일평균 수익률 차이(H0: E[관리-원본 | 과거] <= 0)를 검정한다
    e = e_process(df["managed"] - df["raw"], BOUND)
    mean_test = {"bound": BOUND, "e_max": float(e.max()), "e_last": float(e[-1]), "rejects_5pct": bool(e.max() >= 20)} \
        if len(e) else None
    return {"eras": out, "verdict": verdict, "mean_diff_eprocess": mean_test,
            "note": "Tier A 탐색. 승격 근거가 아니다. French 팩터는 비용 전 롱숏이며 개정 편향이 있다. 팩터 내부 회전 비용은 기본 샤프에 없고 sharpe_diff_by_factor_cost 의 가정값으로만 본다."}


def main() -> int:
    mom = data_lake.as_of(pd.Timestamp.today().date(), ["french.mom.Mom"])["french.mom.Mom"]
    res = report(mom.sort_index())
    print(json.dumps(res, ensure_ascii=False, indent=1))
    Path(__file__).resolve().parent.parent.joinpath("docs/quant_research/french_volmom_tier_a.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
