"""V14-58: HAR 대비 rough+HAR 앙상블의 1일 앞 QLIKE Diebold-Mariano 검정 (Tier A, 주문 연결 없음, 파일 쓰기 없음).

앙상블 가중은 t 까지 실현된 QLIKE 평균의 역수(확장창). HYG 를 뺀 cross_asset ETF 전부, Bonferroni.
분산은 Garman-Klass(야간 갭 제외).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from quant_core import rough_vol as rv  # noqa: E402
from quant_core.jump_and_vol import har_rvj_walk_forward  # noqa: E402

START, REFIT, WINDOW, BURN, ALPHA = 500, 22, 500, 250, 0.05


def forecasts(v) -> dict[str, np.ndarray]:
    """out[t] = v[t+1] 의 예측(t < BURN 은 NaN 가능). rough·har 는 rough_vol.compare_qlike 와 같은 식."""
    v = np.asarray(v, dtype=float)
    n, x = len(v), np.log(v)
    m = np.full(n, np.nan)
    for s in range(BURN, n, REFIT):
        H = float(np.clip(rv.estimate_hurst(x[:s + 1]), 0.01, 0.49))
        m[s:s + REFIT] = rv.rfsv_forecast(x[:s + REFIT], H, 1, WINDOW)[s:]
    s2 = np.full(n, np.nan)
    e2 = (x[BURN + 1:] - m[BURN:-1]) ** 2
    s2[BURN + 1:] = np.cumsum(e2) / np.arange(1, len(e2) + 1)
    rough = np.exp(m + s2 / 2)
    har = har_rvj_walk_forward(v, np.zeros(n))
    har = np.where(har > 0, har, rv.ewma_forecast(v))

    # w[t] 는 v[t] 까지 실현된 손실만 쓴다 (예측 f[s] 의 손실은 s+1 에 알려진다)
    w = np.full(n, np.nan)
    first = BURN + 1                       # rough 예측이 처음 유효한 시점(s2 필요)
    if n > first + 1:
        cr = np.cumsum(rv.qlike(v[first + 1:], rough[first:-1]))
        ch = np.cumsum(rv.qlike(v[first + 1:], har[first:-1]))
        w[first + 1:] = ch / (cr + ch)     # = (1/cr) / (1/cr + 1/ch)
    return {"rough": rough, "har": har, "w": w, "ens": w * rough + (1 - w) * har}


def evaluate(v) -> dict:
    v = np.asarray(v, dtype=float)
    if len(v) <= START + 30:
        raise ValueError("표본이 모자람")
    f = forecasts(v)
    loss = {k: rv.qlike(v[START + 1:], f[k][START:-1]) for k in ("ens", "har")}
    dm = rv.dm_test(loss["ens"], loss["har"])
    return {"n_oos": len(v) - 1 - START, "qlike_ens": float(loss["ens"].mean()),
            "qlike_har": float(loss["har"].mean()), "w_rough_mean": float(np.mean(f["w"][START:-1])), **dm}


def main(data: Path = ROOT / "market_data" / "cross_asset") -> int:
    res, skipped = {}, {}
    for p in sorted(data.glob("*.csv.gz")):
        etf = p.name.split("_")[0]
        if etf == "HYG":
            continue
        d = pd.read_csv(p)
        v = rv.garman_klass_var(d["open"], d["high"], d["low"], d["close"])
        v = v[np.isfinite(v)]
        try:
            res[etf] = evaluate(v)
        except ValueError as e:
            skipped[etf] = str(e)
    cut = ALPHA / len(res)
    for r in res.values():
        r["better"] = bool(r["t"] < 0 and r["p"] <= cut)
        r["worse"] = bool(r["t"] > 0 and r["p"] <= cut)
    print(json.dumps({"tests": len(res), "bonferroni_p": cut, "skipped": skipped, "etfs": res}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
