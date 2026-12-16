"""실데이터(market_data/daily) 엄격 인과·OOS 평가. 네트워크·주문·장부 접근 없음(읽기 전용 + 연구 기록 파일만 갱신).

비교(다년, 월 1회 재조정, 왕복 0.3% = 매매 1단위당 편도 0.15%):
  RMT 디노이즈+Ledoit-Wolf HRP / Black-Litterman / CVaR 최소화 / 1/N / QQQ 보유.
가설 4개를 alpha_factory 생명주기(제안→명세→룩어헤드→gauntlet)로 끝까지 돌린다(통과·기각 모두 기록):
  H1 RMT-HRP 변동성관리, H2 엔트로피 필터 모멘텀, H3 Hawkes 게이트 평균회귀, H4 레짐(HMM/BOCPD)+물리 필터 스택.
인과 규약: 시점 i 종가까지의 정보로 정한 비중은 i+1 종가에 체결되고 i+2 일 수익부터 먹는다(LAG).
한계: 상장폐지 종목이 없는 '현재 상장' 데이터(생존편향), 시가총액 없음(거래대금 가중으로 대체), 현금 수익 0.
사용: python scripts/quant_real_eval.py [--top 200 | --full] [--out data/research/real_eval_result.json] [--no-record]
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
from quant_core import physics_econophysics as phy  # noqa: E402
from quant_core import portfolio_opt as po  # noqa: E402
from quant_core import stat_econometrics as sta  # noqa: E402
from quant_core import validation_lab as vl  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ONE_WAY_COST = 0.0015            # 왕복 0.3% → 매매 단위(편도)당 0.15%
COST_MULTS = (0.5, 1.0, 2.0, 3.0)
LAG = 1                          # 결정 i → 체결 i+1 종가 → 수익 i+2
WINDOW = 252
REBAL = 21
HOLDOUT_FRAC = 0.2
MAX_W = 0.05
SCHEMA_VERSION = 1


# ----------------------------------------------------------------------------- 데이터

def _read_one(path: Path):
    try:
        df = pd.read_csv(path, usecols=["time", "close", "volume"], index_col=0)
    except (OSError, ValueError, EOFError, gzip.BadGzipFile):
        return None
    df.index = pd.to_datetime(df.index, errors="coerce")
    df = df[df.index.notna()]
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df


def load_panel(daily_dir: Path, symbols_csv: Path | None = None, benchmark: str = "QQQ", max_files: int | None = None):
    """(close, dvol, qqq_close) 반환. ETF 는 유니버스에서 제외(QQQ 벤치마크만 따로). 기준 달력 = QQQ."""
    daily_dir = Path(daily_dir)
    etf = set()
    if symbols_csv and Path(symbols_csv).exists():
        s = pd.read_csv(symbols_csv, on_bad_lines="skip")
        etf = set(s.loc[s["etf"].astype(str) == "True", "symbol"].astype(str))
    bm = _read_one(daily_dir / f"{benchmark}_.csv.gz")
    if bm is None or bm.empty:
        raise FileNotFoundError(f"{benchmark} 일봉이 없다")
    cal = bm.index
    closes, dvols = {}, {}
    files = sorted(daily_dir.glob("*_.csv.gz"))
    for f in files[:max_files] if max_files else files:
        sym = f.name[: -len("_.csv.gz")]
        if sym in etf or sym == benchmark:
            continue
        df = _read_one(f)
        if df is None or len(df) < WINDOW + 60:
            continue
        df = df.reindex(cal)
        c = df["close"].where(df["close"] > 0)
        closes[sym] = c
        dvols[sym] = c * df["volume"]
    close = pd.DataFrame(closes, index=cal)
    dvol = pd.DataFrame(dvols, index=cal)
    return close, dvol, bm["close"].astype(float)


# ----------------------------------------------------------------------------- 성과 지표

def perf_stats(r) -> dict:
    r = np.asarray(r, float)
    if len(r) < 2:
        return {"cagr": 0.0, "vol": 0.0, "sharpe": 0.0, "mdd": 0.0, "total": 0.0, "n": int(len(r))}
    eq = np.cumprod(1 + r)
    years = len(r) / 252.0
    cagr = float(eq[-1] ** (1 / years) - 1) if eq[-1] > 0 else -1.0
    sd = float(r.std(ddof=1))
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    return {"cagr": cagr, "vol": sd * math.sqrt(252), "sharpe": float(r.mean() / sd * math.sqrt(252)) if sd > 1e-15 else 0.0,
            "mdd": float((eq / peak - 1).min()), "total": float(eq[-1] - 1), "n": int(len(r))}


def cost_matrix(gross, turnover, one_way: float = ONE_WAY_COST, mults=COST_MULTS) -> dict:
    """비용 배수별 순성과. net = gross - 배수 * 편도비용 * 회전율(합|Δw|). 배수가 클수록 순수익은 줄어든다."""
    g, to = np.asarray(gross, float), np.asarray(turnover, float)
    return {str(m): perf_stats(g - to * one_way * m) for m in mults}


def yearly_returns(r, dates) -> dict:
    s = pd.Series(np.asarray(r, float), index=pd.DatetimeIndex(dates))
    return {str(y): float((1 + g).prod() - 1) for y, g in s.groupby(s.index.year)}


def rolling_vs_bench(r, bench, years: int = 3) -> dict:
    """다년 롤링 복리 초과수익(전략-벤치) 분포. 창 = years*252 일, 21 일 간격."""
    r, b = np.asarray(r, float), np.asarray(bench, float)
    w = years * 252
    ex = []
    for e in range(w, len(r) + 1, 21):
        ex.append(float(np.prod(1 + r[e - w:e]) - np.prod(1 + b[e - w:e])))
    if not ex:
        return {"windows": 0, "hit_rate": None, "median_excess": None}
    return {"windows": len(ex), "hit_rate": float(np.mean(np.array(ex) > 0)), "median_excess": float(np.median(ex))}


# ----------------------------------------------------------------------------- 시뮬레이터

def simulate(R: np.ndarray, schedule: dict, one_way: float = ONE_WAY_COST):
    """R (T,M) 일수익(NaN→0). schedule {결정일 i: 목표비중(M,)}. 결정 i → i+1+LAG 부터 수익.
    반환 gross(T), turnover(T: 합|Δw|, 체결 직전 표류 비중 대비). 비용은 gross 에서 따로 뺀다(선형)."""
    R = np.asarray(R, float)
    cols = sorted({int(j) for w in schedule.values() for j in np.flatnonzero(np.asarray(w, float))})
    R = np.nan_to_num(R[:, cols], nan=0.0, posinf=0.0, neginf=0.0)
    T, M = R.shape
    eff = {}
    for i, w in schedule.items():
        t = i + 1 + LAG
        if t < T:
            eff[t] = np.asarray(w, float)[cols]
    gross, turn = np.zeros(T), np.zeros(T)
    cur = np.zeros(M)
    for t in range(T):
        if t in eff:
            turn[t] = float(np.abs(eff[t] - cur).sum())
            cur = eff[t].copy()
        pr = float(cur @ R[t])
        gross[t] = pr
        if abs(1 + pr) > 1e-12:
            cur = cur * (1 + R[t]) / (1 + pr)
    return gross, turn


# ----------------------------------------------------------------------------- 유니버스·비중 산출기

def pick_universe(ret_win: np.ndarray, price: np.ndarray, dv: np.ndarray, n_top: int, min_price: float = 5.0):
    """인과 유니버스: 직전 WINDOW 일 수익률 결측 없음 + 현재가≥5 + 직전 60일 평균 거래대금 상위 n_top. 열 인덱스 반환."""
    ok = ~np.isnan(ret_win).any(axis=0) & (price >= min_price) & ~np.isnan(dv)
    idx = np.where(ok)[0]
    if len(idx) == 0:
        return idx
    order = np.argsort(-dv[idx], kind="stable")
    return np.sort(idx[order[:n_top]])


def _cap(w: np.ndarray, cap: float = MAX_W, it: int = 20) -> np.ndarray:
    w = np.clip(np.asarray(w, float), 0, None)
    if w.sum() <= 0:
        return np.full(len(w), 1.0 / len(w))
    w = w / w.sum()
    cap = max(cap, 1.0 / len(w))
    for _ in range(it):
        over = w > cap
        if not over.any():
            break
        ex = (w[over] - cap).sum()
        w[over] = cap
        room = ~over
        if room.sum() == 0 or w[room].sum() <= 0:
            break
        w[room] += ex * w[room] / w[room].sum()
    return w / w.sum()


def rmt_lw_cov(X: np.ndarray) -> np.ndarray:
    """RMT 디노이즈 공분산에 Ledoit-Wolf 축소계수(단위행렬 타깃)를 얹는다."""
    _, delta = po.ledoit_wolf(X)
    c = po.rmt_clean_cov(X)
    mu = float(np.trace(c) / len(c))
    return (1 - delta) * c + delta * mu * np.eye(len(c))


def w_hrp_rmt(X, **_):
    return po.hrp_weights(rmt_lw_cov(X))


def w_hrp_lw(X, **_):
    return po.hrp_weights(po.ledoit_wolf(X)[0])


def w_eq(X, **_):
    return np.full(X.shape[1], 1.0 / X.shape[1])


def w_cvar(X, **_):
    try:
        return _cap(po.cvar_optimize(X, alpha=0.95, max_weight=MAX_W)["weights"])
    except ValueError:
        return w_eq(X)


def w_bl(X, dvw=None, mom=None, delta: float = 2.5, **_):
    """BL: 균형 = 거래대금 가중(시총 대체), 뷰 = 12-1 모멘텀 z 점수(일 3bp/표준편차)."""
    n = X.shape[1]
    cov = po.ledoit_wolf(X)[0]
    wm = np.full(n, 1.0 / n) if dvw is None else np.asarray(dvw, float) / np.sum(dvw)
    P = np.eye(n)
    pi = delta * cov @ wm
    z = np.zeros(n) if mom is None else (mom - mom.mean()) / (mom.std() + 1e-12)
    Q = pi + 0.0003 * z
    om = np.diag(0.05 * np.diag(cov))
    mu, cp = po.black_litterman(cov, wm, risk_aversion=delta, tau=0.05, P=P, Q=Q, Omega=om)
    raw = np.linalg.solve(cp + 1e-10 * np.eye(n), mu) / delta
    return _cap(raw)


def build_schedule(close, dvol, n_top, weight_fn, start: int = WINDOW, step: int = REBAL, end: int | None = None):
    """월간(REBAL 일) 재조정 일정. 반환 (schedule, 유니버스 크기 목록). 모든 입력은 결정일 i 이하 자료만."""
    C = close.to_numpy(float)
    D = dvol.to_numpy(float)
    ret = C[1:] / C[:-1] - 1.0
    ret = np.vstack([np.full((1, C.shape[1]), np.nan), ret])
    T, M = C.shape
    sched, sizes = {}, []
    for i in range(start, (end or T) - 1, step):
        win = ret[i - WINDOW + 1: i + 1]
        dv = np.nanmean(D[i - 59: i + 1], axis=0)
        u = pick_universe(win, C[i], dv, n_top)
        if len(u) < 20:
            continue
        X = win[:, u]
        mom = (C[i - 21, u] / C[i - 252 + 1, u] - 1.0) if i - 252 + 1 >= 0 else None
        w_u = weight_fn(X, dvw=dv[u], mom=mom, C=C, i=i, u=u, ret=ret)
        w = np.zeros(M)
        w[u] = w_u
        sched[i] = w
        sizes.append(len(u))
    return sched, sizes


# ----------------------------------------------------------------------------- 시장 신호(전부 인과, QQQ 기준)

def _lag_ewma_vol(r: np.ndarray) -> np.ndarray:
    v = sta.ewma_vol(r)
    out = np.empty_like(v)
    out[0] = np.nan
    out[1:] = v[:-1]
    return out


def market_signals(close_q, refit: int = 63, min_hist: int = 252, step: int = 5) -> dict:
    """시점 t 의 값은 close_q[:t+1] 만 쓴다(refit·step 은 절대 인덱스 기준이라 잘라도 동일). 키별 길이 T 배열.
    hmm_stress: 최대분산 상태의 필터 확률, cp: BOCPD 변화확률 5일 평균, pe_hi: 순열엔트로피 무질서 플래그,
    hurst: 직전 252일 DFA, hawkes_hi: Hawkes 강도 상위 플래그."""
    x = np.asarray(close_q, float)
    T = len(x)
    r = np.zeros(T)
    r[1:] = x[1:] / x[:-1] - 1
    nan = np.full(T, np.nan)
    out = {"hmm_stress": nan.copy(), "cp": nan.copy(), "pe_hi": nan.copy(), "hurst": nan.copy(), "hawkes_hi": nan.copy()}
    if T < min_hist + 2:
        return out
    # HMM: 절대 인덱스 refit, 과거만으로 적합, 이후 refit 구간은 같은 모수로 전방 필터
    for k in range(min_hist, T, refit):
        lo = max(1, k - 1000)
        m = sta.gaussian_hmm_fit(r[lo:k], 3, 40, seed=0)
        post = sta.hmm_filter_posterior(m, r[lo:min(k + refit, T)])
        hi = int(np.argmax(m["var"]))
        out["hmm_stress"][k:min(k + refit, T)] = post[k - lo:, hi]
    # BOCPD (표준화 입력은 시차 EWMA 변동성)
    lv = _lag_ewma_vol(r)
    z = np.where(np.isfinite(lv) & (lv > 0), r / np.where(lv > 0, lv, 1), 0.0)
    cp = sta.bocpd(z)
    out["cp"] = pd.Series(cp).rolling(5, min_periods=1).mean().to_numpy().copy()
    out["cp"][:min_hist] = np.nan
    # PE / Hurst / Hawkes: step 마다 갱신 후 유지
    events = np.where(np.isfinite(lv) & (r < -1.5 * lv), 1.0, 0.0)
    pe = np.full(T, np.nan)
    hp = np.full(T, np.nan)
    lam = np.full(T, np.nan)
    hk_par = None
    for t in range(min_hist, T):
        if (t - min_hist) % step == 0:
            pe[t] = phy.permutation_entropy(r[t - 59: t + 1], order=3, delay=1)
            hp[t] = phy.dfa_hurst(r[t - WINDOW + 1: t + 1])
        if (t - min_hist) % refit == 0 and t >= 504:
            try:
                hk_par = phy.hawkes_fit(events[max(0, t - 756): t + 1])
            except Exception:           # noqa: BLE001  적합 실패 → 게이트 없음
                hk_par = None
        if hk_par is not None and t - min_hist >= 0 and (t - min_hist) % step == 0:
            ev = events[: t + 1]
            lam[t] = float(phy.hawkes_intensity(ev, hk_par["mu"], hk_par["alpha"], hk_par["beta"])[-1])
    pe, hp, lam = (pd.Series(a).ffill().to_numpy().copy() for a in (pe, hp, lam))
    out["hurst"] = hp
    pe_s = pd.Series(pe)
    thr = pe_s.rolling(504, min_periods=126).quantile(0.8)
    out["pe_hi"] = np.where(np.isfinite(pe) & thr.notna(), (pe_s > thr).astype(float), np.nan)
    lam_s = pd.Series(lam)
    lthr = lam_s.rolling(504, min_periods=126).quantile(0.9)
    out["hawkes_hi"] = np.where(np.isfinite(lam) & lthr.notna(), (lam_s > lthr).astype(float), np.nan)
    out["_lam"] = lam
    return out


def exposure_from_signals(sig: dict, regime=False, physics=False, hawkes=False) -> np.ndarray:
    """신호 → 노출 배율(0.2~1, 0.1 단위). 값 t 는 close[:t+1] 정보. 결측은 중립(1)."""
    T = len(sig["cp"])
    e = np.ones(T)
    if regime:
        hs = np.nan_to_num(sig["hmm_stress"], nan=0.0)
        cp = np.nan_to_num(sig["cp"], nan=0.0)
        e *= np.clip(1 - hs, 0.25, 1.0) * (1 - 0.5 * np.clip(cp, 0, 1))
    if physics:
        e *= np.where(np.nan_to_num(sig["pe_hi"], nan=0.0) > 0.5, 0.5, 1.0)
        e *= np.where(np.nan_to_num(sig["hurst"], nan=0.5) < 0.45, 0.75, 1.0)
    if hawkes:
        e *= np.where(np.nan_to_num(sig["hawkes_hi"], nan=0.0) > 0.5, 0.5, 1.0)
    return np.round(np.clip(e, 0.2, 1.0) * 10) / 10


def weekly_hold(e: np.ndarray, step: int = 5, start: int = 0) -> np.ndarray:
    out = np.ones(len(e))
    cur = 1.0
    for t in range(len(e)):
        if t >= start and (t - start) % step == 0:
            cur = e[t]
        out[t] = cur
    return out


def vol_target_exposure(base_gross: np.ndarray, target: float, start: int = 0) -> np.ndarray:
    """전략 자체 EWMA 변동성(시차 1일)으로 target(연율)에 맞춘 노출 상한 1(레버리지 없음). 값 t 는 base[:t] 만 사용."""
    v = sta.ewma_vol(np.asarray(base_gross, float)) * math.sqrt(252)
    lag = np.concatenate([[np.nan], v[:-1]])
    e = np.where(np.isfinite(lag) & (lag > 1e-9), np.minimum(1.0, target / np.where(lag > 1e-9, lag, 1)), 1.0)
    e = np.round(np.clip(e, 0.2, 1.0) * 10) / 10
    e[:start] = 1.0
    return e


def apply_exposure(gross, turn, e, delay: int = LAG + 1):
    """노출 배율 e(t: 정보시점) 를 delay 일 늦춰 적용. 반환 (gross', turn'). 노출 변화량만큼 회전율을 더한다(현금 수익 0)."""
    g, tr = np.asarray(gross, float), np.asarray(turn, float)
    ee = np.concatenate([np.ones(delay), np.asarray(e, float)[:-delay]]) if delay > 0 else np.asarray(e, float)
    prev = np.concatenate([[ee[0]], ee[:-1]])
    return ee * g, ee * tr + np.abs(ee - prev)


# ----------------------------------------------------------------------------- 가설별 변종 생성

def _xs_signal_schedule(close, dvol, n_top, pick_fn, step, start=WINDOW):
    """횡단면 선택형. pick_fn(win_ret, C, i, u) -> 선택된 u 내 위치 배열(동일가중)."""
    C = close.to_numpy(float)
    D = dvol.to_numpy(float)
    ret = np.vstack([np.full((1, C.shape[1]), np.nan), C[1:] / C[:-1] - 1.0])
    T, M = C.shape
    sched = {}
    for i in range(start, T - 1, step):
        win = ret[i - WINDOW + 1: i + 1]
        u = pick_universe(win, C[i], np.nanmean(D[i - 59: i + 1], axis=0), n_top)
        if len(u) < 20:
            continue
        sel = pick_fn(win[:, u], C, i, u)
        if len(sel) == 0:
            continue
        w = np.zeros(M)
        w[u[sel]] = 1.0 / len(sel)
        sched[i] = w
    return sched


def momentum_picker(lookback: int, skip: int, pe_win: int | None, pe_q: float | None, top_frac: float = 0.2):
    def pick(wr, C, i, u):
        a, b = i - lookback, i - skip
        mom = C[b, u] / C[a, u] - 1.0
        cand = np.arange(len(u))
        if pe_win is not None and pe_q is not None:
            pe = np.array([phy.permutation_entropy(wr[-pe_win:, j], order=3, delay=1) for j in range(len(u))])
            thr = np.nanquantile(pe, pe_q)
            cand = cand[pe <= thr]
        if len(cand) < 5:
            return np.array([], int)
        k = max(5, int(round(len(cand) * top_frac)))
        order = cand[np.argsort(-mom[cand], kind="stable")]
        return order[:k]
    return pick


def reversal_picker(lookback: int, skip: int, frac: float = 0.2):
    def pick(wr, C, i, u):
        a, b = i - lookback, i - skip
        rr = C[b, u] / C[a, u] - 1.0
        k = max(5, int(round(len(u) * frac)))
        return np.argsort(rr, kind="stable")[:k]
    return pick


# ----------------------------------------------------------------------------- 평가 본체

def _stat_row(g, to, bench, mults=COST_MULTS):
    net = g - to * ONE_WAY_COST
    return {"net_1x": perf_stats(net), "gross": perf_stats(g), "annual_turnover": float(to.sum() / (len(to) / 252.0)),
            "cost_matrix": cost_matrix(g, to, ONE_WAY_COST, mults)}


def part_a(close, dvol, qqq, n_top, s0):
    """무조정 비교(전체 구간, 모든 전략 동일 일정·비용)."""
    R = np.vstack([np.full((1, close.shape[1]), np.nan), close.to_numpy(float)[1:] / close.to_numpy(float)[:-1] - 1.0])
    qr = np.concatenate([[0.0], qqq.to_numpy(float)[1:] / qqq.to_numpy(float)[:-1] - 1.0])
    fns = {"RMT+LW HRP": w_hrp_rmt, "Black-Litterman": w_bl, "CVaR 최소화": w_cvar, "1/N": w_eq}
    series, rows, sizes = {}, {}, []
    for name, fn in fns.items():
        sch, sz = build_schedule(close, dvol, n_top, fn)
        g, to = simulate(R, sch)
        series[name] = (g, to)
        sizes = sz or sizes
    qsch = {WINDOW: np.array([1.0])}
    qg, qto = simulate(qr[:, None], qsch)
    series["QQQ 보유"] = (qg, qto)
    return series, qr, sizes


def sealed_gauntlet(h, net_returns, turnover, perf_matrix, excess_matrix, guard_log: Path, record: bool, factory,
                    gross_returns=None):
    """봉인 홀드아웃은 가설당 1회(guard 로그가 가설별). record=False 면 alpha_factory 장부에는 쓰지 않는다.
    net_returns 는 1x 비용 차감 순수익이다 → gross 를 명시(없으면 회전율로 복원)해 비용을 두 번 빼지 않는다."""
    g = vl.HoldoutGuard(len(net_returns), HOLDOUT_FRAC, guard_log)
    kw = dict(excess_matrix=excess_matrix, cost_bps=ONE_WAY_COST * 1e4, guard=g, n_boot=300, block=10, seed=0,
              gross_returns=gross_returns, net_of_costs=True)
    try:
        if record:
            res = factory.run_gauntlet(h, net_returns, turnover, perf_matrix, **kw)
        else:
            res = vl.gauntlet(net_returns, turnover, perf_matrix, **kw)
    except RuntimeError as e:     # 이미 열람된 홀드아웃 → 재열람 금지, 통과로 치지 않는다
        return {"checks": {}, "passed": False, "reasons": [f"홀드아웃 재열람 금지: {e}"], "n_trials": None, "error": True}
    return res


def evaluate(top: int, daily_dir: Path, symbols_csv: Path, out: Path, record: bool, max_files: int | None = None,
             holdout_dir: Path | None = None, log=print) -> dict:
    t0 = time.time()
    close, dvol, qqq = load_panel(daily_dir, symbols_csv, max_files=max_files)
    T = len(close)
    dates = close.index
    s0 = WINDOW + 1 + LAG                      # 첫 체결 수익일
    log(f"panel {close.shape} {dates[0].date()}~{dates[-1].date()} {time.time() - t0:.0f}s")
    series, qr, sizes = part_a(close, dvol, qqq, top, s0)
    ev = slice(s0, T)
    qe = qr[ev]
    edates = dates[ev]
    results = {"strategies": {}}
    for name, (g, to) in series.items():
        ge, te = g[ev], to[ev]
        row = _stat_row(ge, te, qe)
        row["yearly_net_1x"] = yearly_returns(ge - te * ONE_WAY_COST, edates)
        row["rolling3y_vs_qqq"] = rolling_vs_bench(ge - te * ONE_WAY_COST, qe - series["QQQ 보유"][1][ev] * ONE_WAY_COST)
        ex = (ge - te * ONE_WAY_COST) - (qe - series["QQQ 보유"][1][ev] * ONE_WAY_COST)
        lo, hi = vl.block_bootstrap_ci(ex, np.mean, block=10, n=500, seed=0)
        row["excess_vs_qqq_daily_mean_ci95"] = [float(lo), float(hi)]
        results["strategies"][name] = row
    log(f"part A done {time.time() - t0:.0f}s")

    # ---- 가설 (개발구간 서술통계 + 봉인 홀드아웃은 gauntlet 에서 1회) ----
    import alpha_factory as af
    R = np.vstack([np.full((1, close.shape[1]), np.nan), close.to_numpy(float)[1:] / close.to_numpy(float)[:-1] - 1.0])
    sig = market_signals(qqq.to_numpy(float))
    log(f"signals done {time.time() - t0:.0f}s")
    qnet = qe - series["QQQ 보유"][1][ev] * ONE_WAY_COST
    n_ev = len(qe)
    n_dev = len(vl.HoldoutGuard(n_ev, HOLDOUT_FRAC, Path("/dev/null")).dev_idx)
    hdir = Path(holdout_dir or (ROOT / "data" / "research"))
    hyps = {}

    def run_variants(variants: dict, primary: str):
        """variants {이름: (gross_full, turn_full)} → 평가구간 net 행렬 / 초과행렬."""
        names = list(variants)
        netm = np.column_stack([(variants[n][0][ev] - variants[n][1][ev] * ONE_WAY_COST) for n in names])
        return names, netm, netm - qnet[:, None]

    def finish(hid, statement, name, mechanism, variants, primary, signal_fn, spec):
        names, netm, exm = run_variants(variants, primary)
        pi = names.index(primary)
        gp, tp = variants[primary][0][ev], variants[primary][1][ev]
        h = None
        if record:
            try:
                h = af.propose(statement, "human")
            except af.DuplicateHypothesis:
                h = next((x for x in af.load() if af._norm(x["statement"]) == af._norm(statement)), None)
                log(f"{hid} 이미 등록된 가설: 재실행은 장부에 쓰지 않음")
        fresh = h is not None and h.get("status") == "proposed"
        look = None
        if record and fresh:
            h["name"], h["mechanism"] = name, mechanism
            h["spec"] = {**spec, "code": "scripts/quant_real_eval.py", "executed": True, "by": "human:quant_real_eval"}
            af._advance(h, "specified")
            look = af.lookahead_test(signal_fn, qqq.to_numpy(float)[-700:], h)
        else:
            look = vl_lookahead(signal_fn, qqq.to_numpy(float)[-700:])
        res = None
        if (not record) or (fresh and h["status"] == "lookahead_tested"):
            res = sealed_gauntlet(h or {"id": hid, "statement": statement}, netm[:, pi], tp, netm, exm,
                                  hdir / f"holdout_{hid}.json", record and fresh, af, gross_returns=gp)
        elif h is not None and h.get("gauntlet"):
            res = {"passed": h["gauntlet"]["passed"], "reasons": h["gauntlet"]["reasons"], "checks": {}, "n_trials": h["gauntlet"]["n_trials"],
                   "note": "이전 실행 기록 재사용(홀드아웃 재열람 금지)"}
        else:
            res = {"passed": False, "reasons": [f"룩어헤드 기각: {look}"], "checks": {}, "n_trials": None}
        dev = slice(0, n_dev)
        dev_net = netm[dev, pi]
        cp = vl.cpcv_paths_oos_sharpe(dev_net, 10, 2, purge=5, embargo=5)
        hyps[hid] = {
            "name": name, "statement": statement, "primary": primary, "variants": names, "lookahead": look,
            "dev_stats_net_1x": perf_stats(dev_net), "dev_qqq_net": perf_stats(qnet[dev]),
            "dev_cost_matrix": cost_matrix(gp[dev], tp[dev]),
            "annual_turnover": float(tp.sum() / (len(tp) / 252.0)),
            "cpcv": {"n_splits": cp["n_splits"], "n_paths": cp["n_paths"], "path_sharpe_mean": float(np.mean(cp["path_sharpe"])),
                     "path_sharpe_min": float(np.min(cp["path_sharpe"])), "share_paths_positive": float(np.mean(np.array(cp["path_sharpe"]) > 0))},
            "gauntlet": {"passed": bool(res["passed"]), "reasons": res["reasons"], "checks": res.get("checks", {}), "n_trials": res.get("n_trials")},
            "alpha_factory_status": (h or {}).get("status") if record else None,
        }
        if record and h is not None and fresh:
            h["net"] = (f"개발구간 순 Sharpe {hyps[hid]['dev_stats_net_1x']['sharpe']:.2f} vs QQQ {hyps[hid]['dev_qqq_net']['sharpe']:.2f}")[:80]
            af._upsert(h)
        log(f"{hid} done {time.time() - t0:.0f}s passed={res['passed']} {res['reasons']}")

    # H1
    v1 = {}
    sch_rmt, _ = build_schedule(close, dvol, top, w_hrp_rmt)
    g_rmt, t_rmt = simulate(R, sch_rmt)
    sch_lw, _ = build_schedule(close, dvol, top, w_hrp_lw)
    g_lw, t_lw = simulate(R, sch_lw)
    for tgt in (0.08, 0.10, 0.12, 0.15):
        e = weekly_hold(vol_target_exposure(g_rmt, tgt, start=s0), 5, s0)
        v1[f"RMT-HRP vt{int(tgt * 100)}"] = apply_exposure(g_rmt, t_rmt, e)
    v1["RMT-HRP 무타깃"] = (g_rmt, t_rmt)
    v1["LW-HRP vt10"] = apply_exposure(g_lw, t_lw, weekly_hold(vol_target_exposure(g_lw, 0.10, start=s0), 5, s0))
    finish("H1", "RMT 디노이즈 HRP 포트폴리오를 연 10% 변동성 타깃으로 관리하면 QQQ 대비 위험조정 우위가 있다",
           "RMT-HRP 변동성관리 포트폴리오", "공분산 잡음 제거+계층 분산, 변동성 군집에서 노출 축소", v1, "RMT-HRP vt10",
           lambda x: weekly_hold(vol_target_exposure(np.concatenate([[0.0], x[1:] / x[:-1] - 1]), 0.10, start=252), 5, 252),
           {"target_vol": 0.10, "rebalance_days": REBAL, "universe_top": top, "lag": LAG})

    # H2
    v2 = {}
    variants2 = {"모멘텀12-1 무필터": momentum_picker(252, 21, None, None), "모멘텀12-1 PE60<=중앙값": momentum_picker(252, 21, 60, 0.5),
                 "모멘텀12-1 PE60<=1/3": momentum_picker(252, 21, 60, 1 / 3), "모멘텀6-1 PE60<=중앙값": momentum_picker(126, 21, 60, 0.5),
                 "모멘텀12-1 PE120<=중앙값": momentum_picker(252, 21, 120, 0.5)}
    for nm, pk in variants2.items():
        v2[nm] = simulate(R, _xs_signal_schedule(close, dvol, top, pk, REBAL))
    finish("H2", "직전 60일 순열엔트로피가 중앙값 이하(질서 있는) 종목 중 12-1 모멘텀 상위 20% 를 월 1회 보유하면 QQQ 를 비용 후 이긴다",
           "엔트로피 필터 모멘텀", "질서 있는 가격 경로의 추세 지속(Bandt-Pompe 순열 엔트로피)", v2, "모멘텀12-1 PE60<=중앙값",
           lambda x: np.nan_to_num(np.array([phy.permutation_entropy(x[max(0, t - 59): t + 1], 3, 1) if t >= 59 else np.nan for t in range(len(x))])),
           {"lookback": 252, "skip": 21, "pe_window": 60, "pe_quantile": 0.5, "top_frac": 0.2})

    # H3
    v3 = {}
    gate_base = {}
    for nm, (lb, sk) in {"5일반전": (5, 0), "5일반전(1일건너뜀)": (5, 1), "21일반전": (21, 0)}.items():
        gate_base[nm] = simulate(R, _xs_signal_schedule(close, dvol, top, reversal_picker(lb, sk), 5))
    hk = exposure_from_signals(sig, hawkes=True)
    for nm, (g, to) in gate_base.items():
        v3[nm + " 무게이트"] = (g, to)
        v3[nm + " Hawkes게이트"] = apply_exposure(g, to, weekly_hold(hk, 5, 0))
    finish("H3", "시장 급락 사건의 Hawkes 강도가 평소 상위 10% 일 때만 노출을 줄이면 5일 단기반전 롱 포트폴리오가 비용 후 QQQ 를 이긴다",
           "Hawkes 게이트 평균회귀", "급락 군집(자기흥분) 때 반전이 깨지는 것을 피함", v3, "5일반전 Hawkes게이트",
           lambda x: exposure_from_signals(market_signals(x), hawkes=True),
           {"reversal_days": 5, "hawkes_quantile": 0.9, "rebalance_days": 5, "derisk": 0.5})

    # H4
    v4 = {}
    combos = {"스택(레짐+물리+Hawkes+vt10)": (True, True, True, 0.10), "레짐만": (True, False, False, None), "물리만": (False, True, False, None),
              "Hawkes만": (False, False, True, None), "vt10만": (False, False, False, 0.10), "레짐+vt10": (True, False, False, 0.10)}
    for nm, (a, b, c, vt) in combos.items():
        e = exposure_from_signals(sig, a, b, c)
        if vt:
            e = np.minimum(e, vol_target_exposure(g_rmt, vt, start=s0))
        v4[nm] = apply_exposure(g_rmt, t_rmt, weekly_hold(e, 5, 0))
    finish("H4", "HMM·BOCPD 국면 노출 축소와 변동성 타깃, Hurst·순열엔트로피·Hawkes 물리 필터를 RMT-HRP 에 겹치면 QQQ 대비 낙폭이 줄고 위험조정 성과가 개선된다",
           "레짐+물리 필터 스택", "국면 전환·무질서·급락 군집 때 노출 축소", v4, "스택(레짐+물리+Hawkes+vt10)",
           lambda x: exposure_from_signals(market_signals(x), True, True, True),
           {"hmm_states": 3, "bocpd": True, "vt": 0.10, "physics": ["hurst<0.45", "PE>q80", "hawkes>q90"]})

    # 경고: 전략 수와 전체 가설 수 → DSR 에 반영됨(experiments.jsonl)
    from experiments import summary as exp_summary
    res = {
        "schema_version": SCHEMA_VERSION, "ts": datetime.now().isoformat(timespec="seconds"),
        "config": {"top": top, "rebalance_days": REBAL, "window": WINDOW, "one_way_cost": ONE_WAY_COST, "round_trip_cost": 2 * ONE_WAY_COST,
                   "cost_mults": list(COST_MULTS), "lag_days": LAG, "holdout_frac": HOLDOUT_FRAC, "max_weight": MAX_W,
                   "eval_start": str(edates[0].date()), "eval_end": str(edates[-1].date()), "n_eval_days": n_ev, "n_dev_days": n_dev,
                   "n_symbols_loaded": int(close.shape[1]), "median_universe_size": float(np.median(sizes)) if sizes else 0.0},
        "limitations": [
            "생존편향: 현재 상장된 종목만 있어 상장폐지·상장유지 부적합 종목이 없다 → 수익 과대 가능",
            "시가총액·기업행위 원자료 없음(Yahoo 조정주가), BL 균형비중은 거래대금 가중으로 대체",
            "슬리피지·호가 없이 왕복 0.3% 고정 비용, 용량·시장충격 미반영, 현금 수익 0",
            "5분봉(m5)은 60일치라 이 평가에서 쓰지 않음",
            "Part A 전체 구간 서술통계는 튜닝 없이 보지만, 사전 지정 모수를 정하는 동안 같은 데이터를 본 적이 있다",
        ],
        "strategies": results["strategies"], "hypotheses": hyps,
        "experiments_summary": exp_summary(), "runtime_sec": round(time.time() - t0, 1),
    }
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    return res


def vl_lookahead(signal_fn, x):
    """alpha_factory 에 기록하지 않는 인과성 검사(룩어헤드 테스트와 같은 방식)."""
    import alpha_factory as af
    return af.lookahead_test(signal_fn, x, None)


def main(argv=None):
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--top", type=int, default=200)
    g.add_argument("--full", action="store_true", help="상위 1000 종목(실용 상한)")
    ap.add_argument("--out", default=str(ROOT / "data" / "research" / "real_eval_result.json"))
    ap.add_argument("--no-record", action="store_true", help="alpha_factory·experiments 장부에 기록하지 않고(홀드아웃 로그는 임시 폴더) 시험 실행")
    ap.add_argument("--max-files", type=int, default=None)
    a = ap.parse_args(argv)
    top = 1000 if a.full else a.top
    hd = None
    if a.no_record:
        import tempfile
        hd = Path(tempfile.mkdtemp(prefix="holdout_dry_"))
    res = evaluate(top, ROOT / "market_data" / "daily", ROOT / "market_data" / "symbols.csv", Path(a.out), not a.no_record,
                   a.max_files, hd)
    for n, r in res["strategies"].items():
        m = r["net_1x"]
        print(f"{n:14s} CAGR {m['cagr']:+.1%} vol {m['vol']:.1%} Sh {m['sharpe']:.2f} MDD {m['mdd']:.1%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
