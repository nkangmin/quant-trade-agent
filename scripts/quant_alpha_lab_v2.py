"""알파 랩 v2: 제도권 전략군 5개(H0005~H0009)를 실데이터 일봉으로 엄격 인과·정직하게 평가한다. PAPER 전용, 주문 경로 없음.

H0005 포터블 알파(QQQ+SGOV 현금수익+스트레스 꼬리 헷지)  H0006 시장중립 멀티팩터 롱숏
H0007 칼만 공적분 페어  H0008 퍼지드 메타라벨링  H0009 동적 위험예산 추세+변동성 타깃(무레버/선물)

규약(사전 고정): 결정 i → 체결 i+1 종가 → 수익 i+2 (LAG=1). 비용 편도 0.15%(왕복 0.3%) x 0.5/1/2/3 + 공매도 대차 연 50bp.
홀드아웃 = 평가구간 마지막 25%, 가설당 1회(HoldoutGuard 로그 data/research/holdout_H000N.json). 변종 격자는 등록 시점에 고정.
한계: 생존편향(현재 상장 종목만), 조정주가, 현금수익 3.5% 고정은 2016~2021 저금리기에 과대, 시장충격 미반영.
"""
from __future__ import annotations

import argparse
import json
import math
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
import quant_real_eval as qre  # noqa: E402
from quant_core import physics_econophysics as phy  # noqa: E402
from quant_core import stat_econometrics as sta  # noqa: E402
from quant_core import validation_lab as vl  # noqa: E402

ONE_WAY = qre.ONE_WAY_COST
LAG = qre.LAG
WINDOW = qre.WINDOW
MAX_W = qre.MAX_W
COST_MULTS = (0.5, 1.0, 2.0, 3.0)
HOLDOUT_FRAC = 0.25                  # 신규 프로토콜(사전 고정). 이전 H1~H4 는 0.20
BORROW_ANNUAL = 0.005                # 공매도 대차 연 50bp
CASH_ANNUAL = 0.035                  # SGOV 프록시 연 3.5% ≈ 1.39bp/일
CASH_DAILY = CASH_ANNUAL / 252.0
SCHEMA_VERSION = 2


# ----------------------------------------------------------------------------- 시뮬레이터

def sim_weights(R, schedule: dict, lag: int = LAG):
    """R (T,M) 일수익, schedule {결정일 i: 목표비중(M,)}. 체결 i+1+lag 부터 수익. 현금 수익 0.
    반환 gross(T), turnover(T: 합|Δw|), short(T: 공매도 명목 비중)."""
    R = np.nan_to_num(np.asarray(R, float), nan=0.0, posinf=0.0, neginf=0.0)
    T, M = R.shape
    eff = {}
    for i, w in schedule.items():
        t = i + 1 + lag
        if t < T:
            eff[t] = np.asarray(w, float)
    gross, turn, short = np.zeros(T), np.zeros(T), np.zeros(T)
    cur = np.zeros(M)
    for t in range(T):
        if t in eff:
            turn[t] = float(np.abs(eff[t] - cur).sum())
            cur = eff[t].copy()
        short[t] = float(-cur[cur < 0].sum())
        pr = float(cur @ R[t])
        gross[t] = pr
        g = 1.0 + pr
        if abs(g) > 1e-12:
            cur = cur * (1 + R[t]) / g
    return gross, turn, short


def sim_exposure(r, e, cash, delay: int = LAG + 1, band: float = 0.05):
    """단일 자산 노출 e(t: 정보시점)를 delay 일 늦춰 적용. 미투자(1-e)는 cash 수익(음수면 조달비용).
    목표가 바뀌거나 표류가 band 를 넘을 때만 리밸런스. 반환 gross, turnover, short(0)."""
    r = np.nan_to_num(np.asarray(r, float))
    e = np.nan_to_num(np.asarray(e, float), nan=0.0)
    cash = np.broadcast_to(np.asarray(cash, float), r.shape)
    T = len(r)
    ee = np.concatenate([np.zeros(delay), e[:T - delay]]) if delay > 0 else e
    gross, turn = np.zeros(T), np.zeros(T)
    w = 0.0
    for t in range(T):
        tgt = ee[t]
        if t == 0 or tgt != ee[t - 1] or abs(tgt - w) > band:
            turn[t] = abs(tgt - w)
            w = tgt
        pr = w * r[t] + (1 - w) * cash[t]
        gross[t] = pr
        g = 1 + pr
        w = w * (1 + r[t]) / g if abs(g) > 1e-12 else 0.0
    return gross, turn, np.zeros(T)


def net_returns(gross, turn, short, mult: float = 1.0, one_way: float = ONE_WAY, borrow: float = BORROW_ANNUAL):
    return np.asarray(gross, float) - np.asarray(turn, float) * one_way * mult - np.asarray(short, float) * borrow / 252.0 * mult


def cost_table(gross, turn, short, mults=COST_MULTS) -> dict:
    return {str(m): qre.perf_stats(net_returns(gross, turn, short, m)) for m in mults}


# ----------------------------------------------------------------------------- H0005: 스트레스 점수

def trailing_pct_rank(x, win: int = 504, minp: int = 126) -> np.ndarray:
    """t 시점 값이 직전 win 일(자기 포함)에서 차지하는 백분위(0~1). 인과. NaN 은 건너뛴다."""
    a = np.asarray(x, float)
    out = np.full(len(a), np.nan)
    for t in range(len(a)):
        if not np.isfinite(a[t]):
            continue
        w = a[max(0, t - win + 1): t + 1]
        w = w[np.isfinite(w)]
        if len(w) >= minp:
            out[t] = float((w <= a[t]).mean())
    return out


def stress_score(prices, refit: int = 63, min_hist: int = 252) -> np.ndarray:
    """BOCPD 변화확률(5일 평균)과 Hawkes 급락 강도의 후행 백분위 평균. t 값은 prices[:t+1] 만 쓴다. 앞 구간 NaN."""
    x = np.asarray(prices, float)
    T = len(x)
    r = np.zeros(T)
    r[1:] = x[1:] / x[:-1] - 1
    out = np.full(T, np.nan)
    if T < min_hist + 2:
        return out
    lv = qre._lag_ewma_vol(r)
    z = np.where(np.isfinite(lv) & (lv > 0), r / np.where(lv > 0, lv, 1), 0.0)
    cp = pd.Series(sta.bocpd(z)).rolling(5, min_periods=1).mean().to_numpy().copy()
    cp[:min_hist] = np.nan
    ev = np.where(np.isfinite(lv) & (r < -1.5 * lv), 1.0, 0.0)
    lam = np.full(T, np.nan)
    for k in range(max(min_hist, 504), T, refit):
        end = min(k + refit, T)
        try:
            par = phy.hawkes_fit(ev[max(0, k - 756): k + 1])
            full = phy.hawkes_intensity(ev[:end], par["mu"], par["alpha"], par["beta"])
            lam[k:end] = full[k:end]
        except Exception:                 # noqa: BLE001  적합 실패 → 해당 구간 결측
            pass
    pc, pl = trailing_pct_rank(cp), trailing_pct_rank(lam)
    both = np.vstack([pc, pl])
    with np.errstate(all="ignore"):
        out = np.where(np.isfinite(both).any(axis=0), np.nanmean(np.where(np.isfinite(both), both, np.nan), axis=0), np.nan)
    return out


