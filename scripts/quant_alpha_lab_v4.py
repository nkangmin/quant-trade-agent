"""알파 랩 v4: 가설 H0024~H0027 을 사전 등록 뒤 한 번만 평가한다. PAPER 연구 전용, 주문 경로 없음.

(장부 id 는 H0024~ : H0016~H0023 은 2026-12-18 알파 DSL 진화 1세대가 이미 썼다.)
MAC  다자산(CME 8 + 교차자산 ETF 6) 변동성 목표 추세 + 채권 캐리(TNX-IRX) + VIX 백워데이션 폭락 필터
CNB  대형 유니버스(가용 전부, 최대 600) 군집중립 변동성관리 복합팩터 + 무거래 버퍼(진입 20%/이탈 30%)
HRPH RMT-HRP 위험균형(8 ETF, 사전 변동성 12% 목표·상한 2배) + VIX 백워데이션 때 ES 매도 헤지
ENS  위 셋의 주 변종을 정제(purge 21)·엠바고(5) 표본에서 같은 국면(SPY>SMA200 & VIX<VIX3M)만으로 가중

규약(v3 와 같음, 사전 고정): 결정 i → 체결 i+1 → 수익 i+2 (LAG=1). 비용 x0.5/1/2/3 (ETF·주식 편도 0.15%, 선물 2bp+롤,
공매도 대차 연 50bp, ETF 레버리지 조달 가산 연 50bp). 무위험 = ^IRX. 검정은 validation_lab.gauntlet 을 바꾸지 않고 쓴다.
DSR 시행 수 = 실행 전 누적 시행(experiments 장부) + 이번 4개 가설의 전 변종 수(16) 를 네 가설 모두에 같게 넣는다.
모수는 결과를 보기 전에 정했고 결과를 본 뒤 바꾸지 않는다. 홀드아웃(마지막 25%)은 이전 랩에서 이미 본 구간이다.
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
import quant_alpha_lab_v2 as v2  # noqa: E402
import quant_alpha_lab_v3 as v3  # noqa: E402
import quant_real_eval as qre  # noqa: E402
from quant_core import portfolio_opt as po  # noqa: E402
from quant_core import validation_lab as vl  # noqa: E402

LAG, WINDOW = v3.LAG, v3.WINDOW
ONE_WAY, BORROW_ANNUAL = v3.ONE_WAY, v3.BORROW_ANNUAL
LEVER_SPREAD = 0.005                  # ETF 레버리지(현물 합>1) 조달 가산 연 50bp (T-bill 위)
COST_MULTS = v3.COST_MULTS
HOLDOUT_FRAC = v3.HOLDOUT_FRAC
MIN_EVAL_DAYS = 756
SCHEMA_VERSION = 4
DEFAULT_OUT = ROOT / "data" / "research" / "alpha_lab_v4_result.json"

FUT8 = v3.CME_TSMOM
MAC_ETF = ("EFA", "EEM", "DBC", "UUP", "HYG", "LQD")
RISK_ON = {"ES", "NQ", "RTY", "YM", "CL", "EFA", "EEM", "HYG", "DBC"}   # 폭락 필터가 롱을 끄는 위험자산
BOND_FUT = {"ZB", "ZN"}
HRP_ASSETS = ("SPY", "EFA", "EEM", "TLT", "IEF", "LQD", "GLD", "DBC")
EQ_SLEEVE = {"SPY", "EFA", "EEM"}
N_NEW_VARIANTS = 16                   # 4 가설 x 4 변종(사전 고정). 건너뛴 변종도 시행으로 센다(보수적)
LABELS = ("MAC", "CNB", "HRPH", "ENS")

HOLDOUT_NOTE = ("재사용됨: 마지막 25% 구간은 H1~H4·H0005~H0015 평가에서 이미 열람한 같은 시장 구간이다. 표본 외 검증이 아니며 "
                "gauntlet 홀드아웃 항목은 참고용이다. 판정은 사전 등록 뒤 모의 운용(PAPER)으로 한다.")
LIMITATIONS = [
    "생존편향: 현재 상장 종목·현존 ETF 만 있다(상장폐지 손실 없음). CNB 유니버스는 '지금의' S&P 500+NYSE 목록(편입 편향)",
    "Yahoo 연속선물은 롤 조정이 없다: 롤 날 가격 차이가 수익·추세 신호에 섞인다. 롤 비용만 연 롤 횟수 x2 회 편도로 근사",
    "캐리: 근월물 하나라 선물 기간구조가 없다. 채권(ZB·ZN)만 TNX-IRX 기울기 부호를 캐리로 쓰고, 주식·원자재·통화 캐리는 자료 없음(0)",
    HOLDOUT_NOTE,
    "^IRX 는 13주 T-bill 할인수익률(연 %): 전일 값/252 로 일 수익 근사(결측일 0)",
    "VIX/VIX3M 결측일은 폭락 필터·헤지를 켜지 않는다. 평가 시작은 VIX3M 자료 이후",
    "ETF 레버리지 조달은 T-bill+50bp 로 결정 시점 비중 기준 근사(주중 표류 미반영). 선물 증거금·시장충격·호가는 미반영",
    "ENS 는 슬리브 간 비중을 매일 고정한다고 근사(재조정 |Δw| x 편도 0.15% 만 반영)",
    "사전 모수(63/126/252일·10~12%·20/30% 등)를 정하는 동안 같은 시장 데이터·이전 랩 결과를 본 적이 있다(연구자 자유도)",
    "실행 전 무출력 스모크(지표 미출력, 오류·건너뜀만 확인)를 실제 자료로 1회 돌렸다",
]

COMMON_SPEC = {"lag": LAG, "holdout_frac": HOLDOUT_FRAC, "holdout_reused": True, "one_way_cost_etf": ONE_WAY,
               "one_way_cost_futures": v3.FUT_ONE_WAY, "borrow_annual": BORROW_ANNUAL, "lever_spread": LEVER_SPREAD,
               "cost_mults": list(COST_MULTS), "n_new_variants": N_NEW_VARIANTS,
               "protocol": "사전고정: 변종 4개씩·주 변종·홀드아웃 25%(재사용)·1회 열람, DSR 시행 수=누적+16, 결과 후 수정 금지"}

HYPS = {
    "MAC": {"name": "다자산 변동성목표 추세 + 채권 캐리 + 폭락 필터",
            "statement": "CME 8개 선물과 EFA EEM DBC UUP HYG LQD 를 63·126·252일 수익 부호 평균(채권 선물은 0.75x추세+0.25x TNX-IRX 기울기 부호)으로 연 10% 변동성 패리티(총명목 3배 상한, 주 1회) 롱숏하고 VIX/VIX3M>1 인 날은 위험자산 롱을 0 으로 하면 T-bill 대비 비용 후 초과수익이 있다",
            "mechanism": "다기간 시계열 모멘텀 + 기간 프리미엄 캐리 + 변동성 기간구조 역전 때 위기 노출 제거",
            "kind": "neutral",
            "spec": {"futures": list(FUT8), "etfs": list(MAC_ETF), "horizons": [63, 126, 252], "carry_weight_bonds": 0.25,
                     "target_vol": 0.10, "vol_win": 63, "gross_cap": 3.0, "rebalance_days": 5, "crash_thr": 1.0,
                     "primary": "tc_crash", "grid": "tc_crash, trend_only, tc_nocrash, tc_crash_fut", "comparator": "T-bill"}},
    "CNB": {"name": "대형 유니버스 군집중립 변동성관리 복합팩터 + 무거래 버퍼",
            "statement": "가용 미국 종목 유동 상위 600 에서 상관 군집 12개 안에서 복합팩터(12-1 모멘텀·저변동·유동성·52주 고가) 상하위 20% 에 진입하고 30% 밖으로 밀릴 때만 청산하는 롱숏을 SPY 베타 헤지·연 8% 변동성 관리(상한 2배)로 월 1회 운용하면 T-bill 대비 비용 후 초과수익이 있다",
            "mechanism": "군집(산업) 중립 팩터 + 무거래 구간으로 회전율·비용 축소 + 변동성 관리",
            "kind": "neutral",
            "spec": {"universe_top": 600, "n_clusters": 12, "frac_in": 0.20, "frac_out": 0.30, "rebalance_days": 21,
                     "beta_hedge": "SPY 252d", "vol_target": 0.08, "vol_cap": 2.0, "vol_win": 63,
                     "primary": "cnb_vm_monthly", "grid": "cnb_vm_monthly, cn_vm_monthly_nobuf, cnb_monthly, cnb_vm_biweekly",
                     "comparator": "T-bill"}},
    "HRPH": {"name": "RMT-HRP 위험균형 + VIX 백워데이션 ES 헤지",
             "statement": "SPY EFA EEM TLT IEF LQD GLD DBC 를 252일 RMT 디노이즈 HRP 로 월 1회 배분하고 사전 변동성 연 12% 로 맞추되(상한 2배, 조달 T-bill+50bp) VIX/VIX3M>1 인 날에는 주식 슬리브 비중만큼 ES 선물을 매도하면 SPY·QQQ 대비 비용 후 위험조정 성과가 낫다",
             "mechanism": "위험 균형 분산 + 변동성 기간구조 역전 때 주식 베타 헤지(보유 자산 매도 회전 없이)",
             "kind": "directional",
             "spec": {"assets": list(HRP_ASSETS), "window": 252, "rebalance_days": 21, "target_vol": 0.12, "lever_cap": 2.0,
                      "hedge": "ES -Σw(SPY,EFA,EEM) when VIX/VIX3M>1", "primary": "hrp_tv12_hedge",
                      "grid": "hrp_tv12_hedge, hrp_tv12_nohedge, hrp_unlev_hedge, ivp_tv12_hedge", "comparator": "SPY,QQQ"}},
    "ENS": {"name": "정제·엠바고 국면조건 앙상블",
            "statement": "MAC·CNB·HRPH 주 변종 순수익을 월 1회, 결정일 기준 26일 이전(정제 21+엠바고 5)까지의 직전 504일 중 오늘과 같은 국면(SPY>200일선 그리고 VIX<VIX3M 여부)인 날만으로 0.5x(양의 평균/분산)+0.5x(역분산) 가중하면 SPY·QQQ·T-bill 대비 비용 후 위험조정 성과가 낫다",
            "mechanism": "국면별 전략 성과 차이 활용 + 정제·엠바고로 가중 추정의 정보 누수 차단",
            "kind": "mixed",
            "spec": {"components": ["MAC", "CNB", "HRPH"], "window": 504, "purge": 21, "embargo": 5, "min_obs": 60,
                     "rebalance_days": 21, "regime": "SPY>SMA200 & VIX/VIX3M<1", "blend": "0.5 mu+/var + 0.5 ivar",
                     "primary": "regime_purged", "grid": "regime_purged, blend_purged_noregime, equal, regime_nopurge",
                     "comparator": "SPY,QQQ,T-bill"}},
}


# ----------------------------------------------------------------------------- MAC: 추세 + 캐리 + 폭락 필터

def trend_score(C, horizons=(63, 126, 252)) -> np.ndarray:
    """기간별 수익 부호의 평균(-1..1). 한 기간이라도 자료가 없으면 NaN. t 일 종가까지만 쓴다(인과)."""
    C = np.asarray(C, float)
    T = len(C)
    acc = np.zeros(C.shape)
    ok = np.ones(C.shape, bool)
    for h in horizons:
        m = np.full(C.shape, np.nan)
        if T > h:
            m[h:] = C[h:] / C[:-h] - 1.0
        ok &= np.isfinite(m)
        acc += np.sign(np.nan_to_num(m))
    return np.where(ok, acc / len(horizons), np.nan)


def carry_score(tnx, irx, bond_mask) -> np.ndarray:
    """채권 열만 sign(TNX-IRX)(기간 프리미엄 캐리), 나머지·결측은 0. (T, M)."""
    with np.errstate(all="ignore"):
        s = np.sign(np.asarray(tnx, float) - np.asarray(irx, float))
    s = np.nan_to_num(s, nan=0.0)
    return s[:, None] * np.asarray(bond_mask, float)[None, :]


def crash_flag(vix, vix3m, thr: float = 1.0) -> np.ndarray:
    """VIX/VIX3M > thr 이면 True. 결측은 False."""
    with np.errstate(all="ignore"):
        r = np.asarray(vix, float) / np.asarray(vix3m, float)
    return np.isfinite(r) & (r > thr)


def mac_targets(C, tnx, irx, vix, vix3m, risk_mask, bond_mask, tv: float = 0.10, carry_w: float = 0.25,
                use_carry: bool = True, use_crash: bool = True, gross_cap: float = 3.0, step: int = 5,
                start: int = WINDOW, vol_win: int = 63) -> np.ndarray:
    """주 1회 기본 비중(전방 유지) → 매일 폭락 필터(위험자산 롱 제거). 첫 결정 전은 NaN. 인과."""
    C = np.asarray(C, float)
    T, M = C.shape
    bm = np.asarray(bond_mask, bool)
    tr = trend_score(C)
    ca = carry_score(tnx, irx, bm) if use_carry else np.zeros((T, M))
    vol = v3.ann_vol(C, vol_win)
    base = np.full((T, M), np.nan)
    for i in range(start, T, step):
        ok = np.isfinite(tr[i]) & np.isfinite(vol[i]) & (vol[i] > 1e-6)
        w = np.zeros(M)
        n = int(ok.sum())
        if n:
            sc = np.where(bm, (1.0 - carry_w) * tr[i] + carry_w * ca[i], tr[i]) if use_carry else tr[i]
            w[ok] = sc[ok] * (tv / math.sqrt(n)) / vol[i, ok]
            g = np.abs(w).sum()
            if g > gross_cap:
                w *= gross_cap / g
        base[i] = w
    W = pd.DataFrame(base).ffill().to_numpy()
    if use_crash:
        cf = crash_flag(vix, vix3m)
        rm = np.asarray(risk_mask, bool)[None, :]
        W = np.where(cf[:, None] & rm & (W > 0), 0.0, W)
    return W


# ----------------------------------------------------------------------------- CNB: 군집중립 + 무거래 버퍼

def buffer_pick(order_desc, held: set, k_in: int, k_out: int) -> list:
    """order_desc: 점수 높은 순 이름. 보유 중이며 상위 k_out 안이면 유지, 부족분은 상위 k_in 에서 채운다."""
    top_out = list(order_desc[:k_out])
    keep = [x for x in top_out if x in held]
    out = list(keep)
    for x in order_desc[:k_in]:
        if len(out) >= k_in:
            break
        if x not in out:
            out.append(x)
    return out


def cnb_schedule(C, D, F, R, mr, n_top: int, step: int, frac_in: float = 0.20, frac_out: float = 0.30, n_clusters: int = 12,
                 buffer: bool = True, start: int = WINDOW, gross_side: float = 0.5) -> dict:
    """v3.cn_schedule 에 무거래 버퍼를 더한 것. 상태(직전 보유)는 과거 결정에서만 온다(인과)."""
    C, D, R = (np.asarray(a, float) for a in (C, D, R))
    mr = np.nan_to_num(np.asarray(mr, float), nan=0.0)
    T, M = C.shape
    sched, held_l, held_s = {}, set(), set()
    for i in range(start, T, step):
        win = R[i - WINDOW + 1: i + 1]
        dv = np.nanmean(D[max(0, i - 59): i + 1], axis=0)
        u = qre.pick_universe(win, C[i], dv, n_top)
        if len(u) < 40:
            continue
        sc = v2.composite_scores({k: F[k][i, u] for k in v2.FACTOR_SIGN})
        ok = np.flatnonzero(np.isfinite(sc))
        if len(ok) < 40:
            continue
        uu, s = u[ok], sc[ok]
        X = win[:, uu]
        lab = v3.cluster_labels(X, n_clusters)
        longs, shorts = [], []
        for c in np.unique(lab):
            m = np.flatnonzero(lab == c)
            if len(m) < 4:
                continue
            k_in = max(1, int(round(len(m) * frac_in)))
            k_out = max(k_in, min(len(m) // 2, int(round(len(m) * frac_out)))) if buffer else k_in
            o = m[np.argsort(s[m], kind="stable")]
            names_desc = [int(uu[j]) for j in o[::-1]]
            names_asc = [int(uu[j]) for j in o]
            longs.extend(buffer_pick(names_desc, held_l, k_in, k_out))
            shorts.extend(buffer_pick(names_asc, held_s, k_in, k_out))
        if len(longs) < 5 or len(shorts) < 5:
            continue
        held_l, held_s = set(longs), set(shorts)
        w = np.zeros(M + 1)
        w[longs] = gross_side / len(longs)
        w[shorts] = -gross_side / len(shorts)
        q = mr[i - WINDOW + 1: i + 1]
        vq = float(q.var(ddof=1))
        if vq > 0:
            sel = np.array(longs + shorts)
            Xs = win[:, sel]
            Xs = np.nan_to_num(Xs, nan=0.0)
            beta = ((Xs - Xs.mean(axis=0)).T @ (q - q.mean())) / (len(q) - 1) / vq
            w[M] = -float(w[sel] @ beta)
        sched[i] = w
    return sched


def cnb_signal(X, O, H, L, V, n_top: int = 60, buffer: bool = True) -> np.ndarray:
    """룩어헤드 검사용: 종가 패널 X(마지막 열 SPY) → [목표비중 | 변동성관리 배율]."""
    X = np.asarray(X, float)
    n = len(X)
    C, mc = X[:, :-1], X[:, -1]
    m = C.shape[1]
    F = {k: np.full(C.shape, np.nan) for k in v2.FACTOR_SIGN}
    for j in range(m):
        f = v2.asset_factors(O[:n, j], H[:n, j], L[:n, j], C[:, j], V[:n, j])
        for k in f:
            F[k][:, j] = f[k]
    R = v3.rets(C)
    mr = np.nan_to_num(v3.rets(mc), nan=0.0)
    sch = cnb_schedule(C, C * V[:n], F, R, mr, n_top, 21, buffer=buffer)
    W = np.full((n, m + 1), np.nan)
    for i, w in sch.items():
        W[i] = w
    s = v3.sim_book(np.hstack([np.nan_to_num(R), mr[:, None]]), sch, np.zeros(n))
    e = v3.vol_manage(s["gross"], s["gexp"])
    return np.hstack([W, e[:, None]])


# ----------------------------------------------------------------------------- HRPH: 위험균형 + ES 헤지

def hrp_scaled_base(C, method: str = "hrp", tv: float | None = 0.12, cap: float = 2.0, step: int = 21,
                    start: int = WINDOW) -> np.ndarray:
    """결정일 행만: RMT-LW 공분산 HRP(또는 역분산) 비중 x min(cap, tv/사전변동성). tv=None 이면 배율 1. 인과."""
    C = np.asarray(C, float)
    T, M = C.shape
    R = v3.rets(C)
    W = np.full((T, M), np.nan)
    for i in range(start, T, step):
        X = R[i - WINDOW + 1: i + 1]
        ok = np.isfinite(X).all(axis=0)
        ok &= np.where(ok, np.nan_to_num(X).std(axis=0), 0.0) > 1e-12
        w = np.zeros(M)
        k = int(ok.sum())
        if k >= 2:
            Xo = X[:, ok]
            cov = qre.rmt_lw_cov(Xo)
            if method == "hrp":
                wo = po.hrp_weights(cov)
            else:
                iv = 1.0 / np.diag(cov)
                wo = iv / iv.sum()
            wo = np.asarray(wo, float)
            if tv is not None:
                sig = math.sqrt(max(float(wo @ cov @ wo), 1e-18) * 252.0)
                wo = wo * min(cap, tv / sig)
            w[ok] = wo
        elif k == 1:
            w[ok] = 1.0
        W[i] = w
    return W


def hedge_targets(C, vix, vix3m, eq_mask, method: str = "hrp", tv: float | None = 0.12, cap: float = 2.0,
                  hedge: bool = True) -> np.ndarray:
    """(T, M+1): 월간 기본 비중(전방 유지) + 마지막 열 ES 매도 = -Σ주식 슬리브 비중(백워데이션 날만). 인과."""
    base = pd.DataFrame(hrp_scaled_base(C, method, tv, cap)).ffill().to_numpy()
    eq = np.where(np.isfinite(base), base, 0.0)[:, np.asarray(eq_mask, bool)].sum(axis=1)
    on = crash_flag(vix, vix3m) if hedge else np.zeros(len(base), bool)
    es = np.where(np.isfinite(base).all(axis=1), np.where(on, -eq, 0.0), np.nan)
    return np.column_stack([base, es])


def lever_cost(W, funded) -> np.ndarray:
    """현물 비중 합이 1 을 넘는 몫 x 조달 가산(연 50bp)/252. 결정 비중을 LAG+1 일 늦춰 적용(체결 후)."""
    W = pd.DataFrame(np.asarray(W, float)).ffill().fillna(0.0).to_numpy()
    lev = np.maximum(W[:, np.asarray(funded, bool)].sum(axis=1) - 1.0, 0.0)
    d = LAG + 1
    lev = np.concatenate([np.zeros(d), lev[:-d]])
    return lev * LEVER_SPREAD / 252.0


# ----------------------------------------------------------------------------- ENS: 정제·엠바고 국면 앙상블

def regime_state(spy_c, vix, vix3m, sma: int = 200) -> np.ndarray:
    """1 = SPY>SMA200 이고 VIX/VIX3M<=1(결측이면 조건 통과), 0 = 아니면, NaN = SMA 이전. 인과."""
    s = pd.Series(np.asarray(spy_c, float))
    ma = s.rolling(sma, min_periods=sma).mean().to_numpy()
    on = (s.to_numpy() > ma) & ~crash_flag(vix, vix3m)
    return np.where(np.isfinite(ma) & np.isfinite(s.to_numpy()), on.astype(float), np.nan)


def regime_weights(X, reg, step: int = 21, win: int = 504, purge: int = 21, embargo: int = 5, min_obs: int = 60,
                   use_regime: bool = True, equal: bool = False, start: int = WINDOW) -> np.ndarray:
    """X (T,K) 구성 순수익(NaN=없음). 결정 i: [i-purge-embargo-win+1, i-purge-embargo] 표본(국면 일치 날만, 부족하면 전부)에서
    0.5x(max(평균,0)/분산 정규화) + 0.5x(역분산 정규화). equal=True 면 사용 가능한 구성 균등. 인과."""
    X = np.asarray(X, float)
    reg = np.asarray(reg, float)
    T, K = X.shape
    W = np.full((T, K), np.nan)
    gap = purge + embargo
    for i in range(start, T, step):
        end = i - gap
        w = np.zeros(K)
        if end >= 0:
            lo = max(0, end - win + 1)
            x, r = X[lo:end + 1], reg[lo:end + 1]
            cnt = np.isfinite(x).sum(axis=0)
            okc = cnt >= min_obs
            if okc.any():
                if equal:
                    w[okc] = 1.0 / okc.sum()
                else:
                    rows = np.ones(len(x), bool)
                    if use_regime and np.isfinite(reg[i]):
                        same = r == reg[i]
                        if (np.isfinite(x[same][:, okc]).sum(axis=0) >= min_obs).all():
                            rows = same
                    xs = x[rows][:, okc]
                    mu = np.nanmean(xs, axis=0)
                    var = np.nanvar(xs, axis=0, ddof=1)
                    var = np.where(var > 1e-14, var, np.nan)
                    iv = np.nan_to_num(1.0 / var)
                    sc = np.nan_to_num(np.maximum(mu, 0.0) / var)
                    a = iv / iv.sum() if iv.sum() > 0 else np.zeros(len(iv))
                    b = sc / sc.sum() if sc.sum() > 0 else a
                    w[okc] = 0.5 * a + 0.5 * b
        W[i] = w
    return W


# ----------------------------------------------------------------------------- 평가 틀(v3 run_hypothesis + 고정 시행 수)

def skipped(label: str, hid: str, reason: str) -> dict:
    return {"label": label, "hid": hid, "name": HYPS[label]["name"], "statement": HYPS[label]["statement"],
            "skipped": True, "reason": str(reason)[:400], "gauntlet": None, "holdout_reused": True}


def run_hypothesis(label: str, hid: str, b: dict, ctx: dict, record: bool, hdir: Path, n_trials: int, log=print) -> dict:
    """등록(명세) → 룩어헤드 → gauntlet(봉인 홀드아웃 1회, 재사용 표시, n_trials 고정) → 서술."""
    import alpha_factory as af
    T = ctx["T"]
    start = int(b["start"])
    n_ev = T - start
    if n_ev < MIN_EVAL_DAYS:
        return skipped(label, hid, f"평가구간 부족({n_ev} < {MIN_EVAL_DAYS}일)")
    variants, primary, kind = b["variants"], b["primary"], HYPS[label]["kind"]
    names = list(variants)
    if primary not in names or len(names) < 2:
        return skipped(label, hid, f"주 변종 또는 비교 변종 없음({names})")
    g = vl.HoldoutGuard(n_ev, HOLDOUT_FRAC, Path(hdir) / f"holdout_{hid}.json")
    n_dev = len(g.dev_idx)
    ev = slice(start, T)
    edates = ctx["cal"][ev]
    netm = np.column_stack([v3.vnet(variants[n])[ev] for n in names])
    pi = names.index(primary)
    vp = variants[primary]
    gp, cp_ = np.asarray(vp["gross"])[ev], np.asarray(vp["cost"])[ev]
    spy, qqq, rf = ctx["spy_r"][ev], ctx["qqq_r"][ev], ctx["rf"][ev]
    h = af.get(hid) if record else None
    look = af.lookahead_test(b["signal_fn"], b["look_x"], h if (h and h.get("status") == "specified") else None)
    if look["ok"] and (not record or (h and h.get("status") == "lookahead_tested")):
        bench = {"SPY": spy, "QQQ": qqq} if kind in ("directional", "mixed") else None
        kw = dict(cost_bps=1.0, guard=g, n_boot=300, block=10, seed=0, gross_returns=gp, benchmark_returns=bench,
                  risk_free_returns=rf, n_trials=int(n_trials))
        to_eff = cp_ / 1e-4             # cost_bps=1 → gross - k·to_eff·1bp = gross - k·cost (대차·조달 포함)
        try:
            res = af.run_gauntlet(h, netm[:, pi], to_eff, netm, **kw) if record else vl.gauntlet(netm[:, pi], to_eff, netm, **kw)
        except RuntimeError as e:
            res = {"checks": {}, "passed": False, "reasons": [f"홀드아웃 재열람 금지: {e}"], "n_trials": None}
        except ValueError as e:
            res = {"checks": {}, "passed": False, "reasons": [f"검증 입력 오류: {e}"], "n_trials": None}
    else:
        res = {"passed": False, "reasons": [f"룩어헤드 기각 또는 진행 불가: {look}"], "checks": {}, "n_trials": None}
    net = netm[:, pi]
    hold = None
    if (res.get("checks") or {}).get("holdout", {}).get("value") is not None:
        idx = np.arange(g.start, n_ev)
        hold = {"primary_net_1x": v3.perf(net[idx]), "primary_net_2x": v3.perf((gp - 2.0 * cp_)[idx]),
                "SPY": v3.perf(spy[idx]), "QQQ": v3.perf(qqq[idx]), "TBILL": v3.perf(rf[idx]), "note": HOLDOUT_NOTE}
    row = {"net_1x": v3.perf(net), "gross": v3.perf(gp), "cost_matrix": {str(m): v3.perf(gp - m * cp_) for m in COST_MULTS},
           "annual_turnover": float(np.asarray(vp["turn"])[ev].sum() / (len(edates) / 252.0)),
           "avg_short": float(np.asarray(vp["short"])[ev].mean()), "avg_gross_exposure": float(np.asarray(vp["gexp"])[ev].mean()),
           "yearly_net_1x": qre.yearly_returns(net, edates), "SPY": v3.perf(spy), "QQQ": v3.perf(qqq), "TBILL": v3.perf(rf),
           "dev_net_1x": v3.perf(net[:n_dev]), "excess_vs_TBILL_daily_mean_ci95": v3.ci_mean(net - rf),
           "regression_vs_SPY": v2.regression_stats(net, spy)}
    if kind in ("directional", "mixed"):
        for bn, bb in (("SPY", spy), ("QQQ", qqq)):
            row[f"excess_vs_{bn}"] = {"daily_mean_ci95": v3.ci_mean(net - bb), "rolling3y": qre.rolling_vs_bench(net, bb)}
    if kind in ("neutral", "mixed"):
        row["portable_alpha_0.5x"] = {"SPY": v3.portable_alpha(net, rf, spy), "QQQ": v3.portable_alpha(net, rf, qqq)}
    cp = vl.cpcv_paths_oos_sharpe(net[:n_dev] - rf[:n_dev], 10, 2, purge=5, embargo=5)
    out = {"label": label, "hid": hid, "name": HYPS[label]["name"], "statement": HYPS[label]["statement"], "kind": kind,
           "skipped": False, "primary": primary, "variants": names,
           "eval_start": str(edates[0].date()), "eval_end": str(edates[-1].date()), "n_eval_days": len(edates), "n_dev_days": n_dev,
           "lookahead": look, "primary_stats": row,
           "dev_variants_net_1x": {n: v3.perf(netm[:n_dev, k]) for k, n in enumerate(names)},
           "cpcv_excess_tbill": {"n_paths": cp["n_paths"], "path_sharpe_mean": float(np.mean(cp["path_sharpe"])),
                                 "path_sharpe_min": float(np.min(cp["path_sharpe"])),
                                 "share_paths_positive": float(np.mean(np.array(cp["path_sharpe"]) > 0))},
           "gauntlet": {"passed": bool(res["passed"]), "reasons": res["reasons"], "checks": res.get("checks", {}),
                        "n_trials": res.get("n_trials"), "cost_basis": res.get("cost_basis"), "sharpe_basis": res.get("sharpe_basis")},
           "holdout_reused": True, "holdout_note": HOLDOUT_NOTE, "holdout_descriptive": hold, "info": b.get("info", {})}
    log(f"{label}({hid}) 완료")
    return out


# ----------------------------------------------------------------------------- 가설별 구성

def _cols(df: pd.DataFrame, want) -> list:
    return [c for c in want if c in df.columns]


def _add_cost(v: dict, extra) -> dict:
    out = dict(v)
    out["cost"] = np.asarray(v["cost"], float) + np.asarray(extra, float)
    return out


def build_mac(ctx):
    fc = _cols(ctx["fut"], FUT8)
    ec = _cols(ctx["etf"], MAC_ETF)
    if len(fc) < 4:
        return f"CME 계약 부족({fc})"
    if ctx["vix"] is None or ctx["vix3m"] is None or ctx["tnx"] is None:
        return f"VIX·VIX3M·TNX 자료 없음: {ctx['vix_reason']} {ctx['tnx_reason']}"
    names = fc + ec
    C = np.column_stack([ctx["fut"][fc].to_numpy(float), ctx["etf"][ec].to_numpy(float)]) if ec else ctx["fut"][fc].to_numpy(float)
    R = v3.rets(C)
    funded = np.array([n in ec for n in names])
    rolls = np.array([0.0 if f else v3.ROLLS_PER_YEAR.get(n, v3.ROLLS_PER_YEAR["default"]) for n, f in zip(names, funded)])
    risk = np.array([n in RISK_ON for n in names])
    bond = np.array([n in BOND_FUT for n in names])
    tnx, irx, vx, v3m = ctx["tnx"], ctx["irx_c"], ctx["vix"], ctx["vix3m"]
    rf = ctx["rf"]

    def tg(Cx, rk, bd, **kw):
        return mac_targets(Cx, tnx[:len(Cx)], irx[:len(Cx)], vx[:len(Cx)], v3m[:len(Cx)], rk, bd, **kw)
    V = {"tc_crash": v3.simulate(tg(C, risk, bond), R, rf, funded, rolls),
         "trend_only": v3.simulate(tg(C, risk, bond, use_carry=False, use_crash=False), R, rf, funded, rolls),
         "tc_nocrash": v3.simulate(tg(C, risk, bond, use_crash=False), R, rf, funded, rolls)}
    nf = len(fc)
    V["tc_crash_fut"] = v3.simulate(tg(C[:, :nf], risk[:nf], bond[:nf]), R[:, :nf], rf, funded[:nf], rolls[:nf])
    st = v3.ready_start(C, 6)
    vf = v3.first_valid(np.asarray(vx, float) / np.asarray(v3m, float))
    if st is None or vf is None:
        return "MAC 이력 부족"
    M = C.shape[1]
    X = np.column_stack([C, tnx, irx, vx, v3m])
    return {"variants": V, "primary": "tc_crash", "start": max(st, vf + 1 + LAG, ctx["min_start"]),
            "signal_fn": lambda A: mac_targets(A[:, :M], A[:, M], A[:, M + 1], A[:, M + 2], A[:, M + 3], risk, bond),
            "look_x": X[-900:],
            "info": {"futures": fc, "etfs": ec, "risk_on_cols": [n for n, r in zip(names, risk) if r],
                     "crash_share_days": float(np.mean(crash_flag(vx, v3m))),
                     "bond_carry_positive_share": float(np.mean(np.nan_to_num(np.sign(tnx - irx)) > 0)),
                     "carry_note": "채권만 TNX-IRX 부호. 그 밖의 캐리 자료 없음"}}


def build_cnb(ctx):
    etfs = v3.known_etfs()
    names = sorted({v3.canonical(n) for k in ("nyse_daily", "daily") for n in ctx["lister"](k)} - etfs)
    if len(names) < ctx["min_names"]:
        return f"nyse_daily/daily 목록 부족({len(names)})"
    top = ctx["top"]
    P, why = v3.load_equity_panel(names, ctx["cal"], ctx["loader"], top, ctx["min_names"], ctx["log"])
    if P is None:
        return why
    C = P["close"].to_numpy(float)
    M = C.shape[1]
    F = v2.build_factor_panel(P, list(range(M)))
    D = P["dvol"].to_numpy(float)
    R = v3.rets(C)
    mr = ctx["spy_r"]
    Rq = np.hstack([np.nan_to_num(R, nan=0.0), mr[:, None]])
    s_b = cnb_schedule(C, D, F, R, mr, top, 21, buffer=True)
    if not s_b:
        return "군집중립 일정 없음(유니버스 40 미만)"
    s_nb = cnb_schedule(C, D, F, R, mr, top, 21, buffer=False)
    s_bw = cnb_schedule(C, D, F, R, mr, top, 10, buffer=True)
    rf = ctx["rf"]
    V = {"cnb_vm_monthly": v3.ls_variant(Rq, s_b, rf, True), "cn_vm_monthly_nobuf": v3.ls_variant(Rq, s_nb, rf, True),
         "cnb_monthly": v3.ls_variant(Rq, s_b, rf, False), "cnb_vm_biweekly": v3.ls_variant(Rq, s_bw, rf, True)}
    st = min(s_b) + 1 + LAG
    k = min(60, M)
    sl = slice(-800, None)
    O, Hh, L, Vv = (P[x].to_numpy(float)[sl, :k] for x in ("open", "high", "low", "volume"))
    look_x = np.column_stack([C[sl, :k], ctx["spy_close"][sl]])
    return {"variants": V, "primary": "cnb_vm_monthly", "start": max(st, ctx["min_start"]),
            "signal_fn": lambda X: cnb_signal(X, O, Hh, L, Vv, n_top=min(60, k)), "look_x": look_x,
            "info": {"n_candidates": M, "universe_top": top,
                     "turnover_buffer_vs_nobuf": [float(np.mean(V["cnb_vm_monthly"]["turn"])), float(np.mean(V["cn_vm_monthly_nobuf"]["turn"]))],
                     "survivorship": "현재 S&P 500(daily)+현재 상장 NYSE(nyse_daily): 생존·편입 편향",
                     "lookahead_panel": f"후보 앞 {k}종목·최근 800일"}}


def build_hrph(ctx):
    ac = _cols(ctx["etf"], HRP_ASSETS)
    if len(ac) < 6:
        return f"HRP 자산 부족({ac})"
    if "ES" not in ctx["fut"].columns:
        return "ES 선물 자료 없음(헤지 불가)"
    if ctx["vix"] is None or ctx["vix3m"] is None:
        return f"VIX 기간구조 자료 없음: {ctx['vix_reason']}"
    Ca = ctx["etf"][ac].to_numpy(float)
    es = ctx["fut"]["ES"].to_numpy(float)
    R = v3.rets(np.column_stack([Ca, es]))
    eq = np.array([a in EQ_SLEEVE for a in ac])
    funded = np.array([True] * len(ac) + [False])
    rolls = np.array([0.0] * len(ac) + [v3.ROLLS_PER_YEAR["default"]])
    vx, v3m, rf = ctx["vix"], ctx["vix3m"], ctx["rf"]
    V = {}
    for nm, kw in (("hrp_tv12_hedge", dict(method="hrp", tv=0.12, hedge=True)),
                   ("hrp_tv12_nohedge", dict(method="hrp", tv=0.12, hedge=False)),
                   ("hrp_unlev_hedge", dict(method="hrp", tv=None, hedge=True)),
                   ("ivp_tv12_hedge", dict(method="ivp", tv=0.12, hedge=True))):
        W = hedge_targets(Ca, vx, v3m, eq, cap=2.0, **kw)
        V[nm] = _add_cost(v3.simulate(W, R, rf, funded, rolls), lever_cost(W, funded))
    st = v3.ready_start(Ca, 6)
    vf = v3.first_valid(np.asarray(vx, float) / np.asarray(v3m, float))
    if st is None or vf is None:
        return "HRP/VIX 이력 부족"
    na = len(ac)
    Wp = pd.DataFrame(hrp_scaled_base(Ca)).ffill().to_numpy()
    return {"variants": V, "primary": "hrp_tv12_hedge", "start": max(st, vf + 1 + LAG, ctx["min_start"]),
            "signal_fn": lambda X: hedge_targets(X[:, :na], X[:, na], X[:, na + 1], eq, "hrp", 0.12, 2.0, True),
            "look_x": np.column_stack([Ca, vx, v3m])[-900:],
            "info": {"assets": ac, "hedge_share_days": float(np.mean(crash_flag(vx, v3m))),
                     "avg_leverage_funded": float(np.nanmean(np.nansum(Wp, axis=1)[np.isfinite(Wp).all(axis=1)])),
                     "note": "ES 헤지 명목 = 주식 슬리브(SPY·EFA·EEM) 비중 합(EFA·EEM 베타<1 이라 과헤지 가능)"}}


def build_ens(ctx, comps: dict):
    if len(comps) < 2:
        return f"앙상블 구성 부족({list(comps)})"
    T = ctx["T"]
    labels = list(comps)
    X = np.column_stack([np.where(np.arange(T) >= comps[k]["start"], v3.vnet(comps[k]["v"]), np.nan) for k in labels])
    cl = [comps[k]["v"] for k in labels]
    reg = regime_state(ctx["spy_close"], ctx["vix"], ctx["vix3m"])
    Wp = regime_weights(X, reg)
    V = {"regime_purged": v3.combine(Wp, cl),
         "blend_purged_noregime": v3.combine(regime_weights(X, reg, use_regime=False), cl),
         "equal": v3.combine(regime_weights(X, reg, equal=True), cl),
         "regime_nopurge": v3.combine(regime_weights(X, reg, purge=0, embargo=0), cl)}
    live = np.flatnonzero(np.nan_to_num(Wp).sum(axis=1) > 0)
    if len(live) == 0:
        return "앙상블 비중 산출 불가(구성 이력 부족)"
    K = len(labels)
    A = np.column_stack([X, ctx["spy_close"], ctx["vix"], ctx["vix3m"]])
    return {"variants": V, "primary": "regime_purged", "start": max(int(live[0]) + 1 + LAG, ctx["min_start"]),
            "signal_fn": lambda Z: regime_weights(Z[:, :K], regime_state(Z[:, K], Z[:, K + 1], Z[:, K + 2])),
            "look_x": A[-900:],
            "info": {"components": labels, "risk_on_share_days": float(np.nanmean(reg)),
                     "note": "구성 순수익(1x 비용) 기준. 슬리브 간 일일 고정비중 근사"}}


# ----------------------------------------------------------------------------- 등록·본체

def code_sha256() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def register_all(record: bool, log=print) -> dict:
    """데이터를 읽기 전에 alpha_factory 에 사전 등록(proposed→specified). 코드 해시를 명세에 남긴다."""
    if not record:
        return {k: k for k in HYPS}
    import alpha_factory as af
    common = {**COMMON_SPEC, "code_sha256": code_sha256()}
    defs = {k: {"statement": d["statement"], "name": d["name"], "mechanism": d["mechanism"], "spec": {**d["spec"], "kind": d["kind"]}}
            for k, d in HYPS.items()}
    return af.register_presets(defs, "scripts/quant_alpha_lab_v4.py", "human:quant_alpha_lab_v4", common, log)


def build_ctx(loader, lister, top: int, min_names: int, log=print):
    """(ctx|None, 사유). 달력=SPY, 무위험=^IRX, VIX·VIX3M·TNX, ETF·선물 패널."""
    spy, w1 = v3.load_frame("SPY", v3.ETF_KINDS, loader)
    qqq, w2 = v3.load_frame("QQQ", v3.ETF_KINDS, loader)
    irx, w3 = None, ""
    for nm in v3.IRX_NAMES:
        irx, w3 = v3.load_frame(nm, v3.IRX_KINDS, loader)
        if irx is not None:
            break
    if spy is None or qqq is None or irx is None:
        return None, "; ".join(x for x in (w1, w2, w3) if x) + " (달력·벤치마크·T-bill 필수)"
    cal = spy.index[spy["close"].notna()]
    T = len(cal)
    spy_c = spy["close"].reindex(cal).to_numpy(float)
    qqq_c = v3.aligned_close(qqq, cal).to_numpy(float)
    irx_c = v3.aligned_close(irx, cal, limit=10).to_numpy(float)
    med = float(np.nanmedian(irx_c)) if np.isfinite(irx_c).any() else float("nan")
    if not (0.0 <= med < 30.0):
        return None, f"IRX 단위 이상(중앙값 {med})"
    rf_raw = v3.rf_from_irx(irx_c)
    rf_first, q_first = v3.first_valid(rf_raw), v3.first_valid(v3.rets(qqq_c))
    if rf_first is None or q_first is None:
        return None, "T-bill 또는 QQQ 유효 구간 없음"
    ctx = {"cal": cal, "T": T, "spy_r": np.nan_to_num(v3.rets(spy_c), nan=0.0), "qqq_r": np.nan_to_num(v3.rets(qqq_c), nan=0.0),
           "rf": np.nan_to_num(rf_raw, nan=0.0), "irx_c": irx_c, "spy_close": spy_c,
           "min_start": max(WINDOW + 1 + LAG, rf_first + 1, q_first + 1), "loader": loader, "lister": lister,
           "top": top, "min_names": min_names, "log": log}
    etf_names = sorted(set(MAC_ETF) | set(HRP_ASSETS))
    ctx["etf"], ctx["etf_missing"] = v3.close_panel(etf_names, v3.ETF_KINDS, cal, loader)
    ctx["fut"], ctx["fut_missing"] = v3.close_panel(list(FUT8), v3.FUT_KINDS, cal, loader)

    def series(cands, kinds):
        why = ""
        for nm in cands:
            df, why = v3.load_frame(nm, kinds, loader)
            if df is not None:
                return v3.aligned_close(df, cal).to_numpy(float), ""
        return None, why
    ctx["vix"], wv = series(("VIX", "^VIX"), v3.VIX_KINDS)
    ctx["vix3m"], wv3 = series(("VIX3M", "^VIX3M"), v3.VIX_KINDS)
    ctx["tnx"], ctx["tnx_reason"] = series(("TNX", "^TNX"), v3.IRX_KINDS)
    ctx["vix_reason"] = "; ".join(x for x in (wv, wv3) if x)
    return ctx, ""


def evaluate(out: Path, record: bool, holdout_dir: Path, loader=None, lister=None, top: int = 600, min_names: int = 50,
             log=print) -> dict:
    t0 = time.time()
    import experiments
    prior = int(experiments.summary()["tried"])
    n_trials = prior + N_NEW_VARIANTS
    ids = register_all(record, log)
    results = {}
    cfg = {"record": record, "lag_days": LAG, "one_way_cost": ONE_WAY, "futures_one_way_cost": v3.FUT_ONE_WAY,
           "borrow_annual": BORROW_ANNUAL, "lever_spread": LEVER_SPREAD, "cost_mults": list(COST_MULTS),
           "holdout_frac": HOLDOUT_FRAC, "top": top, "prior_trials": prior, "n_new_variants": N_NEW_VARIANTS,
           "dsr_n_trials": n_trials, "code_sha256": code_sha256(), "ids": ids}
    base = {"schema_version": SCHEMA_VERSION, "ts": datetime.now().isoformat(timespec="seconds"),
            "limitations": LIMITATIONS, "holdout_reused": True, "holdout_note": HOLDOUT_NOTE}

    def finish() -> dict:
        res = {**base, "config": cfg, "hypotheses": results, "experiments_summary": experiments.summary(),
               "runtime_sec": round(time.time() - t0, 1)}
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1, default=v3._jsonable), encoding="utf-8")
        return res

    if loader is None:
        loader, why = v3.default_loader()
        if loader is None:
            for k in HYPS:
                results[k] = skipped(k, ids[k], why)
            return finish()
    ctx, why = build_ctx(loader, lister or v3.default_lister, top, min_names, log)
    if ctx is None:
        for k in HYPS:
            results[k] = skipped(k, ids[k], why)
        return finish()
    cal = ctx["cal"]
    cfg.update({"dates": [str(cal[0].date()), str(cal[-1].date())], "n_days": ctx["T"],
                "etf_loaded": list(ctx["etf"].columns), "etf_missing": ctx["etf_missing"],
                "futures_loaded": list(ctx["fut"].columns), "futures_missing": ctx["fut_missing"],
                "vix_loaded": ctx["vix"] is not None and ctx["vix3m"] is not None, "tnx_loaded": ctx["tnx"] is not None})
    hd = Path(holdout_dir)
    comps = {}
    for label, fn in (("MAC", build_mac), ("CNB", build_cnb), ("HRPH", build_hrph)):
        try:
            b = fn(ctx)
            if isinstance(b, str):
                results[label] = skipped(label, ids[label], b)
                log(f"{label} 건너뜀: {b}")
                continue
            r = run_hypothesis(label, ids[label], b, ctx, record, hd, n_trials, log)
            if not r.get("skipped"):
                comps[label] = {"v": b["variants"][b["primary"]], "start": int(b["start"])}
            results[label] = r
        except Exception as e:      # noqa: BLE001  한 가설 오류로 전체를 멈추지 않는다(사유 기록)
            results[label] = skipped(label, ids[label], f"실행 오류: {type(e).__name__}: {e}")
            log(f"{label} 오류: {type(e).__name__}: {e}")
        log(f"{label} {time.time() - t0:.0f}s")
    try:
        b = build_ens(ctx, comps) if (ctx["vix"] is not None and ctx["vix3m"] is not None) else "VIX 자료 없음"
        results["ENS"] = (skipped("ENS", ids["ENS"], b) if isinstance(b, str)
                          else run_hypothesis("ENS", ids["ENS"], b, ctx, record, hd, n_trials, log))
    except Exception as e:          # noqa: BLE001
        results["ENS"] = skipped("ENS", ids["ENS"], f"실행 오류: {type(e).__name__}: {e}")
    return finish()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=600)
    ap.add_argument("--out", default=None)
    ap.add_argument("--smoke", action="store_true", help="장부·홀드아웃 기록 없이 실행하고 지표는 출력하지 않는다(오류·건너뜀만)")
    a = ap.parse_args(argv)
    record = not a.smoke
    hd = ROOT / "data" / "research"
    out = Path(a.out) if a.out else DEFAULT_OUT
    if a.smoke:
        hd = Path(tempfile.mkdtemp(prefix="holdout_smoke_v4_"))
        out = hd / "smoke.json"
        import experiments
        experiments.path = lambda: hd / "exp_smoke.jsonl"   # 스모크는 누적 장부를 건드리지 않는다
    res = evaluate(out, record, hd, top=a.top)
    for k, h in res["hypotheses"].items():
        if h.get("skipped"):
            print(k, h.get("hid"), "SKIP", h.get("reason"))
        elif a.smoke:
            print(k, "실행됨", "룩어헤드", h["lookahead"]["ok"], "gauntlet 사유 수", len(h["gauntlet"]["reasons"]) >= 0)
        else:
            ps, g = h["primary_stats"], h["gauntlet"]
            c = g["checks"]
            val = {x: (round(v["value"], 3) if v.get("value") is not None else None) for x, v in c.items()}
            print(k, h["hid"], f"Sh {ps['net_1x']['sharpe']:.2f} 2x {ps['cost_matrix']['2.0']['sharpe']:.2f}",
                  val, "PASS(참고)" if g["passed"] else "FAIL")
    print("runtime", res["runtime_sec"], "결과:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
