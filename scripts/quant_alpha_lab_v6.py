"""알파 랩 v6 (M7-R1): 가설 2개(M1 신용→주식 선행지연, M2 분산·상관 급등 게이트 섹터 추세)를 사전 고정 모수로 한 번만 평가한다.
PAPER 연구 전용, 주문 경로 없음.

규약은 v5 와 같다: 결정 i → 체결 i+1 → 수익 i+2, 관문 비용 편도 15bps, 관문 validation_lab.gauntlet 그대로,
실제 비용(tiered etf_liquid)은 v5.extras 의 보고용 표. 주 변종 1 + 비교 2, 결과를 본 뒤 바꾸지 않는다.
verdict.json·validation_report 는 쓰지 않는다.

기존 기각과의 관계: H0031(S4)은 신용채 자체를 보유, H0034(S7)의 credit_only 는 HYG 단독 100일선이었다.
M1 은 국채 대비 상대(HYG/IEF) 추세다. 겹치는 면이 있어 자체 추세 대조군을 둔다.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import warnings
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore", category=RuntimeWarning)
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import quant_alpha_lab_v3 as v3  # noqa: E402
import quant_alpha_lab_v4 as v4  # noqa: E402
import quant_alpha_lab_v5 as v5  # noqa: E402

DEFAULT_OUT = ROOT / "data" / "research" / "alpha_lab_v6_result.json"
LABELS = ("M1", "M2")
N_NEW_VARIANTS = 3 * len(LABELS)
M1_ASSETS = ("SPY", "QQQ")
HOLDOUT_NOTE = "재사용됨: 마지막 25% 는 H0005~H0035 평가에서 이미 열람한 구간이다. 새 표본 밖 증거가 아니다."
LIMITATIONS = [
    "ETF 종가 신호를 다음 날 종가에 체결한다고 가정, 용량·시장충격 미반영",
    "홀드아웃 재사용: 같은 시장 데이터를 이전 랩에서 본 적이 있다",
    "M1 은 H0031·H0034(신용 필터)와 정보원이 겹친다",
    "섹터 ETF 9개만 사용해 상관·MST 추정의 단면이 작다",
]

HYPS = {
    "M1": v5._spec("신용→주식 선행지연",
                   "HYG/IEF 상대가격이 63일 평균 위일 때만 SPY·QQQ 를 반반 보유하고 아니면 현금이면 SPY·QQQ 대비 비용 후 위험조정 성과가 낫다",
                   "신용 위험선호가 주식보다 먼저 꺾인다(선행지연)", "directional", primary="credit_ma63",
                   grid="credit_ma126, own_trend_ma63"),
    "M2": v5._spec("분산·상관 급등 게이트 섹터 추세",
                   "200일선 위 섹터 ETF 를 연 10% 변동성 목표로 보유하되 평균상관 또는 단면분산이 과거 504일 80% 분위를 넘으면 노출을 절반으로 줄이면 비용 후 위험조정 성과가 낫다",
                   "동조화·분산 급등은 추세 붕괴와 변동성 확대에 선행", "directional", primary="corr_disp_gate",
                   grid="no_gate, mst_disp_gate"),
}


# ----------------------------------------------------------------------------- 신호(모두 과거만)

def _stepped(W: np.ndarray, ready: np.ndarray, step: int) -> np.ndarray:
    """step 일마다만 결정(그 밖은 NaN = 유지). 준비 전은 NaN."""
    out = np.full(W.shape, np.nan)
    i = np.flatnonzero(ready & (np.arange(len(W)) % step == 0))
    out[i] = W[i]
    return out


def m1_targets(px, hyg, ief, win: int = 63, own: bool = False, step: int = 5) -> np.ndarray:
    """px (T,2)=SPY,QQQ. own=True 는 대조군: 신용 대신 SPY 자체 추세."""
    px = np.asarray(px, float)
    s = pd.Series(px[:, 0] if own else np.asarray(hyg, float) / np.asarray(ief, float))
    ma = s.rolling(win, min_periods=win).mean()
    W = np.repeat(np.where(s > ma, 0.5, 0.0)[:, None], px.shape[1], axis=1)
    return _stepped(W, np.isfinite(ma.to_numpy()), step)


def mst_length(C: np.ndarray) -> float:
    """상관행렬의 최소신장트리 평균 간선 길이(d=sqrt(2(1-ρ)), Prim). 작을수록 동조화."""
    D = np.sqrt(np.maximum(2.0 * (1.0 - C), 0.0))
    best, todo, total = D[0].copy(), np.ones(len(D), bool), 0.0
    todo[0] = False
    for _ in range(len(D) - 1):
        j = int(np.flatnonzero(todo)[np.argmin(best[todo])])
        total += best[j]
        todo[j] = False
        best = np.minimum(best, D[j])
    return total / (len(D) - 1)


def dependence_stats(R, win: int = 63, disp_win: int = 21) -> tuple:
    """(평균상관, MST 평균길이, 단면분산 21일 평균). t 는 t 까지의 수익만 쓴다."""
    R = np.asarray(R, float)
    T, n = R.shape
    corr, mst = np.full(T, np.nan), np.full(T, np.nan)
    off = ~np.eye(n, dtype=bool)
    for t in range(win - 1, T):
        X = R[t - win + 1:t + 1]
        if not np.isfinite(X).all() or (X.std(axis=0) <= 0).any():
            continue
        C = np.corrcoef(X, rowvar=False)
        corr[t], mst[t] = C[off].mean(), mst_length(C)
    disp = pd.Series(np.std(R, axis=1)).rolling(disp_win, min_periods=disp_win).mean().to_numpy()
    return corr, mst, disp


def _extreme(x, q: float, win: int = 504, minp: int = 252) -> np.ndarray:
    """오늘 값이 어제까지의 rolling 분위 밖인가. q>0.5 면 위, 아니면 아래."""
    s = pd.Series(np.asarray(x, float))
    thr = s.rolling(win, min_periods=minp).quantile(q).shift(1)
    return (s > thr if q > 0.5 else s < thr).to_numpy()


def m2_targets(C, mode: str = "corr", tv: float = 0.10, step: int = 5) -> np.ndarray:
    """C (T,9)=섹터 종가. mode: corr | mst | none(게이트 없음)."""
    C = np.asarray(C, float)
    n = C.shape[1]
    R = v3.rets(C)
    ma = pd.DataFrame(C).rolling(200, min_periods=200).mean()
    base = np.where(C > ma.to_numpy(), 1.0 / n, 0.0)
    port = (pd.DataFrame(base).shift(1) * pd.DataFrame(R)).sum(axis=1, min_count=1)
    vol = port.rolling(63, min_periods=63).std().to_numpy() * np.sqrt(252)
    lev = np.where(vol > 0, np.minimum(tv / np.where(vol > 0, vol, np.nan), 1.0), 0.0)
    if mode != "none":
        corr, mst, disp = dependence_stats(R)
        link = _extreme(corr, 0.8) if mode == "corr" else _extreme(mst, 0.2)
        lev = np.where(link | _extreme(disp, 0.8), 0.5 * lev, lev)
    # 세 변종의 시작일을 맞춘다: 분위 이력(63+252일)이 생긴 뒤부터
    ready = np.isfinite(vol) & ma.notna().all(axis=1).to_numpy() & (np.arange(len(C)) >= 63 + 252)
    return _stepped(base * lev[:, None], ready, step)


# ----------------------------------------------------------------------------- 구성·평가

def build_m1(ctx):
    E = v5._etf(ctx, M1_ASSETS + ("HYG", "IEF"))
    if E is None:
        return "SPY·QQQ·HYG·IEF 자료 없음"

    def tg(Z, win=63, own=False):
        return m1_targets(Z[:, :2], Z[:, 2], Z[:, 3], win, own)
    W = {"credit_ma63": tg(E), "credit_ma126": tg(E, 126), "own_trend_ma63": tg(E, 63, True)}
    V = {k: v5._variant(w, v3.rets(E[:, :2]), ctx["rf"], list(M1_ASSETS), equity=2) for k, w in W.items()}
    return v5._bundle(V, v5._first(W["credit_ma63"]), ctx, tg, E)


def build_m2(ctx):
    E = v5._etf(ctx, v5.SECTORS9)
    if E is None:
        return "섹터 ETF 자료 없음"
    W = {n: m2_targets(E, m) for n, m in (("corr_disp_gate", "corr"), ("no_gate", "none"), ("mst_disp_gate", "mst"))}
    V = {k: v5._variant(w, v3.rets(E), ctx["rf"], list(v5.SECTORS9), equity=len(v5.SECTORS9)) for k, w in W.items()}
    st = v5._first(W["no_gate"])
    # 인과성 검사는 주 변종(게이트 포함) 신호로 한다
    return v5._bundle(V, st, ctx, m2_targets, E)


def code_sha256() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def register_all(record: bool, log=print) -> dict:
    if not record:
        return {k: k for k in HYPS}
    import alpha_factory as af
    common = {**v3.COMMON_SPEC, "code_sha256": code_sha256()}
    defs = {k: {**d, "spec": {**d["spec"], "kind": d["kind"]}} for k, d in HYPS.items()}
    return af.register_presets(defs, "scripts/quant_alpha_lab_v6.py", "human:quant_alpha_lab_v6", common, log)


def evaluate(out: Path, record: bool, holdout_dir: Path, loader=None, lister=None, log=print) -> dict:
    t0 = time.time()
    import experiments
    prior = int(experiments.summary()["tried"])
    n_trials = prior + N_NEW_VARIANTS
    ids = register_all(record, log)           # 자료를 읽기 전에 등록
    results, latest = {}, {}
    cfg = {"record": record, "lag_days": v5.LAG, "one_way_cost": v3.ONE_WAY, "prior_trials": prior,
           "n_new_variants": N_NEW_VARIANTS, "dsr_n_trials": n_trials, "code_sha256": code_sha256(), "ids": ids}
    why = ""
    if loader is None:
        loader, why = v3.default_loader()
    ctx = None
    if loader is not None:
        ctx, why = v4.build_ctx(loader, lister or v3.default_lister, 500, 50, log)
    if ctx is not None:
        ctx["n_trials"] = n_trials
        ief = v5._etf(ctx, ("IEF",))
        ctx["r6040"] = None if ief is None else 0.6 * ctx["spy_r"] + 0.4 * np.nan_to_num(v3.rets(ief[:, 0]))
        cfg.update({"dates": [str(ctx["cal"][0].date()), str(ctx["cal"][-1].date())], "n_days": ctx["T"]})
    builders = {"M1": build_m1, "M2": build_m2}
    saved = v4.HYPS, v4.HOLDOUT_NOTE
    v4.HYPS, v4.HOLDOUT_NOTE = HYPS, HOLDOUT_NOTE          # v4 의 평가 절차(관문)를 그대로 쓴다
    try:
        for label in LABELS:
            try:
                b = why if ctx is None else builders[label](ctx)
                r = (v4.skipped(label, ids[label], b) if isinstance(b, str)
                     else v4.run_hypothesis(label, ids[label], b, ctx, record, Path(holdout_dir), n_trials, log))
                if not r.get("skipped"):
                    v5.extras(r, b, ctx)
                    latest[label] = b["variants"][b["primary"]]["latest"]
                    for n, v in b["variants"].items():     # record 때 시행 수는 gauntlet 이 이미 셌다
                        experiments.log(f"alpha_v6:{ids[label]}:{n}", 0 if record else 1, [],
                                        f"{label} {'주' if n == b['primary'] else '비교'} Sharpe {v3.perf(v3.vnet(v)[b['start']:])['sharpe']:.2f}")
                results[label] = r
            except Exception as e:      # noqa: BLE001  한 가설 오류로 전체를 멈추지 않는다(사유 기록)
                results[label] = v4.skipped(label, ids[label], f"실행 오류: {type(e).__name__}: {e}")
            if results[label].get("skipped"):
                log(f"{label} 건너뜀: {results[label]['reason']}")
    finally:
        v4.HYPS, v4.HOLDOUT_NOTE = saved
    res = {"schema_version": 6, "ts": datetime.now().isoformat(timespec="seconds"), "limitations": LIMITATIONS,
           "holdout_reused": True, "holdout_note": HOLDOUT_NOTE, "config": cfg, "hypotheses": results,
           "latest_weights": latest, "experiments_summary": experiments.summary(), "runtime_sec": round(time.time() - t0, 1)}
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1, default=v3._jsonable), encoding="utf-8")
    return res


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--no-record", action="store_true", help="장부에 가설을 등록하지 않는다(홀드아웃은 임시 폴더 권장)")
    ap.add_argument("--holdout-dir", type=Path, default=ROOT / "data" / "research")
    a = ap.parse_args(argv)
    res = evaluate(a.out, not a.no_record, a.holdout_dir)
    for k, h in res["hypotheses"].items():
        print(k, h["hid"], h.get("reason") if h["skipped"] else h["gauntlet"])


if __name__ == "__main__":
    main()