def stress_flag(score, q: float = 0.95, win: int = 504) -> np.ndarray:
    """스트레스 점수가 자기 후행 분포의 상위 (1-q) 에 들면 1. 인과."""
    rk = trailing_pct_rank(score, win, 126)
    return np.where(np.isfinite(rk), (rk >= q).astype(float), 0.0)


def hedge_exposure(flag, frac: float, hold: int = 5) -> np.ndarray:
    """플래그가 켜지면 hold 일 동안 QQQ 노출을 1-frac 로 줄인다(나머지는 SGOV). 인과."""
    f = np.asarray(flag, float)
    e = np.ones(len(f))
    left = 0
    for t in range(len(f)):
        if f[t] > 0.5:
            left = hold
        if left > 0:
            e[t] = 1.0 - frac
            left -= 1
    return e


# ----------------------------------------------------------------------------- H0009: 추세 + 변동성 타깃

def trend_score(c) -> np.ndarray:
    """close>SMA100, close>SMA200, 252일 수익>0 의 평균(0,1/3,2/3,1). 앞 구간은 0. 인과."""
    s = pd.Series(np.asarray(c, float))
    a = (s > s.rolling(100).mean()).astype(float)
    b = (s > s.rolling(200).mean()).astype(float)
    m = (s / s.shift(252) - 1 > 0).astype(float)
    ok = s.rolling(100).mean().notna() & s.rolling(200).mean().notna() & s.shift(252).notna()
    return np.where(ok, ((a + b + m) / 3).to_numpy(), 0.0)


def vol_est(c) -> np.ndarray:
    """연율 변동성 = max(EWMA(0.94), 21일 실현). 값 t 는 c[:t+1] 만."""
    x = np.asarray(c, float)
    r = np.zeros(len(x))
    r[1:] = x[1:] / x[:-1] - 1
    ew = sta.ewma_vol(r)
    rv = pd.Series(r).rolling(21).std().to_numpy()
    return np.fmax(ew, rv) * math.sqrt(252)


def risk_budget_exposure(c, target: float, cap: float, use_trend: bool = True, futures_px_ratio: float | None = None,
                         step: int = 5, rnd: float = 0.1) -> np.ndarray:
    """e = trend * min(cap, target/σ). futures_px_ratio 가 있으면(QQQ→NQ 환산) futures_risk 의 손실 예산·증거금 상한도 적용:
    e <= LOSS_BUDGET / (GAP_FACTOR * 2σ_일) (손절거리=2σ 가정), 증거금 사용률 <= MARGIN_BLOCK. 주 1회 갱신, 0.1 단위."""
    x = np.asarray(c, float)
    sig = vol_est(x)
    with np.errstate(all="ignore"):
        e = np.minimum(cap, target / np.where(sig > 1e-6, sig, np.nan))
    e = np.where(np.isfinite(e), e, 0.0)
    if futures_px_ratio is not None:
        import futures_risk as fr
        sd = sig / math.sqrt(252)
        with np.errstate(all="ignore"):
            e_loss = fr.LOSS_BUDGET / (fr.GAP_FACTOR * 2 * np.where(sd > 1e-6, sd, np.nan))
        e = np.minimum(e, np.where(np.isfinite(e_loss), e_loss, 0.0))
        mrate = fr.CONTRACTS["MNQ"]["margin_init"] / (fr.CONTRACTS["MNQ"]["mult"] * x * futures_px_ratio)
        e = np.minimum(e, fr.MARGIN_BLOCK / mrate)
    if use_trend:
        e = e * trend_score(x)
    e = np.round(e / rnd) * rnd
    return qre.weekly_hold(e, step, 0)


def margin_use(c, e, futures_px_ratio: float) -> float:
    import futures_risk as fr
    x = np.asarray(c, float)
    mrate = fr.CONTRACTS["MNQ"]["margin_init"] / (fr.CONTRACTS["MNQ"]["mult"] * x * futures_px_ratio)
    return float(np.nanmax(np.asarray(e, float) * mrate))


# ----------------------------------------------------------------------------- H0006: 횡단면 팩터

def asset_factors(o, h, l, c, v, yz_win: int = 60, am_win: int = 60) -> dict:
    """한 종목의 시계열 팩터(전부 인과). mom=12-1, yz=Yang-Zhang 변동성, liq=-log(Amihud), hi52=종가/52주 고가."""
    o, h, l, c, v = (np.asarray(a, float) for a in (o, h, l, c, v))
    cs = pd.Series(c)
    mom = (cs.shift(21) / cs.shift(252) - 1).to_numpy()
    with np.errstate(all="ignore"):
        yz = sta.yang_zhang(o, h, l, c, yz_win)
        r = np.abs(cs.pct_change().to_numpy())
        am = pd.Series(r / (c * v)).replace([np.inf, -np.inf], np.nan).rolling(am_win).mean().to_numpy()
        liq = -np.log(np.where(am > 0, am, np.nan))
        hi = (cs / cs.rolling(252).max()).to_numpy()
    return {"mom": mom, "yz": yz, "liq": liq, "hi52": hi}


FACTOR_SIGN = {"mom": 1.0, "yz": -1.0, "liq": 1.0, "hi52": 1.0}


def composite_scores(fvals: dict, factors=("mom", "yz", "liq", "hi52")) -> np.ndarray:
    """fvals {팩터: (n,) 한 시점 횡단면}. 팩터별 횡단 순위(0~1, 부호 보정) 평균. 하나라도 결측이면 NaN."""
    cols = []
    for k in factors:
        v = np.asarray(fvals[k], float) * FACTOR_SIGN[k]
        rk = pd.Series(v).rank(pct=True).to_numpy()
        cols.append(rk)
    s = np.vstack(cols)
    out = s.mean(axis=0)
    out[~np.isfinite(s).all(axis=0)] = np.nan
    return out


def build_factor_panel(P: dict, cols: list) -> dict:
    out = {k: np.full((len(P["close"]), len(P["close"].columns)), np.nan) for k in FACTOR_SIGN}
    O, Hh, L, C, V = (P[k] for k in ("open", "high", "low", "close", "volume"))
    for j in cols:
        f = asset_factors(O.iloc[:, j].to_numpy(float), Hh.iloc[:, j].to_numpy(float), L.iloc[:, j].to_numpy(float),
                          C.iloc[:, j].to_numpy(float), V.iloc[:, j].to_numpy(float))
        for k in f:
            out[k][:, j] = f[k]
    return out


