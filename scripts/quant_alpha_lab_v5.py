"""알파 랩 v5: 슬리브 S1~S8(장부 id H0028~)을 사전 고정 모수로 한 번만 평가한다. PAPER 연구 전용, 주문 경로 없음.

규약(v3·v4 와 같음): 결정 i → 체결 i+1 → 수익 i+2. 관문 비용은 v4 와 같음(주식·ETF 편도 15bps, 선물 2bp+롤, 대차·조달).
관문은 validation_lab.gauntlet 그대로(v4 와 동일 문턱). 슬리브당 주 변종 1 + 비교 2, 결과를 본 뒤 바꾸지 않는다.
홀드아웃(마지막 25%)은 이전 랩에서 이미 본 구간이다(재사용).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import tempfile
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
from quant_core import alpha_ml_core as aml  # noqa: E402
from quant_core import cost_models as cm  # noqa: E402
from quant_core import dependence_copula as dc  # noqa: E402
from quant_core import futures_hygiene as fh  # noqa: E402
from quant_core import jump_and_vol as jv  # noqa: E402
from quant_core import validation_lab as vl  # noqa: E402

LAG = v3.LAG
DEFAULT_OUT = ROOT / "data" / "research" / "alpha_lab_v5_result.json"
REPORT = ROOT / "docs" / "quant_research" / "validation_report_v5.md"
VERDICT = ROOT / "docs" / "quant_research" / "verdict.json"
LABELS = ("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8")
N_NEW_VARIANTS = 3 * len(LABELS)
S3_ASSETS = v3.CME_TSMOM
S4_ASSETS = ("IEF", "TLT", "LQD", "HYG", "SHY")
SECTORS9 = ("XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY")
HOLDOUT_NOTE = "재사용됨: 마지막 25% 는 H0005~H0027 평가에서 이미 열람한 구간이다. 새 표본 밖 증거가 아니다."
LIMITATIONS = [
    "종목 유니버스는 지금 상장·편입된 목록이다: 생존·편입 편향(haircut -100/-200/-300bps 는 근사일 뿐)",
    "S1 의 Garleanu-Pedersen 은 목표 포트폴리오로의 부분 조정 근사이며 비용행렬 최적해가 아니다",
    "S2 는 VIX 선물·옵션 자료가 없어 SPY 노출 타이밍 대용이다(실제 변동성 프리미엄 매도 수익이 아니다)",
    "선물은 Yahoo 연속물이며 롤 정리는 달력 근사 + ETF 대용 치환이다",
    "종가 신호를 다음 날 종가에 체결한다고 가정, 용량·시장충격 미반영",
    "사전 모수를 정하는 동안 같은 시장 데이터를 이전 랩에서 본 적이 있다. 홀드아웃 재사용",
]


def _spec(name, statement, mechanism, kind, **spec):
    return {"name": name, "statement": statement, "mechanism": mechanism, "kind": kind, "spec": spec}


HYPS = {
    "S1": _spec("GP 부분조정 ML 순위", "유동 대형주 가격·거래량 6특징 워크포워드 릿지(정제+엠바고) 상위 20% 를 5일마다 25%씩 목표로 조정하고 SPY 베타를 헤지하면 T-bill 대비 비용 후 초과수익이 있다",
                "횡단면 예측 + 거래비용을 고려한 부분 조정", "neutral", primary="gp25_hedged", grid="gp100_hedged, gp25_longonly"),
    "S2": _spec("VRP·VIX 기간구조 캐리", "VIX 가 21일 실현변동성보다 높고 VIX<VIX3M 인 날에만 SPY 를 연 10% 변동성 목표(상한 1.5배)로 보유하면 SPY 대비 비용 후 위험조정 성과가 낫다",
                "변동성 위험 프리미엄 + 기간구조", "directional", primary="vrp_term", grid="vrp_only, term_only"),
    "S3": _spec("롤 정리 다자산 추세", "롤 왜곡을 정리한 CME 8계약의 21·63·126·252일 추세 부호를 변동성 역수로 연 10% 운용하면 T-bill 대비 비용 후 초과수익이 있다",
                "시계열 모멘텀", "neutral", primary="multi_ls", grid="multi_longflat, m252_ls"),
    "S4": _spec("거시 곡선·신용 캐리", "TNX-IRX 가 양이면 장기채, VIX<VIX3M 이고 추세가 양이면 신용채를 변동성 역수 연 8% 로 보유하면 T-bill 대비 비용 후 초과수익이 있다",
                "기간·신용 위험 프리미엄", "neutral", primary="curve_credit", grid="static_invvol, curve_only"),
    "S5": _spec("잔차 모멘텀 + 저변동", "시장 베타를 뺀 12-1 잔차 모멘텀과 저변동 합성 상하위 20% 를 월 1회 롱숏하고 베타 헤지하면 T-bill 대비 비용 후 초과수익이 있다",
                "잔차 모멘텀·저변동 이상현상", "neutral", primary="resmom_lowvol", grid="resmom_only, combo_longonly_hedged"),
    "S6": _spec("오버나이트·장중 반전", "최근 5일 장중 수익이 낮은 종목을 사고 높은 종목을 파는 주간 롱숏은 T-bill 대비 비용 후 초과수익이 있다",
                "유동성 공급 보상(단기 반전)", "neutral", primary="intraday_rev", grid="overnight_rev, total_rev"),
    "S7": _spec("점프·코퓰라 꼬리 방패", "하방 점프(-4σ)·섹터 하방 꼬리의존 급등·HYG 100일선 이탈 때 SPY 노출을 줄이면 SPY 대비 비용 후 위험조정 성과가 낫다",
                "점프 군집·전염 회피", "directional", primary="jump_tail_credit", grid="jump_only, credit_only"),
    "S8": _spec("인과 역변동성 메타", "S1~S7 주 변종을 63일 역변동성으로 섞고 Grossman-Zhou 식 낙폭 쿠션(한도 10%)을 적용하면 SPY·QQQ·60/40 대비 비용 후 위험조정 성과가 낫다",
                "분산 + 낙폭 통제", "mixed", primary="invvol_gz", grid="invvol_nogz, equal_gz"),
}


# ----------------------------------------------------------------------------- 신호(모두 t 까지의 자료만)

def _xrank(a: np.ndarray) -> np.ndarray:
    out = np.zeros(len(a))
    ok = np.isfinite(a)
    if ok.sum() > 1:
        out[np.flatnonzero(ok)[np.argsort(a[ok], kind="stable")]] = np.linspace(-0.5, 0.5, int(ok.sum()))
    return out


def _universe(C, V, n_top):
    """63일 평균 거래대금 상위 n_top, 253일 이력 보유(인과). 날짜 i → 열 번호."""
    D = pd.DataFrame(C * V).rolling(63, min_periods=40).mean().to_numpy()
    def pick(i):
        ok = np.flatnonzero(np.isfinite(D[i]) & np.isfinite(C[i]) & np.isfinite(C[i - 252]))
        return ok[np.argsort(-D[i, ok], kind="stable")][:n_top]
    return pick


def _beta(R, mr, win: int = 252):
    X, m = pd.DataFrame(R), pd.Series(mr)
    mx = m.rolling(win, min_periods=126).mean()
    cov = X.mul(m, axis=0).rolling(win, min_periods=126).mean() - X.rolling(win, min_periods=126).mean().mul(mx, axis=0)
    return cov.div((m * m).rolling(win, min_periods=126).mean() - mx * mx, axis=0).to_numpy()


def s1_scores(C, O, V, n_top: int = 500, step: int = 5, horizon: int = 21, embargo: int = 5) -> np.ndarray:
    """워크포워드 릿지 점수. 학습 표본 j 는 라벨 끝(j+1+horizon)+embargo <= i 인 것만(정제)."""
    C, O, V = (np.asarray(x, float) for x in (C, O, V))
    T, M = C.shape
    pc = pd.DataFrame(C)
    pv = pd.DataFrame(V)
    prev = pc.shift(1)
    F = [(pc.shift(21) / pc.shift(252) - 1), pc / pc.shift(5) - 1,
         pc.pct_change(fill_method=None).rolling(63, min_periods=40).std(),
         (pd.DataFrame(O) / prev - 1).rolling(21, min_periods=15).mean(),
         pv.rolling(21, min_periods=15).mean() / pv.rolling(252, min_periods=126).mean(),
         pc / pc.rolling(252, min_periods=126).max()]
    F = [f.to_numpy() for f in F]
    pick = _universe(C, V, n_top)
    S = np.full((T, M), np.nan)
    hist, coef, last_fit = [], None, -10**9
    for i in range(252, T, step):
        u = pick(i)
        if len(u) < 10:
            continue
        X = np.column_stack([_xrank(f[i, u]) for f in F])
        hist.append((i, u, X))
        if i - last_fit >= 63:
            tr = [(j, uu, x) for j, uu, x in hist if j + 1 + horizon + embargo <= i and j >= i - 756]
            if sum(len(uu) for _, uu, _ in tr) >= 500:
                Xt = np.vstack([x for _, _, x in tr])
                y = np.concatenate([_xrank(C[j + 1 + horizon, uu] / C[j + 1, uu] - 1) for j, uu, _ in tr])
                coef, last_fit = aml.fit_ridge(Xt, y, np.ones(len(y)), 1e-2), i
        if coef is not None:
            S[i, u] = coef[0] + X @ coef[1:]
    return S


def _book(w, beta_i, hedge):
    """종목 비중 + SPY 헤지 열."""
    b = np.where(np.isfinite(beta_i), beta_i, 1.0)
    return np.append(w, -float(w @ b) if hedge else 0.0)


def s1_targets(S, R, mr, kappa: float = 0.25, hedge: bool = True, beta=None) -> np.ndarray:
    T, M = S.shape
    beta = _beta(R, mr) if beta is None else beta
    W = np.full((T, M + 1), np.nan)
    cur = np.zeros(M)
    for i in range(T):
        ok = np.flatnonzero(np.isfinite(S[i]))
        if len(ok) < 10:
            continue
        k = max(2, int(round(0.2 * len(ok))))
        aim = np.zeros(M)
        aim[ok[np.argsort(-S[i, ok], kind="stable")][:k]] = 1.0 / k
        cur = cur + kappa * (aim - cur)
        cur[cur < 1e-4] = 0.0
        W[i] = _book(cur, beta[i], hedge)
    return W


def _ls(score, u, M, long_only):
    k = max(2, int(round(0.2 * len(u))))
    o = u[np.argsort(score, kind="stable")]
    w = np.zeros(M)
    if long_only:
        w[o[-k:]] = 1.0 / k
    else:
        w[o[-k:]], w[o[:k]] = 0.5 / k, -0.5 / k
    return w


def s5_targets(C, V, mkt, n_top: int = 500, use_lowvol: bool = True, long_only: bool = False) -> np.ndarray:
    C, V, mkt = (np.asarray(x, float) for x in (C, V, mkt))
    T, M = C.shape
    R, mr = v3.rets(C), np.nan_to_num(v3.rets(mkt))
    beta, pick = _beta(R, mr), _universe(C, V, n_top)
    W = np.full((T, M + 1), np.nan)
    for i in range(273, T, 21):
        u = pick(i)
        u = u[np.isfinite(beta[i, u])]
        if len(u) < 10:
            continue
        e = R[i - 251: i + 1][:, u] - np.outer(mr[i - 251: i + 1], beta[i, u])
        e = np.where(np.isfinite(e), e, 0.0)
        mom = e[:-21].sum(axis=0) / np.maximum(e[:-21].std(axis=0), 1e-6)
        score = _xrank(mom)
        if use_lowvol:
            score = score - _xrank(np.nanstd(R[i - 62: i + 1][:, u], axis=0))
        W[i] = _book(_ls(score, u, M, long_only), beta[i], True)
    return W


def s6_targets(C, O, V, mkt, n_top: int = 500, mode: str = "intraday") -> np.ndarray:
    C, O, V, mkt = (np.asarray(x, float) for x in (C, O, V, mkt))
    T, M = C.shape
    prev = pd.DataFrame(C).shift(1).to_numpy()
    part = {"intraday": C / O - 1, "overnight": O / prev - 1, "total": C / prev - 1}[mode]
    P = pd.DataFrame(part).rolling(5, min_periods=4).sum().to_numpy()
    R, mr = v3.rets(C), np.nan_to_num(v3.rets(mkt))
    beta, pick = _beta(R, mr), _universe(C, V, n_top)
    W = np.full((T, M + 1), np.nan)
    for i in range(253, T, 5):
        u = pick(i)
        u = u[np.isfinite(P[i, u])]
        if len(u) < 10:
            continue
        W[i] = _book(_ls(-P[i, u], u, M, False), beta[i], True)
    return W


def s2_targets(spy, vix, vix3m, mode: str = "both", tv: float = 0.10) -> np.ndarray:
    r = v3.rets(np.asarray(spy, float))
    rv = pd.Series(r).rolling(21, min_periods=21).std().to_numpy() * math.sqrt(252)
    vix, v3m = np.asarray(vix, float), np.asarray(vix3m, float)
    vrp, term = vix / 100.0 > rv, vix < v3m
    on = {"both": vrp & term, "vrp": vrp, "term": term}[mode]
    W = np.full((len(r), 1), np.nan)
    ok = np.isfinite(rv) & np.isfinite(vix) & np.isfinite(v3m) & (rv > 1e-6)
    e = np.where(on, np.minimum(tv / rv, 1.5), 0.0)
    W[ok, 0] = np.round(e[ok] * 10) / 10          # 0.1 단위(잦은 미세 거래 방지)
    return W


def s3_targets(C, horizons=(21, 63, 126, 252), long_flat: bool = False, tv: float = 0.10, step: int = 5) -> np.ndarray:
    C = np.asarray(C, float)
    T, M = C.shape
    vol = v3.ann_vol(C, 63)
    W = np.full((T, M), np.nan)
    for i in range(max(horizons), T, step):
        s = np.mean([np.sign(C[i] / C[i - h] - 1.0) for h in horizons], axis=0)
        if long_flat:
            s = np.maximum(s, 0.0)
        ok = np.isfinite(s) & np.isfinite(vol[i]) & (vol[i] > 1e-6)
        w = np.zeros(M)
        if ok.any():
            w[ok] = s[ok] * (tv / math.sqrt(ok.sum())) / vol[i, ok]
            w *= min(1.0, 2.0 / max(np.abs(w).sum(), 1e-12))
        W[i] = w
    return W


def s4_targets(C, tnx, irx, vix, vix3m, mode: str = "curve_credit", tv: float = 0.08, step: int = 21) -> np.ndarray:
    """C 열 = S4_ASSETS(IEF TLT LQD HYG SHY)."""
    C = np.asarray(C, float)
    T, M = C.shape
    vol = v3.ann_vol(C, 63)
    curve = np.asarray(tnx, float) - np.asarray(irx, float) > 0
    calm = np.asarray(vix, float) < np.asarray(vix3m, float)
    W = np.full((T, M), np.nan)
    for i in range(252, T, step):
        ok = np.isfinite(C[i]) & np.isfinite(vol[i]) & (vol[i] > 1e-6)
        on = ok.copy()
        if mode != "static":
            on[:2] &= curve[i]                                   # 장기채: 곡선 우상향
            credit = calm[i] if mode == "curve_credit" else False
            on[2:4] &= credit & (C[i, 2:4] > C[i - 126, 2:4])    # 신용: 평온 + 6개월 추세
            on[4] &= not on[:4].any()                            # 아무것도 없으면 단기채
        w = np.zeros(M)
        if on.any():
            inv = np.where(on, 1.0 / np.where(ok, vol[i], 1.0), 0.0)
            w = inv / inv.sum()
            pv = float(np.sqrt(np.sum((w[on] * vol[i, on]) ** 2)))  # 상관 0 근사
            w *= min(1.5, tv / max(pv, 1e-6))
        W[i] = w
    return W


def jump_recent(r, k: float = 4.0, win: int = 60, hold: int = 5) -> np.ndarray:
    """직전 win 일 바이파워 σ(오늘 제외)의 k 배를 넘는 하락이 최근 hold 일 안에 있었나."""
    r = np.nan_to_num(np.asarray(r, float))
    a = pd.Series(np.abs(r))
    sig = np.sqrt((math.pi / 2) * (a * a.shift(1)).rolling(win, min_periods=20).mean()).shift(1).to_numpy()
    down = np.isfinite(sig) & (r < -k * sig)
    return pd.Series(down.astype(float)).rolling(hold, min_periods=1).max().to_numpy() > 0


def s7_targets(spy, hyg, sec, mode: str = "all") -> np.ndarray:
    r = np.nan_to_num(v3.rets(np.asarray(spy, float)))
    T = len(r)
    hyg = pd.Series(np.asarray(hyg, float))
    jump = jump_recent(r)
    credit = (hyg < hyg.rolling(100, min_periods=100).mean()).to_numpy()
    S = v3.rets(np.asarray(sec, float))
    lam = np.column_stack([dc.rolling_lower_tail(S[:, j], r, 126, 0.10) for j in range(S.shape[1])])
    lam = pd.DataFrame(lam).mean(axis=1)
    tail = (lam > lam.rolling(504, min_periods=126).quantile(0.8)).to_numpy()
    e = {"all": 1.0 - 0.5 * jump - 0.25 * tail - 0.25 * credit, "jump": 1.0 - 0.5 * jump, "credit": 1.0 - 0.5 * credit}[mode]
    W = np.full((T, 1), np.nan)
    W[252:, 0] = e[252:]
    return W


def meta_weights(R, Rp, rf, use_gz: bool = True, equal: bool = False, dd_max: float = 0.10, step: int = 5) -> np.ndarray:
    """R: 슬리브 순수익(T,K, 시작 전 NaN) → 역변동성 추정, Rp: 쿠션용 자산곡선 수익. 결정 i 는 수익 i+2 부터.
    Grossman-Zhou 식: 노출 = (자산 - (1-한도)·고점)/(한도·고점), 고점은 252일(바닥 0.1: 회복 가능하게)."""
    R, Rp = np.asarray(R, float), np.asarray(Rp, float)
    T, K = R.shape
    rf = np.nan_to_num(np.asarray(rf, float))
    fin = pd.DataFrame(R)
    vol = fin.rolling(63, min_periods=63).std().to_numpy()
    seen = np.cumsum(np.isfinite(R), axis=0)
    W = np.full((T, K), np.nan)
    wealth = np.ones(T)
    base = np.zeros(K)
    for t in range(T):
        held = W[t - LAG - 1] if t > LAG else None
        pr = rf[t]
        if held is not None and np.isfinite(held).all():
            pr = float(held @ np.nan_to_num(Rp[t])) + (1.0 - held.sum()) * rf[t]
        wealth[t] = (wealth[t - 1] if t else 1.0) * (1.0 + pr)
        if t % step == 0:
            ok = (seen[t] >= 126) & np.isfinite(vol[t]) & (vol[t] > 1e-6)
            base = np.zeros(K)
            if ok.any():
                inv = np.where(ok, 1.0 if equal else 1.0 / np.where(ok, vol[t], 1.0), 0.0)
                base = inv / inv.sum()
        ex = 1.0
        if use_gz:
            peak = wealth[max(0, t - 251): t + 1].max()
            ex = float(np.clip((wealth[t] - (1 - dd_max) * peak) / (dd_max * peak), 0.1, 1.0))
            ex = math.floor(ex * 20 + 1e-9) / 20
        W[t] = base * ex
    return W


# ----------------------------------------------------------------------------- 슬리브 구성

def _held(W) -> np.ndarray:
    """결정 비중 → 체결 후 보유 근사(LAG+1 일 지연)."""
    H = pd.DataFrame(np.asarray(W, float)).ffill().fillna(0.0).to_numpy()
    out = np.zeros_like(H)
    out[LAG + 1:] = H[:-(LAG + 1)]
    return out


def _variant(W, R, rf, names, funded=None, rolls=None, equity=0):
    funded = np.ones(len(names), bool) if funded is None else funded
    v = v4._add_cost(v3.simulate(W, R, rf, funded, rolls), v4.lever_cost(W, funded))
    v["long_eq"] = np.maximum(_held(W)[:, :equity], 0.0).sum(axis=1) if equity else np.zeros(len(R))
    last = pd.DataFrame(W).ffill().iloc[-1].fillna(0.0).to_numpy()
    v["latest"] = {n: round(float(x), 5) for n, x in zip(names, last) if abs(x) > 1e-4}
    return v


def _bundle(V, st, ctx, fn, look_x, info=None):
    if st is None:
        return "이력 부족"
    primary = next(iter(V))
    return {"variants": V, "primary": primary, "start": max(int(st), ctx["min_start"]), "signal_fn": fn,
            "look_x": look_x, "info": info or {}}


def _first(W) -> int | None:
    W = np.nan_to_num(np.asarray(W, float))
    idx = np.flatnonzero(np.abs(W).sum(axis=1) > 0)
    return None if len(idx) == 0 else int(idx[0]) + 1 + LAG


def _equity(ctx):
    if "eq" not in ctx:
        names = sorted({v3.canonical(n) for k in ("nyse_daily", "daily") for n in ctx["lister"](k)} - v3.known_etfs())
        if len(names) < ctx["min_names"]:
            ctx["eq"] = f"종목 목록 부족({len(names)})"
        else:
            P, why = v3.load_equity_panel(names, ctx["cal"], ctx["loader"], ctx["top"], ctx["min_names"], ctx["log"])
            ctx["eq"] = why if P is None else P
    return ctx["eq"]


def build_equity(label, ctx):
    P = _equity(ctx)
    if isinstance(P, str):
        return P
    C, O, V = (P[x].to_numpy(float) for x in ("close", "open", "volume"))
    spy, top = ctx["spy_close"], ctx["top"]
    M = C.shape[1]
    names = list(P["close"].columns) + ["SPY"]
    mr = ctx["spy_r"]
    R = np.column_stack([np.nan_to_num(v3.rets(C)), mr])
    k = min(60, M)
    X = np.column_stack([C[-1000:, :k], O[-1000:, :k], V[-1000:, :k], spy[-1000:]])

    def cut(Z):
        return Z[:, :k], Z[:, k:2 * k], Z[:, 2 * k:3 * k], Z[:, -1]
    if label == "S1":
        S = s1_scores(C, O, V, top)
        beta = _beta(R[:, :M], mr)
        W = {n: s1_targets(S, R[:, :M], mr, kp, hg, beta) for n, kp, hg in
             (("gp25_hedged", 0.25, True), ("gp100_hedged", 1.0, True), ("gp25_longonly", 0.25, False))}

        def fn(Z):
            c, o, v, m = cut(Z)
            return s1_targets(s1_scores(c, o, v, 30), v3.rets(c), np.nan_to_num(v3.rets(m)))
    elif label == "S5":
        W = {"resmom_lowvol": s5_targets(C, V, spy, top), "resmom_only": s5_targets(C, V, spy, top, use_lowvol=False),
             "combo_longonly_hedged": s5_targets(C, V, spy, top, long_only=True)}

        def fn(Z):
            c, _, v, m = cut(Z)
            return s5_targets(c, v, m, 30)
    else:
        W = {n: s6_targets(C, O, V, spy, top, mode) for n, mode in
             (("intraday_rev", "intraday"), ("overnight_rev", "overnight"), ("total_rev", "total"))}

        def fn(Z):
            c, o, v, m = cut(Z)
            return s6_targets(c, o, v, m, 30)
    var = {n: _variant(w, R, ctx["rf"], names, equity=M) for n, w in W.items()}
    return _bundle(var, _first(W[next(iter(W))]), ctx, fn, X,
                   {"n_candidates": M, "universe_top": top, "lookahead_panel": f"후보 앞 {k}종목·최근 1000일"})


def _etf(ctx, names):
    df, missing = v3.close_panel(list(names), v3.ETF_KINDS, ctx["cal"], ctx["loader"])
    return None if missing else df.to_numpy(float)


def build_s2(ctx):
    if ctx["vix"] is None or ctx["vix3m"] is None:
        return "VIX·VIX3M 자료 없음"
    X = np.column_stack([ctx["spy_close"], ctx["vix"], ctx["vix3m"]])
    R = ctx["spy_r"][:, None]
    W = {n: s2_targets(X[:, 0], X[:, 1], X[:, 2], m) for n, m in (("vrp_term", "both"), ("vrp_only", "vrp"), ("term_only", "term"))}
    V = {n: _variant(w, R, ctx["rf"], ["SPY"]) for n, w in W.items()}
    return _bundle(V, _first(W["vrp_term"]), ctx, lambda Z: s2_targets(Z[:, 0], Z[:, 1], Z[:, 2]), X)


def build_s3(ctx):
    cols, names, flagged = [], [], {}
    for root in S3_ASSETS:
        px, _ = v3.close_panel([fh.PROXY[root]], v3.ETF_KINDS, ctx["cal"], ctx["loader"])
        if root not in ctx["fut"] or px.empty or px.shape[1] == 0:
            continue
        view = fh.clean_returns(root, ctx["fut"][root], px.iloc[:, 0])
        ok = view["clean"].abs() < 0.5                                        # 음수 유가 등 가격비 붕괴
        r = view["clean"].where(ok, view["proxy"])
        cash = pd.Series(np.asarray(ctx["rf"], float), index=ctx["cal"]).reindex(r.index).fillna(0.0)
        r = r.where(ok & ~view["flagged"], r - cash)                          # 대용 ETF 는 총수익: simulate 가 rf 를 다시 더한다
        first = ctx["fut"][root].first_valid_index()
        cols.append((100 * (1 + r.fillna(0.0)).cumprod()).where(r.index >= first).to_numpy(float))
        names.append(root)
        flagged[root] = int(view["flagged"].sum())
    if len(names) < 4:
        return f"선물·대용 ETF 부족({names})"
    C = np.column_stack(cols)
    funded = np.zeros(len(names), bool)
    rolls = np.array([v3.ROLLS_PER_YEAR.get(n, v3.ROLLS_PER_YEAR["default"]) for n in names])
    W = {"multi_ls": s3_targets(C), "multi_longflat": s3_targets(C, long_flat=True), "m252_ls": s3_targets(C, horizons=(252,))}
    V = {n: _variant(w, v3.rets(C), ctx["rf"], names, funded, rolls) for n, w in W.items()}
    return _bundle(V, _first(W["multi_ls"]), ctx, s3_targets, C, {"assets": names, "roll_days_replaced": flagged})


def build_s4(ctx):
    C = _etf(ctx, S4_ASSETS)
    if C is None or any(ctx[k] is None for k in ("tnx", "vix", "vix3m")):
        return "S4 자산·TNX·VIX 자료 없음"
    X = np.column_stack([C, ctx["tnx"], ctx["irx_c"], ctx["vix"], ctx["vix3m"]])
    n = len(S4_ASSETS)

    def tg(Z, mode="curve_credit"):
        return s4_targets(Z[:, :n], Z[:, n], Z[:, n + 1], Z[:, n + 2], Z[:, n + 3], mode)
    W = {"curve_credit": tg(X), "static_invvol": tg(X, "static"), "curve_only": tg(X, "curve")}
    V = {k: _variant(w, v3.rets(C), ctx["rf"], list(S4_ASSETS)) for k, w in W.items()}
    return _bundle(V, _first(W["curve_credit"]), ctx, tg, X)


def build_s7(ctx):
    E = _etf(ctx, ("HYG",) + SECTORS9)
    if E is None:
        return "HYG·섹터 ETF 자료 없음"
    X = np.column_stack([ctx["spy_close"], E])

    def tg(Z, mode="all"):
        return s7_targets(Z[:, 0], Z[:, 1], Z[:, 2:], mode)
    W = {"jump_tail_credit": tg(X), "jump_only": tg(X, "jump"), "credit_only": tg(X, "credit")}
    V = {k: _variant(w, ctx["spy_r"][:, None], ctx["rf"], ["SPY"]) for k, w in W.items()}
    return _bundle(V, _first(W["jump_tail_credit"]), ctx, tg, X)


def build_s8(ctx, comps: dict):
    if len(comps) < 2:
        return f"구성 슬리브 부족({list(comps)})"
    ids = list(comps)
    T = ctx["T"]
    G, N, Cst, Turn, Short, Gexp, LongEq = (np.zeros((T, len(ids))) for _ in range(7))
    for j, k in enumerate(ids):
        v, st = comps[k]["v"], comps[k]["start"]
        G[:, j], N[:, j], Cst[:, j] = v["gross"], v3.vnet(v), v["cost"]
        Turn[:, j], Short[:, j], Gexp[:, j], LongEq[:, j] = v["turn"], v["short"], v["gexp"], v["long_eq"]
        N[:st, j] = G[:st, j] = np.nan
    W = {"invvol_gz": meta_weights(N, N, ctx["rf"]), "invvol_nogz": meta_weights(N, N, ctx["rf"], use_gz=False),
         "equal_gz": meta_weights(N, N, ctx["rf"], equal=True)}
    V = {}
    for name, w in W.items():
        s = v3.sim_book(np.nan_to_num(G), v3.to_schedule(w), ctx["rf"])
        H = _held(w)
        V[name] = {"gross": s["gross"], "cost": s["turn_s"] * v3.ONE_WAY + (H * Cst).sum(1),
                   "turn": s["turn_s"] + (H * Turn).sum(1), "short": (H * Short).sum(1), "gexp": (H * Gexp).sum(1),
                   "long_eq": (H * LongEq).sum(1), "latest": {}}
        for j, k in enumerate(ids):
            for sym, x in comps[k]["v"]["latest"].items():
                V[name]["latest"][sym] = round(V[name]["latest"].get(sym, 0.0) + float(w[-1, j]) * x, 5)
    st = sorted(c["start"] for c in comps.values())[1] + 126
    look = np.nan_to_num(N, nan=np.nan)[-1500:]
    return _bundle(V, st, ctx, lambda Z: meta_weights(Z, Z, np.zeros(len(Z))), look, {"sleeves": ids})


# ----------------------------------------------------------------------------- 평가

def extras(h: dict, b: dict, ctx: dict) -> None:
    """이중 비용표·생존편향 haircut·DSR(원/유효)·60/40 비교(보고용, 관문 불변)."""
    start = b["start"]
    ev = slice(start, ctx["T"])
    n_dev, names = h["n_dev_days"], h["variants"]
    v = b["variants"][h["primary"]]
    g, cost, turn, lq = (np.asarray(v[k], float)[ev] for k in ("gross", "cost", "turn", "long_eq"))
    rf = ctx["rf"][ev]
    netm = np.column_stack([v3.vnet(b["variants"][n])[ev] for n in names])
    net = netm[:, names.index(h["primary"])]
    base_cost = np.maximum(turn * v3.ONE_WAY, 0.0)
    carry = np.maximum(cost - base_cost, 0.0)          # 대차·조달(선물 주력은 회전 비용이 더 작아 0)
    tier = "sp500_large" if h["label"] in ("S1", "S5", "S6") else "etf_liquid"
    tab = cm.dual_cost_table(g, turn, tier, extra_cost=carry)
    h["cost_tables"] = {"tiered": {str(m): {**v3.perf(g - m * (turn * cm.TIER_HALF_SPREAD_BPS[tier] / 1e4 + carry)),
                                            "one_way_bps": r["one_way_bps"]} for m, r in tab["realistic"].items()},
                        "harsh": {str(m): v3.perf(g - m * (turn * cm.HARSH_ONE_WAY_BPS / 1e4 + carry)) for m in cm.HARSH_MULTS},
                        "tier": tier}
    h["survivorship_haircut"] = {str(x): v3.perf(cm.survivorship_haircut(net, lq, x)) for x in cm.SURVIVORSHIP_BPS}
    dev = netm[:n_dev] - rf[:n_dev, None]
    k = names.index(h["primary"])
    h["dsr"] = {"raw": vl.deflated_sharpe(dev[:, k], h["gauntlet"]["n_trials"] or ctx["n_trials"]),
                "effective": vl.dsr_effective(dev[:, k], dev), "n_eff": vl.effective_trials(dev),
                "note": "effective 는 이 슬리브 3변종 상관만 반영(관대). 관문은 raw"}
    if ctx.get("r6040") is not None:
        b6 = ctx["r6040"][ev]
        h["vs_6040"] = {"perf": v3.perf(b6), "spa_p_dev": vl.hansen_spa(netm[:n_dev], 300, 10, 0,
                        benchmark_returns=b6[:n_dev])["p_value"]}


def code_sha256() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def register_all(record: bool, log=print) -> dict:
    if not record:
        return {k: k for k in HYPS}
    import alpha_factory as af
    common = {**v3.COMMON_SPEC, "code_sha256": code_sha256()}
    defs = {k: {**d, "spec": {**d["spec"], "kind": d["kind"]}} for k, d in HYPS.items()}
    return af.register_presets(defs, "scripts/quant_alpha_lab_v5.py", "human:quant_alpha_lab_v5", common, log)


def latest_weights(path=DEFAULT_OUT) -> dict:
    """결과 파일의 슬리브별 최신 목표비중(참고용, 주문 경로 없음). 없거나 깨지면 {}."""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))["latest_weights"]
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def evaluate(out: Path, record: bool, holdout_dir: Path, loader=None, lister=None, top: int = 500, min_names: int = 50,
             log=print) -> dict:
    t0 = time.time()
    import experiments
    prior = int(experiments.summary()["tried"])
    n_trials = prior + N_NEW_VARIANTS
    ids = register_all(record, log)
    results, latest, comps = {}, {}, {}
    cfg = {"record": record, "lag_days": LAG, "one_way_cost": v3.ONE_WAY, "futures_one_way_cost": v3.FUT_ONE_WAY,
           "top": top, "prior_trials": prior, "n_new_variants": N_NEW_VARIANTS, "dsr_n_trials": n_trials,
           "code_sha256": code_sha256(), "ids": ids}

    def finish() -> dict:
        res = {"schema_version": 5, "ts": datetime.now().isoformat(timespec="seconds"), "limitations": LIMITATIONS,
               "holdout_reused": True, "holdout_note": HOLDOUT_NOTE, "config": cfg, "hypotheses": results,
               "latest_weights": latest, "experiments_summary": experiments.summary(), "runtime_sec": round(time.time() - t0, 1)}
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1, default=v3._jsonable), encoding="utf-8")
        return res

    why = ""
    if loader is None:
        loader, why = v3.default_loader()
    ctx = None
    if loader is not None:
        ctx, why = v4.build_ctx(loader, lister or v3.default_lister, top, min_names, log)
    if ctx is None:
        for k in HYPS:
            results[k] = v4.skipped(k, ids[k], why)
        return finish()
    ctx["n_trials"] = n_trials
    ief = _etf(ctx, ("IEF",))
    ctx["r6040"] = None if ief is None else 0.6 * ctx["spy_r"] + 0.4 * np.nan_to_num(v3.rets(ief[:, 0]))
    cfg.update({"dates": [str(ctx["cal"][0].date()), str(ctx["cal"][-1].date())], "n_days": ctx["T"]})
    builders = {"S1": lambda: build_equity("S1", ctx), "S2": lambda: build_s2(ctx), "S3": lambda: build_s3(ctx),
                "S4": lambda: build_s4(ctx), "S5": lambda: build_equity("S5", ctx), "S6": lambda: build_equity("S6", ctx),
                "S7": lambda: build_s7(ctx), "S8": lambda: build_s8(ctx, comps)}
    saved = v4.HYPS, v4.HOLDOUT_NOTE
    v4.HYPS, v4.HOLDOUT_NOTE = HYPS, HOLDOUT_NOTE          # v4 의 평가 절차(관문)를 그대로 쓴다
    try:
        for label in LABELS:
            try:
                b = builders[label]()
                r = (v4.skipped(label, ids[label], b) if isinstance(b, str)
                     else v4.run_hypothesis(label, ids[label], b, ctx, record, Path(holdout_dir), n_trials, log))
                if not r.get("skipped"):
                    extras(r, b, ctx)
                    comps[label] = {"v": b["variants"][b["primary"]], "start": b["start"]}
                    latest[label] = comps[label]["v"]["latest"]
                    for n, v in b["variants"].items():     # 변종마다 장부 기록. record 때 시행 수는 gauntlet 이 이미 셌다
                        experiments.log(f"alpha_v5:{ids[label]}:{n}", 0 if record else 1, [],
                                        f"{label} {'주' if n == b['primary'] else '비교'} Sharpe {v3.perf(v3.vnet(v)[b['start']:])['sharpe']:.2f}")
                results[label] = r
            except Exception as e:      # noqa: BLE001  한 가설 오류로 전체를 멈추지 않는다(사유 기록)
                results[label] = v4.skipped(label, ids[label], f"실행 오류: {type(e).__name__}: {e}")
            if results[label].get("skipped"):
                log(f"{label} 건너뜀: {results[label]['reason']}")
            log(f"{label} {time.time() - t0:.0f}s")
    finally:
        v4.HYPS, v4.HOLDOUT_NOTE = saved
    return finish()


# ----------------------------------------------------------------------------- 보고

def write_report(res: dict, report: Path = REPORT, verdict: Path = VERDICT) -> None:
    H = res["hypotheses"]
    f2 = lambda x: "-" if x is None else f"{x:.2f}"  # noqa: E731
    L = ["# 알파 랩 v5 검증 보고", "", f"생성 {res['ts']} · 자료 {res['config'].get('dates')} · DSR 시행 수 {res['config']['dsr_n_trials']}",
         "", f"**홀드아웃 {HOLDOUT_NOTE}**", "", "관문(v4 와 동일): DSR>0.95, PBO<0.5, SPA p<0.05, 2배 비용 Sharpe>0, 홀드아웃 Sharpe>0.",
         "Sharpe 표기는 perf 통계(주 변종, 1x 비용 순, **무위험 차감 전**: 현금 이자가 포함되어 부풀려 보인다. 관문은 ^IRX 초과 기준). MDD 는 평가구간 전체.", "",
         "| 슬리브 | id | 평가구간 | CAGR | Sharpe | MDD | 2x | harsh 1x/2x | haircut 100/200/300 | DSR raw/eff | PBO | SPA | 홀드아웃 | 판정 |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for k, h in H.items():
        if h.get("skipped"):
            L.append(f"| {k} | {h['hid']} | 건너뜀: {h['reason']} |" + " |" * 11)
            continue
        p, c, t = h["primary_stats"], h["gauntlet"]["checks"], h["cost_tables"]
        val = lambda n: f2((c.get(n) or {}).get("value"))  # noqa: E731
        L.append(f"| {k} | {h['hid']} | {h['eval_start']}~{h['eval_end']} | {p['net_1x'].get('cagr', 0):.1%} | {f2(p['net_1x']['sharpe'])} | "
                 f"{p['net_1x'].get('max_drawdown', p['net_1x'].get('mdd', 0)):.1%} | {f2(p['cost_matrix']['2.0']['sharpe'])} | "
                 f"{f2(t['harsh']['1']['sharpe'])}/{f2(t['harsh']['2']['sharpe'])} | "
                 + "/".join(f2(x["sharpe"]) for x in h["survivorship_haircut"].values())
                 + f" | {f2(h['dsr']['raw'])}/{f2(h['dsr']['effective'])} | {val('pbo')} | {val('spa')} | {val('holdout')} | "
                 f"{'PASS(참고)' if h['gauntlet']['passed'] else 'REJECTED'} |")
    L += ["", "## 벤치마크·비용표·변종(개발구간 Sharpe)", ""]
    for k, h in H.items():
        if h.get("skipped"):
            continue
        p = h["primary_stats"]
        L.append(f"- {k} {h['name']}: T-bill CAGR {p['TBILL']['cagr']:.1%}, SPY {f2(p['SPY']['sharpe'])}, QQQ {f2(p['QQQ']['sharpe'])}, "
                 f"60/40 {f2(h.get('vs_6040', {}).get('perf', {}).get('sharpe'))} (SPA p {f2(h.get('vs_6040', {}).get('spa_p_dev'))}). "
                 f"tiered({h['cost_tables']['tier']}) 0.5/1/2/3x " + "/".join(f2(x["sharpe"]) for x in h["cost_tables"]["tiered"].values())
                 + ". 변종 " + ", ".join(f"{n} {f2(s['sharpe'])}" for n, s in h["dev_variants_net_1x"].items())
                 + f". 기각 사유: {'; '.join(h['gauntlet']['reasons']) or '없음'}")
    L += ["", "## 한계", ""] + [f"- {x}" for x in LIMITATIONS]
    Path(report).write_text("\n".join(L) + "\n", encoding="utf-8")
    d = json.loads(Path(verdict).read_text(encoding="utf-8"))
    ran = [h for h in H.values() if not h.get("skipped")]
    passed = [h["hid"] for h in ran if h["gauntlet"]["passed"]]
    d["alpha_lab_v5"] = {"result": "data/research/alpha_lab_v5_result.json", "families_tested": [h["hid"] for h in ran],
                         "families_passed": passed,
                         "note": f"통과 {len(passed)}/{len(ran)}. 홀드아웃 재사용·생존편향. 모의 승격 없음. docs/quant_research/validation_report_v5.md"}
    Path(verdict).write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=500)
    ap.add_argument("--smoke", action="store_true", help="장부·홀드아웃 기록 없이 오류만 확인(지표 미출력)")
    a = ap.parse_args(argv)
    hd, out = ROOT / "data" / "research", DEFAULT_OUT
    if a.smoke:
        hd = Path(tempfile.mkdtemp(prefix="holdout_smoke_v5_"))
        out = hd / "smoke.json"
        import experiments
        experiments.path = lambda: hd / "exp_smoke.jsonl"
    res = evaluate(out, not a.smoke, hd, top=a.top)
    for k, h in res["hypotheses"].items():
        if h.get("skipped"):
            print(k, h.get("hid"), "SKIP", h.get("reason"))
        elif a.smoke:
            print(k, "실행됨 룩어헤드", h["lookahead"]["ok"])
        else:
            p = h["primary_stats"]["net_1x"]
            print(k, h["hid"], {x: round(p[x], 3) for x in p if isinstance(p[x], float)},
                  "PASS(참고)" if h["gauntlet"]["passed"] else "REJECTED", h["gauntlet"]["reasons"])
    if not a.smoke:
        write_report(res)
    print("runtime", res["runtime_sec"], "결과:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