def ls_schedule(P: dict, F: dict, R: np.ndarray, qr: np.ndarray, n_top: int, step: int, frac: float, factors, gross_side: float = 0.5,
                start: int = WINDOW, beta_hedge: bool = True):
    """달러중립(롱 gross_side, 숏 gross_side) + QQQ 베타중립(마지막 열이 QQQ). 유니버스 상위 n_top, 상/하위 frac."""
    C = P["close"].to_numpy(float)
    D = P["dvol"].to_numpy(float)
    T, M = C.shape
    sched = {}
    for i in range(start, T - 1, step):
        win = R[i - WINDOW + 1: i + 1, :M]
        u = qre.pick_universe(win, C[i], np.nanmean(D[i - 59: i + 1], axis=0), n_top)
        if len(u) < 40:
            continue
        sc = composite_scores({k: F[k][i, u] for k in FACTOR_SIGN}, factors)
        ok = np.where(np.isfinite(sc))[0]
        if len(ok) < 40:
            continue
        k = max(5, int(round(len(ok) * frac)))
        order = ok[np.argsort(sc[ok], kind="stable")]
        short_i, long_i = order[:k], order[-k:]
        w = np.zeros(M + 1)
        w[u[long_i]] = gross_side / k
        w[u[short_i]] = -gross_side / k
        if beta_hedge:
            q = qr[i - WINDOW + 1: i + 1]
            vq = float(q.var())
            if vq > 0:
                sel = np.concatenate([long_i, short_i])
                beta = np.array([np.cov(win[:, u[j]], q)[0, 1] / vq for j in sel])
                wsel = w[u[sel]]
                w[M] = -float(wsel @ beta)
        sched[i] = w
    return sched


def regression_stats(r, q) -> dict:
    """시장 회귀: beta, 연율 alpha, 시장상관, zero-beta Sharpe(잔차), IR(alpha/잔차변동)."""
    r, q = np.asarray(r, float), np.asarray(q, float)
    vq = q.var()
    beta = float(np.cov(r, q)[0, 1] / vq) if vq > 0 else 0.0
    alpha = float(r.mean() - beta * q.mean())
    res = r - beta * q
    sd = float(res.std(ddof=1))
    corr = float(np.corrcoef(r, q)[0, 1]) if r.std() > 0 and q.std() > 0 else 0.0
    return {"beta": beta, "alpha_ann": alpha * 252, "mkt_corr": corr,
            "zero_beta_sharpe": float(res.mean() / sd * math.sqrt(252)) if sd > 1e-15 else 0.0,
            "ir_alpha": float(alpha / sd * math.sqrt(252)) if sd > 1e-15 else 0.0}


# ----------------------------------------------------------------------------- H0007: 페어

def ou_positions(s, enter: float = 1.75, exit_: float = 0.3, stop: float = 3.5) -> np.ndarray:
    """s-score → 스프레드 포지션 {-1,0,+1}. s<-enter 롱스프레드, s>enter 숏스프레드, |s|<exit_ 청산, |s|>stop 손절 후
    |s|<exit_ 가 될 때까지 재진입 금지. t 값은 s[:t+1] 만 쓴다(NaN 은 보유 유지가 아니라 청산)."""
    s = np.asarray(s, float)
    pos = np.zeros(len(s))
    cur, blocked = 0.0, False
    for t in range(len(s)):
        v = s[t]
        if not np.isfinite(v):
            cur = 0.0
        else:
            if blocked and abs(v) < exit_:
                blocked = False
            if cur != 0 and abs(v) > stop:
                cur, blocked = 0.0, True
            elif cur != 0 and abs(v) < exit_:
                cur = 0.0
            elif cur == 0 and not blocked:
                if v < -enter:
                    cur = 1.0
                elif v > enter:
                    cur = -1.0
        pos[t] = cur
    return pos


def select_pairs(logp: np.ndarray, max_pairs: int = 10, n_cand: int = 300, crit: float = -3.34, beta_rng=(0.1, 10.0)) -> list:
    """formation 구간 로그가격 (L,N) 만으로 Engle-Granger 선별. 수익률 상관 상위 n_cand 쌍 → ADF<crit → 겹치지 않게 ADF 순 탐욕.
    반환 [(i,j,alpha,beta,adf)] (y=열 i, x=열 j, i<j)."""
    L, N = logp.shape
    ret = np.diff(logp, axis=0)
    cm = np.corrcoef(ret.T)
    iu = np.triu_indices(N, 1)
    cv = cm[iu]
    order = np.argsort(-np.nan_to_num(cv, nan=-9))[:n_cand]
    found = []
    for k in order:
        i, j = int(iu[0][k]), int(iu[1][k])
        eg = sta.engle_granger(logp[:, i], logp[:, j], lags=1, crit=crit)
        if eg["cointegrated"] and beta_rng[0] < eg["beta"] < beta_rng[1]:
            found.append((i, j, eg["alpha"], eg["beta"], eg["adf_stat"]))
    found.sort(key=lambda p: p[4])
    used, out = set(), []
    for p in found:
        if p[0] in used or p[1] in used:
            continue
        out.append(p)
        used.update(p[:2])
        if len(out) >= max_pairs:
            break
    return out


def pair_spread_s(ly, lx, hist: int, kalman: bool, eg_alpha: float, eg_beta: float, window: int = 60):
    """ly,lx = formation(hist)+거래구간 로그가격. 칼만이면 사전예측오차 스프레드, 아니면 EG 고정 헷지 스프레드. OU s-score 반환."""
    if kalman:
        ov = float(np.var(ly[:hist] - eg_alpha - eg_beta * lx[:hist]))
        kf = sta.kalman_hedge_ratio(ly, lx, delta=1e-4, obs_var=max(ov, 1e-8))
        spread = kf["resid"]
    else:
        spread = ly - eg_alpha - eg_beta * lx
    return phy.ou_sscore(spread, window)


def pairs_schedule(P: dict, R: np.ndarray, n_top: int, kalman: bool, enter: float, exit_: float, stop: float,
                   select_every: int = 63, hist: int = WINDOW, pair_budget: float = 0.1, start: int = WINDOW, cache: dict | None = None):
    """63 거래일마다 과거 hist 일만으로 쌍 선별. 거래구간 동안 s-score 상태기계로 매일 비중 갱신. 구간 말 전량 청산."""
    C = P["close"].to_numpy(float)
    D = P["dvol"].to_numpy(float)
    T, M = C.shape
    sched, npairs = {}, []
    for i0 in range(start, T - 2, select_every):
        key = i0
        if cache is not None and key in cache:
            u, pairs = cache[key]
        else:
            win = R[i0 - hist + 1: i0 + 1]
            u = qre.pick_universe(win, C[i0], np.nanmean(D[i0 - 59: i0 + 1], axis=0), n_top)
            pairs = select_pairs(np.log(C[i0 - hist + 1: i0 + 1, u])) if len(u) >= 20 else []
            if cache is not None:
                cache[key] = (u, pairs)
        npairs.append(len(pairs))
        end = min(i0 + select_every, T - 1)
        if not pairs:
            continue
        pos_all = []
        for (a, b, al, be, _) in pairs:
            ly = np.log(C[i0 - hist + 1: end + 1, u[a]])
            lx = np.log(C[i0 - hist + 1: end + 1, u[b]])
            s = pair_spread_s(ly, lx, hist, kalman, al, be)
            pos = ou_positions(s, enter, exit_, stop)[hist:]       # 인덱스 0 = i0+1... 아래서 정렬
            pos_all.append((u[a], u[b], be, ly, s, pos))
        # pos 배열은 s 의 [hist:] 즉 날짜 i0+1 .. end; 결정일 = 그 날짜
        entry_w = {}
        prev = np.zeros(M)
        for d in range(1, end - i0 + 1):
            day = i0 + d
            w = np.zeros(M)
            for pi, (ja, jb, be, _ly, _s, pos) in enumerate(pos_all):
                p = pos[d - 1]
                if p == 0:
                    entry_w.pop(pi, None)
                    continue
                if pi not in entry_w or entry_w[pi][0] != p:
                    entry_w[pi] = (p, be)
                p, b0 = entry_w[pi]
                w[ja] += p * pair_budget / (1 + abs(b0))
                w[jb] += -p * pair_budget * b0 / (1 + abs(b0))
            if day == end:
                w = np.zeros(M)                                   # 구간 말 청산
            if not np.array_equal(w, prev) or day == i0 + 1:
                sched[day] = w
                prev = w
    return sched, npairs


# ----------------------------------------------------------------------------- H0008: 메타라벨링

def event_features(ret_col, yz_col, dvol_col, qc, i: int) -> np.ndarray:
    """시점 i 의 사건 특징(전부 ≤i 정보): Hurst(252), 순열엔트로피(60), YZ 변동성, 거래량 급증(5일/60일), QQQ 국면 2개."""
    h = phy.dfa_hurst(np.asarray(ret_col[i - WINDOW + 1: i + 1], float))
    pe = phy.permutation_entropy(np.asarray(ret_col[i - 59: i + 1], float), order=3, delay=1)
    dv = np.asarray(dvol_col[i - 59: i + 1], float)
    surge = float(np.nanmean(dv[-5:]) / np.nanmean(dv)) if np.nanmean(dv) > 0 else 1.0
    q = np.asarray(qc[: i + 1], float)
    reg = float(q[-1] / q[-200:].mean() - 1)
    qr = np.diff(q[-22:]) / q[-22:-1]
    return np.array([h, pe, float(yz_col[i]), surge, reg, float(qr.std() * math.sqrt(252))])


def fit_meta(X, y, label_end, i_dec: int, embargo: int = 5, min_train: int = 600, dates=None):
    """결정일 i_dec 기준 퍼지·엠바고 롤링 학습. label_end ≤ i_dec-embargo 인 표본만 사용. 시간순 앞 75% 로 L2 로지스틱 적합,
    뒤 25%(적합 구간과 퍼지) 로 Platt 보정. 표본 부족이면 None. 반환 predict(X)->보정확률."""
    X, y, le = np.asarray(X, float), np.asarray(y, float), np.asarray(label_end, int)
    ok = le <= i_dec - embargo
    if ok.sum() < min_train:
        return None
    idx = np.where(ok)[0]
    dts = np.asarray(dates)[idx]
    cut = np.quantile(dts, 0.75)
    fit_i = idx[(dts < cut) & (le[idx] <= cut - embargo)]
    cal_i = idx[dts >= cut]
    if len(fit_i) < 200 or len(cal_i) < 100 or y[fit_i].min() == y[fit_i].max():
        return None
    mu, sd = X[fit_i].mean(0), X[fit_i].std(0)
    sd[sd == 0] = 1.0
    w = sta._logistic_fit((X[fit_i] - mu) / sd, y[fit_i], 1.0)

    def raw_logit(Z):
        p = np.clip(sta._logistic_predict(w, (Z - mu) / sd), 1e-6, 1 - 1e-6)
        return np.log(p / (1 - p))

    zc = raw_logit(X[cal_i])[:, None]
    wc = sta._logistic_fit(zc, y[cal_i], 1e-3) if y[cal_i].min() != y[cal_i].max() else np.array([math.log(y[cal_i].mean() / (1 - y[cal_i].mean())), 0.0])

    def predict(Z):
        return sta._logistic_predict(wc, raw_logit(np.asarray(Z, float))[:, None])
    return predict


def meta_schedules(P: dict, F: dict, R: np.ndarray, qc: np.ndarray, n_top: int, hold: int = 21, min_train: int = 600, log=print):
    """월 1회 결정. 1차: 추세(종가>SMA200, 63일>0)+상대강도(126일 수익>QQQ). 2차: 메타라벨러 P(순수익>0)."""
    C = P["close"].to_numpy(float)
    D = P["dvol"].to_numpy(float)
    T, M = C.shape
    cs = P["close"]
    sma200 = cs.rolling(200).mean().to_numpy()
    r63 = (cs / cs.shift(63) - 1).to_numpy()
    r126 = (cs / cs.shift(126) - 1).to_numpy()
    q126 = np.full(T, np.nan)
    q126[126:] = qc[126:] / qc[:-126] - 1
    Xs, ys, les, dts = [], [], [], []
    scheds = {"meta_prob_size": {}, "meta_p>0.55_EW": {}, "meta_p>0.50_EW": {}, "rules_only_EW": {}}
    first_ready = None
    stats = {"n_events": 0, "n_dates": 0}
    for i in range(WINDOW, T - 1, hold):
        u = qre.pick_universe(R[i - WINDOW + 1: i + 1], C[i], np.nanmean(D[i - 59: i + 1], axis=0), n_top)
        if len(u) < 40:
            continue
        side = (C[i, u] > sma200[i, u]) & (r63[i, u] > 0) & (r126[i, u] > q126[i])
        cand = u[np.where(side)[0]]
        if len(cand) == 0:
            continue
        Xi = np.array([event_features(R[:, j], F["yz"][:, j], D[:, j], qc, i) for j in cand])
        fin = np.isfinite(Xi).all(axis=1)
        cand, Xi = cand[fin], Xi[fin]
        if len(cand) == 0:
            continue
        ex = i + 1 + hold
        pred = fit_meta(Xs, ys, les, i, min_train=min_train, dates=dts) if Xs else None
        n = len(cand)
        if pred is not None:
            first_ready = i if first_ready is None else first_ready
            p = pred(Xi)
            wm = np.zeros(M)
            a = np.maximum(p - 0.5, 0)
            if a.sum() > 0:
                g = min(1.0, MAX_W * int((a > 0).sum()))
                wm[cand] = np.minimum(MAX_W, g * a / a.sum())
            scheds["meta_prob_size"][i] = wm
            for nm, th in (("meta_p>0.55_EW", 0.55), ("meta_p>0.50_EW", 0.50)):
                w = np.zeros(M)
                sel = cand[p > th]
                if len(sel):
                    w[sel] = min(MAX_W, 1.0 / len(sel))
                scheds[nm][i] = w
            wr = np.zeros(M)
            wr[cand] = min(MAX_W, 1.0 / n)
            scheds["rules_only_EW"][i] = wr
            stats["n_dates"] += 1
            stats["n_events"] += n
        if ex < T:                                            # 라벨은 ex 에야 알려지므로 학습 장부에는 label_end=ex 로 적재
            for k, j in enumerate(cand):
                out = C[ex, j] / C[i + 1, j] - 1 - 2 * ONE_WAY
                if np.isfinite(out) and np.isfinite(Xi[k]).all():
                    Xs.append(Xi[k])
                    ys.append(float(out > 0))
                    les.append(ex)
                    dts.append(i)
    stats["first_ready"] = first_ready
    stats["n_labeled"] = len(ys)
    stats["base_rate"] = float(np.mean(ys)) if ys else None
    return scheds, first_ready, stats


# ----------------------------------------------------------------------------- 데이터

def load_data(daily_dir: Path, symbols_csv: Path, top: int, max_files: int | None = None, dev_only: bool = False, log=print) -> dict:
    close, dvol, qqq = qre.load_panel(daily_dir, symbols_csv, max_files=max_files)
    cal = close.index
    C = close.to_numpy(float)
    D = dvol.to_numpy(float)
    ret = np.vstack([np.full((1, C.shape[1]), np.nan), C[1:] / C[:-1] - 1.0])
    cand = set()
    for i in range(WINDOW, len(C), 21):
        cand.update(qre.pick_universe(ret[i - WINDOW + 1: i + 1], C[i], np.nanmean(D[i - 59: i + 1], axis=0), max(top, 100)).tolist())
    cand = sorted(cand)
    log(f"panel {close.shape} 후보 {len(cand)}")
    syms = [close.columns[j] for j in cand]
    keep = close.iloc[:, cand]
    frames = {k: {} for k in ("open", "high", "low", "volume")}
    for s in syms:
        df = pd.read_csv(Path(daily_dir) / f"{s}_.csv.gz", usecols=["time", "open", "high", "low", "volume"], index_col=0)
        df.index = pd.to_datetime(df.index, errors="coerce")
        df = df[df.index.notna()]
        df = df[~df.index.duplicated(keep="last")].sort_index().reindex(cal)
        for k in frames:
            frames[k][s] = df[k]
    P = {"close": keep, "dvol": dvol.iloc[:, cand]}
    for k in frames:
        P[k] = pd.DataFrame(frames[k], index=cal)[syms]
    q = pd.read_csv(Path(daily_dir) / "QQQ_.csv.gz", usecols=["time", "open", "high", "low", "close", "volume"], index_col=0)
    q.index = pd.to_datetime(q.index, errors="coerce")
    q = q[~q.index.duplicated(keep="last")].sort_index().reindex(cal)
    P["qqq"] = q
    P["_dates"] = cal
    return slice_dev(P) if dev_only else P


def slice_dev(P: dict, frac: float = 1 - HOLDOUT_FRAC) -> dict:
    n = int(len(P["close"]) * frac)
    out = {}
    for k, v in P.items():
        out[k] = v[:n] if hasattr(v, "iloc") or isinstance(v, (pd.DatetimeIndex, np.ndarray)) else v
    return out


# ----------------------------------------------------------------------------- 평가 틀

class _Opened:
    """같은 열람 사건의 보조 변종 보고용(가드 로그 추가 없음). H0009 선물 변종처럼 한 가설 안의 두 번째 계열."""
    def __init__(self, g):
        self.start, self.n, self.dev_idx = g.start, g.n, g.dev_idx

    def open(self, reason=""):
        return np.arange(self.start, self.n)


def variant_block(variants: dict, ev: slice, comp_net: np.ndarray):
    names = [n for n in variants if not n.startswith("_")]
    net = np.column_stack([net_returns(*(np.asarray(a)[ev] for a in variants[n])) for n in names])
    return names, net, net - comp_net[:, None]


def describe(variants, name, ev, edates, bench_net, extra_bench: dict):
    g, t, s = (np.asarray(a)[ev] for a in variants[name])
    net = net_returns(g, t, s)
    row = {"net_1x": qre.perf_stats(net), "gross": qre.perf_stats(g), "cost_matrix": cost_table(g, t, s),
           "annual_turnover": float(t.sum() / (len(t) / 252.0)), "avg_short": float(s.mean()),
           "yearly_net_1x": qre.yearly_returns(net, edates), "qqq_net_1x": qre.perf_stats(bench_net)}
    ex = net - bench_net
    lo, hi = vl.block_bootstrap_ci(ex, np.mean, block=10, n=500, seed=0)
    row["excess_vs_qqq_daily_mean_ci95"] = [float(lo), float(hi)]
    row["rolling3y_vs_qqq"] = qre.rolling_vs_bench(net, bench_net)
    row["market_regression"] = regression_stats(net, bench_net)
    for k, (bg, bt, bs) in extra_bench.items():
        row[f"bench_{k}"] = qre.perf_stats(net_returns(np.asarray(bg)[ev], np.asarray(bt)[ev], np.asarray(bs)[ev]))
    return row


def holdout_stats(variants, names, idx, ev, bench_net_full) -> dict:
    out = {}
    for n in names:
        g, t, s = (np.asarray(a)[ev][idx] for a in variants[n])
        out[n] = {"net_1x": qre.perf_stats(net_returns(g, t, s)), "net_2x": qre.perf_stats(net_returns(g, t, s, 2.0))}
    out["QQQ"] = qre.perf_stats(bench_net_full[idx])
    return out


def run_hypothesis(hid_key: str, spec: dict, variants: dict, primary: str, comp: str, start: int, P: dict, qgts: tuple,
                   signal_fn, lookahead_x, record: bool, holdout_dir: Path, extra_primaries=(), log=print) -> dict:
    """등록(명세) → 룩어헤드 → gauntlet(봉인 홀드아웃 1회) → 서술. comp: 'qqq' | 'zero' | 변종 이름(규칙만)."""
    import alpha_factory as af
    T = len(P["close"])
    ev = slice(start, T)
    edates = P["_dates"][ev]
    qg, qt, qs = qgts
    qnet = net_returns(qg[ev], qt[ev], qs[ev])
    comp_net = qnet if comp == "qqq" else (np.zeros(T - start) if comp == "zero" else net_returns(*(np.asarray(a)[ev] for a in variants[comp])))
    names, netm, exm = variant_block(variants, ev, comp_net)
    pi = names.index(primary)
    n_ev = T - start
    guard_log = holdout_dir / f"holdout_{spec['hid']}.json"
    g = vl.HoldoutGuard(n_ev, HOLDOUT_FRAC, guard_log)
    n_dev = len(g.dev_idx)
    gp, tp, sp = (np.asarray(a)[ev] for a in variants[primary])
    # 대차료를 '회전율 환산'으로 접어 넣어 비용 배수(2x)가 매매비용과 대차료에 함께 걸리게 한다.
    # net_1x = gp - tp_eff·ONE_WAY 와 정확히 같으므로 gauntlet 은 비용을 두 번 빼지 않는다.
    tp_eff = tp + sp * BORROW_ANNUAL / 252.0 / ONE_WAY
    h = af.get(spec["hid"]) if record else None
    look = af.lookahead_test(signal_fn, lookahead_x, h if (h and h.get("status") == "specified") else None) if (h or not record) else None
    res = None
    reused = False
    if (not record) or (h and h.get("status") == "lookahead_tested"):
        kw = dict(excess_matrix=exm, cost_bps=ONE_WAY * 1e4, guard=g, n_boot=300, block=10, seed=0, gross_returns=gp)
        try:
            res = af.run_gauntlet(h, netm[:, pi], tp_eff, netm, **kw) if record else vl.gauntlet(netm[:, pi], tp_eff, netm, **kw)
        except RuntimeError as e:
            res = {"checks": {}, "passed": False, "reasons": [f"홀드아웃 재열람 금지: {e}"], "n_trials": None}
    elif h and h.get("gauntlet"):
        reused = True
        res = {"passed": h["gauntlet"]["passed"], "reasons": h["gauntlet"]["reasons"], "checks": {}, "n_trials": h["gauntlet"]["n_trials"]}
    else:
        res = {"passed": False, "reasons": [f"룩어헤드 기각: {look}"], "checks": {}, "n_trials": None}
    # 홀드아웃은 gauntlet 에서 1회 열렸다. 같은 열람 사건의 서술 통계(변종 포함) — 이후 선택에 쓰지 않는다.
    hold = None
    if res.get("checks", {}).get("holdout", {}).get("value") is not None:
        hold = holdout_stats(variants, [primary] + [x for x in extra_primaries if x != primary], np.arange(g.start, n_ev), ev, qnet)
    cp = vl.cpcv_paths_oos_sharpe(netm[:n_dev, pi], 10, 2, purge=5, embargo=5)
    extra_b = {"cash0": variants["_cash0"]} if "_cash0" in variants else {}
    row = describe({k: v for k, v in variants.items() if not k.startswith("_")}, primary, ev, edates, qnet, extra_b)
    row["dev_stats_net_1x"] = qre.perf_stats(netm[:n_dev, pi])
    row["dev_qqq_net"] = qre.perf_stats(qnet[:n_dev])
    out = {"hid": spec["hid"], "name": spec["name"], "statement": spec["statement"], "primary": primary, "comparator": comp,
           "eval_start": str(edates[0].date()), "eval_end": str(edates[-1].date()), "n_eval_days": n_ev, "n_dev_days": n_dev,
           "variants": names, "lookahead": look, "primary_stats": row,
           "dev_variants_net_1x": {n: qre.perf_stats(netm[:n_dev, k]) for k, n in enumerate(names)},
           "cpcv": {"n_paths": cp["n_paths"], "path_sharpe_mean": float(np.mean(cp["path_sharpe"])),
                    "path_sharpe_min": float(np.min(cp["path_sharpe"])), "share_paths_positive": float(np.mean(np.array(cp["path_sharpe"]) > 0))},
           "gauntlet": {"passed": bool(res["passed"]), "reasons": res["reasons"], "checks": res.get("checks", {}), "n_trials": res.get("n_trials"),
                        "reused_previous": reused},
           "holdout_descriptive": hold}
    log(f"{spec['hid']} {spec['name']} passed={res['passed']} {res['reasons']}")
    return out


# ----------------------------------------------------------------------------- 가설 정의·등록

HYPS = {
    "H0005": {"name": "포터블 알파: QQQ 코어+SGOV 현금수익+스트레스 꼬리 헷지",
              "statement": "QQQ 코어에 미투자분 SGOV 현금수익을 더하고 BOCPD/Hawkes 상위 5% 스트레스 구간에서만 노출 50% 를 줄이면 QQQ 대비 비용 후 위험조정 성과가 개선된다",
              "mechanism": "현금수익 캐리 + 변화점·자기흥분 급락 군집 때만 하방 꼬리 축소",
              "spec": {"core": "QQQ", "cash_annual": CASH_ANNUAL, "stress_q": 0.95, "hedge_frac": 0.5, "hold_days": 5,
                       "primary": "hedge50_q95_cash3.5", "grid": "hedge{0.5,1.0} x q{0.90,0.95} + 무헤지"}},
    "H0006": {"name": "시장중립 횡단면 멀티팩터 롱숏",
              "statement": "유동 상위200 에서 12-1 모멘텀·낮은 Yang-Zhang 변동성·Amihud 유동성·52주 고가 근접의 복합순위 상하위 15% 를 달러·QQQ베타 중립으로 월 1회 롱숏하면 비용 후 시장중립 알파가 있다",
              "mechanism": "다중 프리미엄(모멘텀·저변동·유동성·신고가 앵커링)의 분산 결합",
              "spec": {"universe_top": 200, "frac": 0.15, "rebalance_days": 21, "neutral": "dollar+QQQ beta(252d)", "borrow_bp": 50,
                       "primary": "composite_monthly", "grid": "monthly/biweekly + 단일팩터 4"}},
    "H0007": {"name": "칼만 공적분 페어 평균회귀",
              "statement": "유동 상위100 에서 63거래일마다 과거 252일만으로 Engle-Granger 선별한 쌍을 칼만 헷지비 OU s-score(|s|>1.75 진입,<0.3 청산,>3.5 손절)로 거래하면 비용 후 양의 수익이다",
              "mechanism": "공적분 스프레드의 평균회귀, 시변 헷지비로 구조 변화 추적",
              "spec": {"universe_top": 100, "select_every": 63, "formation": 252, "enter": 1.75, "exit": 0.3, "stop": 3.5, "max_pairs": 10,
                       "primary": "kalman_e1.75", "grid": "kalman e{1.5,1.75,2.0}, ols e1.75, kalman stop3.0"}},
    "H0008": {"name": "퍼지드 메타라벨링(추세+상대강도)",
              "statement": "추세+QQQ 대비 상대강도 1차 신호의 거래순수익>0 확률을 퍼지·엠바고 롤링 L2 로지스틱 메타라벨러(Hurst·순열엔트로피·YZ변동성·거래량급증·QQQ국면)로 예측해 보정확률로 사이징하면 규칙만 대비 개선된다",
              "mechanism": "1차 신호의 성공 조건을 2차 모형이 필터링·사이징(López de Prado)",
              "spec": {"universe_top": 200, "hold_days": 21, "embargo": 5, "min_train": 600, "features": ["hurst", "perm_entropy", "yz_vol", "volume_surge", "qqq_regime"],
                       "primary": "meta_prob_size", "comparator": "rules_only_EW", "grid": "prob size, p>0.55 EW, p>0.50 EW, rules only"}},
    "H0009": {"name": "동적 위험예산 QQQ/MNQ 추세+변동성 타깃",
              "statement": "QQQ 추세 점수와 변동성 타깃(무레버 cap=1.0, 선물 cap=1.5·futures_risk 손실예산·증거금 60% 제약)으로 노출을 조절하고 유휴현금에 SGOV 수익을 얹으면 QQQ 대비 낙폭이 줄고 위험조정 성과가 개선된다",
              "mechanism": "변동성 군집 때 노출 축소, 추세 약화 때 현금화, 현금 캐리",
              "spec": {"target_vols": [0.10, 0.15, 0.20], "caps": [1.0, 1.5], "trend": "SMA100/SMA200/12M", "primary": "unlev_tv15_trend",
                       "secondary_primary": "fut_tv15_trend", "futures_px_ratio": 40.0, "cash_annual": CASH_ANNUAL}},
}


def register_all(record: bool, log=print) -> dict:
    """가설을 데이터를 보기 전에 alpha_factory 에 등록(proposed→specified). 이미 있으면 재사용."""
    import alpha_factory as af
    ids = {}
    if not record:
        return {k: k for k in HYPS}
    for k, d in HYPS.items():
        try:
            h = af.propose(d["statement"], "human")
        except af.DuplicateHypothesis:
            h = next(x for x in af.load() if af._norm(x["statement"]) == af._norm(d["statement"]))
            log(f"{k} 이미 등록: {h['id']}")
        if h.get("status") == "proposed":
            h["name"], h["mechanism"] = d["name"], d["mechanism"]
            af.register_spec(h, {**d["spec"], "code": "scripts/quant_alpha_lab_v2.py", "lag": LAG, "holdout_frac": HOLDOUT_FRAC,
                                 "one_way_cost": ONE_WAY, "protocol": "사전고정: 변종 격자·주 변종·홀드아웃 25%·1회 열람"}, "human:quant_alpha_lab_v2")
        ids[k] = h["id"]
        d["hid"] = h["id"]
    return ids


# ----------------------------------------------------------------------------- 평가 본체

def evaluate(P: dict, top: int, out: Path, record: bool, holdout_dir: Path, log=print) -> dict:
    t0 = time.time()
    ids = register_all(record, log)
    for k, d in HYPS.items():
        d["hid"] = ids[k]
    C = P["close"].to_numpy(float)
    T, M = C.shape
    R = np.vstack([np.full((1, M), np.nan), C[1:] / C[:-1] - 1.0])
    qc = P["qqq"]["close"].to_numpy(float)
    qr = np.concatenate([[0.0], qc[1:] / qc[:-1] - 1.0])
    s0 = WINDOW + 1 + LAG
    qg, qt, qs = sim_exposure(qr, np.ones(T), 0.0)
    qq = (qg, qt, qs)
    qlast = qc[-700:]
    hd = Path(holdout_dir)
    results = {}
    cash35, cash0 = np.full(T, CASH_DAILY), np.zeros(T)

    # ---- H0005
    score = stress_score(qc)
    log(f"stress score {time.time() - t0:.0f}s")
    v5 = {}
    for q in (0.95, 0.90):
        fl = stress_flag(score, q)
        for fr_ in (0.5, 1.0):
            e = hedge_exposure(fl, fr_)
            v5[f"hedge{int(fr_ * 100)}_q{int(q * 100)}_cash3.5"] = sim_exposure(qr, e, cash35)
    v5["no_hedge_cash3.5"] = sim_exposure(qr, np.ones(T), cash35)
    v5["_cash0"] = sim_exposure(qr, hedge_exposure(stress_flag(score, 0.95), 0.5), cash0)
    results["H0005"] = run_hypothesis("H0005", HYPS["H0005"], v5, "hedge50_q95_cash3.5", "qqq", s0, P, qq,
                                      lambda x: stress_score(x), qlast, record, hd, log=log)
    results["H0005"]["cash_note"] = "현금 3.5% 고정: 2016~2021 실제 단기금리(~0~2%)보다 높아 과대. cash0 기준선 bench_cash0 참조"
    log(f"H0005 {time.time() - t0:.0f}s")

    # ---- H0009
    v9 = {}
    for tv in (0.10, 0.15, 0.20):
        for tr in (True, False):
            v9[f"unlev_tv{int(tv * 100)}_{'trend' if tr else 'notrend'}"] = sim_exposure(qr, risk_budget_exposure(qc, tv, 1.0, tr), cash35)
            v9[f"fut_tv{int(tv * 100)}_{'trend' if tr else 'notrend'}"] = sim_exposure(qr, risk_budget_exposure(qc, tv, 1.5, tr, 40.0), cash35)
    v9["_cash0"] = sim_exposure(qr, risk_budget_exposure(qc, 0.15, 1.0, True), cash0)
    results["H0009"] = run_hypothesis("H0009", HYPS["H0009"], v9, "unlev_tv15_trend", "qqq", s0, P, qq,
                                      lambda x: risk_budget_exposure(x, 0.15, 1.0, True), qlast, record, hd,
                                      extra_primaries=("fut_tv15_trend",), log=log)
    e_f = risk_budget_exposure(qc, 0.15, 1.5, True, 40.0)
    results["H0009"]["futures_primary"] = {"name": "fut_tv15_trend", "max_exposure": float(np.nanmax(e_f)),
                                           "max_margin_use": margin_use(qc, e_f, 40.0),
                                           "stats_net_1x": qre.perf_stats(net_returns(*(np.asarray(a)[slice(s0, T)] for a in v9["fut_tv15_trend"]))),
                                           "stats_net_2x": qre.perf_stats(net_returns(*(np.asarray(a)[slice(s0, T)] for a in v9["fut_tv15_trend"]), 2.0)),
                                           "note": "선물 변종은 가설 안의 보조 계열: 홀드아웃은 같은 1회 열람 사건에서 서술만(별도 열람 없음). 조달비용=현금금리, 롤·베이시스·MNQ 틱 미반영"}
    log(f"H0009 {time.time() - t0:.0f}s")

    # ---- H0006
    cols = sorted({int(j) for j in range(M)})
    F = build_factor_panel(P, cols)
    log(f"factors {time.time() - t0:.0f}s")
    Rq = np.hstack([np.nan_to_num(R, nan=0.0), qr[:, None]])
    v6 = {}
    allf = ("mom", "yz", "liq", "hi52")
    for nm, (step, fac) in {"composite_monthly": (21, allf), "composite_biweekly": (10, allf), "mom_only": (21, ("mom",)),
                            "lowvol_only": (21, ("yz",)), "liquidity_only": (21, ("liq",)), "hi52_only": (21, ("hi52",))}.items():
        sch = ls_schedule(P, F, R, qr, 200, step, 0.15, fac)
        v6[nm] = sim_weights(Rq, sch)
    sig_o = P["qqq"]["open"].to_numpy(float)[-700:]
    sig_h, sig_l = P["qqq"]["high"].to_numpy(float)[-700:], P["qqq"]["low"].to_numpy(float)[-700:]
    sig_v = P["qqq"]["volume"].to_numpy(float)[-700:]

    def f6(x):
        n = len(x)
        f = asset_factors(sig_o[:n], sig_h[:n], sig_l[:n], x, sig_v[:n])
        return sum(np.nan_to_num(f[k]) * FACTOR_SIGN[k] for k in f)
    results["H0006"] = run_hypothesis("H0006", HYPS["H0006"], v6, "composite_monthly", "zero", s0, P, qq, f6, qlast, record, hd, log=log)
    ev6 = slice(s0, T)
    results["H0006"]["market_neutral"] = regression_stats(net_returns(*(np.asarray(a)[ev6] for a in v6["composite_monthly"])), net_returns(qg[ev6], qt[ev6], qs[ev6]))
    results["H0006"]["market_neutral_2x_cost"] = regression_stats(net_returns(*(np.asarray(a)[ev6] for a in v6["composite_monthly"]), 2.0), net_returns(qg[ev6], qt[ev6], qs[ev6]))
    results["H0006"]["note"] = "비교 기준 현금 0%·대차 50bp. 생존편향: 현재 상장 종목만 → 숏 레그에서 상장폐지 대박락 누락(숏 과소평가), 롱 레그 생존 승자 편향(롱 과대평가)"
    log(f"H0006 {time.time() - t0:.0f}s")

    # ---- H0007
    cache = {}
    v7, npairs = {}, None
    for nm, (kal, en, sp_) in {"kalman_e1.75": (True, 1.75, 3.5), "kalman_e1.5": (True, 1.5, 3.5), "kalman_e2.0": (True, 2.0, 3.5),
                               "ols_e1.75": (False, 1.75, 3.5), "kalman_e1.75_stop3.0": (True, 1.75, 3.0)}.items():
        sch, npairs_i = pairs_schedule(P, R, 100, kal, en, 0.3, sp_, cache=cache)
        v7[nm] = sim_weights(np.nan_to_num(R, nan=0.0), sch)
        npairs = npairs if npairs is not None else npairs_i
    qx = P["qqq"]["open"].to_numpy(float)[-700:]

    def f7(x):
        n = len(x)
        s = pair_spread_s(np.log(x), np.log(qx[:n]), 60, True, 0.0, 1.0)
        return ou_positions(s)
    results["H0007"] = run_hypothesis("H0007", HYPS["H0007"], v7, "kalman_e1.75", "zero", s0, P, qq, f7, qlast, record, hd, log=log)
    results["H0007"]["pairs_selected_per_window"] = {"mean": float(np.mean(npairs)), "min": int(np.min(npairs)), "max": int(np.max(npairs)), "windows": len(npairs)}
    results["H0007"]["market_regression"] = regression_stats(net_returns(*(np.asarray(a)[ev6] for a in v7["kalman_e1.75"])), net_returns(qg[ev6], qt[ev6], qs[ev6]))
    results["H0007"]["note"] = "비교 기준 0%. 선별 300 후보 쌍 다중검정 → 허위 공적분 가능. 대차 50bp(어려운 차입은 더 비쌈): 2x/3x 비용 참조"
    log(f"H0007 {time.time() - t0:.0f}s")

    # ---- H0008
    scheds, first_ready, mstats = meta_schedules(P, F, R, qc, 200, log=log)
    log(f"meta {time.time() - t0:.0f}s {mstats}")
    if first_ready is None:
        results["H0008"] = {"hid": HYPS["H0008"]["hid"], "gauntlet": {"passed": False, "reasons": ["메타 학습 표본 부족: 거래 없음"]}, "meta_stats": mstats}
    else:
        Rz = np.nan_to_num(R, nan=0.0)
        v8 = {nm: sim_weights(Rz, {i: w for i, w in sc.items() if i >= first_ready}) for nm, sc in scheds.items()}
        s8 = first_ready + 1 + LAG
        def f8(x):
            n = len(x)
            r = np.concatenate([[0.0], x[1:] / x[:-1] - 1])
            out = np.full(n, np.nan)
            for t in range(WINDOW, n):
                if (t - WINDOW) % 20 == 0:
                    f = event_features(r, np.full(n, 0.01), np.full(n, 1.0) * 1e6, x, t)
                    out[t] = f[0] + f[1] + f[4]
            return pd.Series(out).ffill().to_numpy()
        results["H0008"] = run_hypothesis("H0008", HYPS["H0008"], v8, "meta_prob_size", "rules_only_EW", s8, P, qq, f8, qlast, record, hd, log=log)
        results["H0008"]["meta_stats"] = mstats
        results["H0008"]["note"] = "평가 시작은 메타 학습 가능 시점. 비교: 규칙만(균등가중 1차 신호) — 현금 수익 0 동일 가정. 라벨 결측(상폐·결측) 표본은 제외"
    log(f"H0008 {time.time() - t0:.0f}s")

    import experiments
    res = {"schema_version": SCHEMA_VERSION, "ts": datetime.now().isoformat(timespec="seconds"),
           "config": {"top": top, "lag_days": LAG, "one_way_cost": ONE_WAY, "cost_mults": list(COST_MULTS), "borrow_annual": BORROW_ANNUAL,
                      "cash_annual": CASH_ANNUAL, "holdout_frac": HOLDOUT_FRAC, "n_days": T, "n_symbols": M, "record": record,
                      "dates": [str(P["_dates"][0].date()), str(P["_dates"][-1].date())]},
           "limitations": [
               "생존편향: 현재 상장 종목만(상장폐지·거래정지 손실 없음) → 롱 수익 과대, 숏 레그 손실 과소 가능",
               "조정주가·고정 비용 모델(편도 0.15%, 시장충격·호가 미반영). 대차는 연 50bp 고정(어려운 차입 미반영)",
               "SGOV 현금수익 연 3.5% 고정 = 2016~2021 저금리기에 과대. cash0 기준선 병기",
               "홀드아웃 25% 구간은 이전 H1~H4 평가·Part A 에서 시장 수준으로 이미 본 적 있음(이 전략들에는 처음). 가설별 1회 열람",
               "변종 격자는 등록 시 고정했으나, 사전 모수(63일·252일·1.75·15% 등)를 정하는 동안 같은 시장 데이터를 본 적이 있다",
               "선물(MNQ) 변종은 QQQ 수익으로 프록시(롤·베이시스·틱·실제 증거금 변동 미반영)",
           ],
           "hypotheses": results, "experiments_summary": experiments.summary(), "runtime_sec": round(time.time() - t0, 1)}
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=200)
    ap.add_argument("--out", default=str(ROOT / "data" / "research" / "alpha_lab_v2_result.json"))
    ap.add_argument("--no-record", action="store_true", help="장부 기록 없이 시험(홀드아웃 로그는 임시 폴더)")
    ap.add_argument("--smoke", action="store_true", help="개발구간만 잘라 오류 점검(홀드아웃 비열람, 장부 무기록)")
    ap.add_argument("--max-files", type=int, default=None)
    a = ap.parse_args(argv)
    record = not (a.no_record or a.smoke)
    hd = ROOT / "data" / "research"
    out = Path(a.out)
    if not record:
        import tempfile
        hd = Path(tempfile.mkdtemp(prefix="holdout_dry_"))
        if a.smoke:
            out = hd / "smoke.json"
    P = load_data(ROOT / "market_data" / "daily", ROOT / "market_data" / "symbols.csv", a.top, a.max_files, dev_only=a.smoke)
    res = evaluate(P, a.top, out, record, hd)
    for k, h in res["hypotheses"].items():
        ps = h.get("primary_stats", {}).get("net_1x", {})
        print(k, h.get("name"), f"CAGR {ps.get('cagr', 0):+.1%} Sh {ps.get('sharpe', 0):.2f} MDD {ps.get('mdd', 0):.1%}",
              "PASS" if h["gauntlet"]["passed"] else "FAIL " + "; ".join(h["gauntlet"]["reasons"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
