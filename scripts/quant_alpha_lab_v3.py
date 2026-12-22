"""알파 랩 v3: 교차자산·CME·전 미국 종목 가설 H0010~H0015 를 엄격 인과·정직하게 평가한다. PAPER 연구 전용, 주문 경로 없음.

H0010 교차자산 TSMOM + CME 변동성 패리티        H0011 올웨더 RMT-HRP + VIX 기간구조 위험축소
H0012 전 미국 군집중립 변동성관리 시장중립(H0006 v2, 포터블 알파 SPY/QQQ+0.5x)
H0013 11개 섹터 순환 + 200일선 필터 + 안전자산    H0014 CME 추세 오버레이(손실예산 -2.8%·증거금 60% 제약) vs ETF 프록시
H0015 인과 역분산 앙상블(H0010~H0014 주 변종)

규약(사전 고정): 결정 i → 체결 i+1 종가 → 수익 i+2 (LAG=1). 비용 x0.5/1/2/3: ETF·주식 편도 0.15%(수수료 포함 가정),
선물 명목 편도 2bp(수수료+1틱 가정)+연 롤 횟수x2 회 편도, 공매도 대차 연 50bp. 유휴현금·담보는 실제 T-bill(^IRX) 수익.
방향성(H0011·H0013)은 SPY·QQQ 대비, 중립·CTA(H0010·H0012·H0014)는 T-bill 대비, 앙상블(H0015)은 셋 모두 대비로 검정한다.
홀드아웃(평가구간 마지막 25%)은 이전 랩(H0005~H0009)에서 이미 본 구간이라 '재사용됨'으로 표시한다. 판정은 사전 등록 뒤 모의 운용.
자료는 scripts/cross_asset_data.load(name, kind) 로만 읽는다. 없으면 이유와 함께 건너뛴다(합성·대체 금지).
결과 파일 data/research/alpha_lab_v3_result.json 은 실행했을 때만 만든다.
"""
from __future__ import annotations

import argparse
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
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import squareform

warnings.filterwarnings("ignore", category=RuntimeWarning)
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import quant_alpha_lab_v2 as v2  # noqa: E402
import quant_real_eval as qre  # noqa: E402
from quant_core import portfolio_opt as po  # noqa: E402
from quant_core import validation_lab as vl  # noqa: E402

LAG = qre.LAG
WINDOW = qre.WINDOW
ONE_WAY = qre.ONE_WAY_COST            # ETF·주식 편도 0.15%
FUT_ONE_WAY = 0.0002                  # 선물 명목 편도 2bp (사전 고정 가정)
BORROW_ANNUAL = 0.005                 # 공매도 대차 연 50bp
COST_MULTS = (0.5, 1.0, 2.0, 3.0)
HOLDOUT_FRAC = 0.25
MIN_EVAL_DAYS = 756                   # 평가구간 3년 미만이면 건너뛴다
SCHEMA_VERSION = 3
DEFAULT_OUT = ROOT / "data" / "research" / "alpha_lab_v3_result.json"

ETF_CROSS = ("SPY", "QQQ", "IWM", "EFA", "EEM", "TLT", "IEF", "GLD", "DBC", "UUP")
CME_TSMOM = ("ES", "NQ", "RTY", "YM", "GC", "CL", "ZB", "ZN")
ALLWEATHER = ("SPY", "TLT", "IEF", "GLD", "DBC")
SECTORS = ("XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY")
SAFE = ("IEF", "GLD")
OVERLAY_FUT = ("ES", "NQ", "YM", "RTY", "GC", "CL", "ZB", "ZN")
ETF_PROXY = {"ES": "SPY", "NQ": "QQQ", "YM": "DIA", "RTY": "IWM", "GC": "GLD", "CL": "USO", "ZB": "TLT", "ZN": "IEF"}
ROLLS_PER_YEAR = {"CL": 12.0, "GC": 6.0, "default": 4.0}
ETF_KINDS = ("cross_asset", "nyse_daily")
FUT_KINDS = ("cme_futures",)
IRX_NAMES = ("IRX", "^IRX")
IRX_KINDS = ("cme_futures", "cross_asset")
VIX_KINDS = ("cross_asset", "cme_futures")

HOLDOUT_NOTE = ("재사용됨: 이 기간(마지막 25%)은 H0005~H0009 평가에서 이미 열람했고, H0012 는 H0006 홀드아웃 결과를 보고 다시 설계했다. "
                "표본 외 검증이 아니며 gauntlet 은 참고용이다. 판정은 사전 등록 뒤 모의 운용(PAPER)으로 한다.")
LIMITATIONS = [
    "생존편향: 현재 상장 종목·현존 ETF 만 있다(상장폐지·청산 손실 없음) → 롱 수익 과대, 숏 레그 손실 과소 가능",
    "Yahoo 연속선물은 롤 조정이 없다: 롤 날의 가격 차이가 수익·변동성·추세 신호에 섞여 왜곡된다. 롤 비용만 연 롤 횟수 x2 회 편도로 근사",
    "근월물 하나라 기간구조가 없어 선물 캐리는 계산하지 않았다(H0014 캐리 = 자료 없음)",
    HOLDOUT_NOTE,
    "^IRX 는 13주 T-bill 할인수익률(연 %)이며 전일 값/252 로 일 수익을 근사했다(결측일은 0 으로 두고 일수를 적는다)",
    "VIX3M 결측일은 위험축소를 하지 않는다(H0011 평가 시작은 VIX3M 자료 시작 이후)",
    "선물 비용 편도 2bp·증거금(futures_risk.CONTRACTS)은 가정값이며 시장충격·호가·증거금 변동은 반영하지 않았다",
    "손실예산·증거금 제약은 주 1회 목표 비중에만 적용했다(주중 표류 미통제)",
    "H0015 는 슬리브 간 비중을 매일 고정한다고 근사(재조정 회전율 |Δw| x 편도 0.15% 만 반영)",
    "H0012 유니버스는 '지금의' S&P 500·NYSE 목록이다: 과거에 없던 편입 정보를 쓰는 생존·편입 편향(모멘텀 롱 레그에 유리)",
    "daily 일봉 일부는 2026-11 에 끝난다(갱신 시점 차이). 끝난 종목은 이후 재조정에서 빠지고 남은 보유분 수익은 0 으로 처리된다",
    "사전 모수(252일·63일·10%·15% 등)를 정하는 동안 같은 시장 데이터를 본 적이 있다",
]

COMMON_SPEC = {"lag": LAG, "holdout_frac": HOLDOUT_FRAC, "holdout_reused": True, "one_way_cost_etf": ONE_WAY,
               "one_way_cost_futures": FUT_ONE_WAY, "borrow_annual": BORROW_ANNUAL, "cost_mults": list(COST_MULTS),
               "protocol": "사전고정: 변종 격자·주 변종·홀드아웃 25%(재사용 표시)·1회 열람, 판정은 모의 운용"}

HYPS = {
    "H0010": {"name": "교차자산 TSMOM + CME 변동성 패리티",
              "statement": "CME 8개 연속선물(ES NQ RTY YM GC CL ZB ZN)의 12개월 수익 부호로 롱숏하고 63일 변동성 역수로 연 10% 패리티 사이징(총명목 3배 상한, 월 1회)하면 T-bill 대비 비용 후 초과수익이 있다",
              "mechanism": "시계열 모멘텀(행동 편향·헤지 수요) + 변동성 패리티 분산",
              "kind": "neutral",
              "spec": {"lookback": 252, "vol_win": 63, "target_vol": 0.10, "gross_cap": 3.0, "rebalance_days": 21,
                       "primary": "cme_vp_tv10", "grid": "cme tv{8,10,15} + ETF 롱숏/롱플랫 tv10", "comparator": "T-bill"}},
    "H0011": {"name": "올웨더 RMT-HRP + VIX 기간구조 위험축소",
              "statement": "SPY TLT IEF GLD DBC 를 252일 RMT 디노이즈 HRP 로 월 1회 배분하고 VIX/VIX3M>1(백워데이션) 날에는 위험자산을 50% 로 줄여 T-bill 에 두면 SPY·QQQ 대비 비용 후 위험조정 성과가 낫다",
              "mechanism": "위험 균형 분산 + 변동성 기간구조 역전 때 꼬리 축소",
              "kind": "directional",
              "spec": {"assets": list(ALLWEATHER), "window": 252, "rebalance_days": 21, "vix_ratio_thr": 1.0, "derisk": 0.5,
                       "primary": "hrp_vix", "grid": "hrp/ivp/ew x vix, hrp 무VIX", "comparator": "SPY,QQQ"}},
    "H0012": {"name": "전 미국 군집중립 변동성관리 시장중립(H0006 v2)",
              "statement": "전 미국 유동 상위 500 에서 상관 군집 10개 안에서만 복합팩터(12-1 모멘텀·저변동·유동성·52주 고가) 상하위 15% 를 롱숏하고 SPY 베타 헤지 후 연 8% 변동성 관리(상한 2배)하면 T-bill 대비 비용 후 초과수익이 있다",
              "mechanism": "군집(산업) 노출 제거로 팩터 순수화 + 변동성 관리(Moreira-Muir)",
              "kind": "neutral",
              "spec": {"universe_top": 500, "n_clusters": 10, "frac": 0.15, "rebalance_days": 21, "beta_hedge": "SPY 252d",
                       "vol_target": 0.08, "vol_cap": 2.0, "vol_win": 63, "primary": "cn_vm_monthly",
                       "grid": "cn_vm_monthly, cn_monthly, ls_vm_monthly, cn_vm_biweekly", "comparator": "T-bill",
                       "portable_alpha": "SPY/QQQ + 0.5x(전략-T-bill)", "redesign_of": "H0006(홀드아웃 결과 본 뒤 재설계)"}},
    "H0013": {"name": "11개 섹터 순환 + 200일선 + 안전자산",
              "statement": "11개 섹터 ETF 중 12-1 모멘텀 상위 3개를 월 1회 균등 보유하되 200일선 아래인 섹터 몫은 IEF·GLD 반반으로 옮기면 SPY·QQQ 대비 비용 후 위험조정 성과가 낫다",
              "mechanism": "섹터 모멘텀 지속 + 추세 이탈 시 안전자산 회피",
              "kind": "directional",
              "spec": {"sectors": list(SECTORS), "top": 3, "lookback": 252, "skip": 21, "sma": 200, "safe": list(SAFE),
                       "rebalance_days": 21, "primary": "top3_sma200_haven", "grid": "top3 haven/cash/무필터, top5 haven",
                       "comparator": "SPY,QQQ"}},
    "H0014": {"name": "CME 추세 오버레이(손실예산·증거금 제약) vs ETF 프록시",
              "statement": "CME 8개 계약의 SMA100·SMA200·12개월 추세가 모두 같은 방향일 때만 연 10% 변동성 사이징으로 롱숏하고 일 손실추정 2.8%·증거금 60% 이내로 묶으면 T-bill 대비 비용 후 초과수익이 있고 같은 규칙의 ETF 프록시보다 낫다",
              "mechanism": "추세 추종 위기 알파, 선물의 자본 효율(ETF 대비)",
              "kind": "neutral",
              "spec": {"contracts": list(OVERLAY_FUT), "target_vol": 0.10, "rebalance_days": 5, "loss_budget": "futures_risk.LOSS_BUDGET",
                       "gap_factor": "futures_risk.GAP_FACTOR", "margin_block": "futures_risk.MARGIN_BLOCK", "carry": "자료 없음",
                       "primary": "fut_trend_bounded", "grid": "bounded, unbounded, long-flat bounded, ETF 프록시 bounded",
                       "comparator": "T-bill, ETF 프록시"}},
    "H0015": {"name": "인과 역분산 앙상블",
              "statement": "H0010~H0014 주 변종의 순수익을 직전 252일 분산 역수로 월 1회 가중(결정 다음다음날 적용)하면 SPY·QQQ·T-bill 모두 대비 비용 후 위험조정 성과가 낫다",
              "mechanism": "상관 낮은 전략 슬리브 분산, 위험 기여 균형",
              "kind": "mixed",
              "spec": {"window": 252, "rebalance_days": 21, "primary": "ivar_monthly", "grid": "ivar 월, 균등 월, ivar 분기",
                       "comparator": "SPY,QQQ,T-bill"}},
}


# ----------------------------------------------------------------------------- 자료 읽기(cross_asset_data 만)

def default_loader():
    """(loader, 사유). cross_asset_data.load(name, kind) 를 쓴다. 없으면 (None, 사유)."""
    try:
        import cross_asset_data as cxd
    except ImportError as e:
        return None, f"cross_asset_data 불러오기 실패: {type(e).__name__}"
    if not callable(getattr(cxd, "load", None)):
        return None, "cross_asset_data.load 없음"
    def load(name, kind):
        if kind != "daily":
            return cxd.load(name, kind)
        import market_data as md
        return md.read(name, ROOT / "market_data" / "daily")

    return load, ""


def canonical(symbol) -> str:
    """점 표기와 대시 표기를 하나로(BRK.B → BRK-B)."""
    return str(symbol).strip().upper().replace(".", "-")


def known_etfs() -> set:
    """지수·섹터·프록시 ETF 와 symbols.csv 의 ETF 표시 종목."""
    out = set(ETF_CROSS) | set(SECTORS) | set(SAFE) | set(ETF_PROXY.values())
    try:
        import cross_asset_data as cxd
        out |= set(cxd.ETFS)
    except (ImportError, AttributeError):
        pass
    try:
        t = pd.read_csv(ROOT / "market_data" / "symbols.csv", usecols=["symbol", "etf"], dtype=str)
        out |= {canonical(x) for x in t.loc[t["etf"] == "True", "symbol"].dropna()}
    except (OSError, ValueError):
        pass
    return out


def default_lister(kind: str) -> list:
    """kind 폴더의 이름 목록. cross_asset_data.list_names 가 있으면 쓰고, 없으면 market_data/<kind>/*.csv.gz 파일명.
    daily 폴더는 전 상장 파일(워런트·유닛 포함)이 섞여 있어 sp500.csv 구성 종목만 낸다."""
    if kind == "daily":
        try:
            want = {canonical(x) for x in pd.read_csv(ROOT / "market_data" / "sp500.csv")["Symbol"].dropna()}
        except (OSError, ValueError, KeyError):
            return []
        have = {canonical(p.name[: -len("_.csv.gz")]) for p in (ROOT / "market_data" / "daily").glob("*_.csv.gz")}
        return sorted(want & have)
    try:
        import cross_asset_data as cxd
        fn = getattr(cxd, "list_names", None)
        if callable(fn):
            return sorted(str(x) for x in fn(kind))
    except ImportError:
        pass
    d = ROOT / "market_data" / kind
    out = set()
    for p in d.glob("*.csv.gz") if d.exists() else []:
        n = p.name
        out.add(n[: -len("_.csv.gz")] if n.endswith("_.csv.gz") else n[: -len(".csv.gz")])
    return sorted(out)


def normalize_frame(df):
    """market_data 일봉 형식(time,open,high,low,close,volume 또는 시간 인덱스) → 날짜 인덱스 DataFrame. close<=0 은 결측."""
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return None
    d = df.copy()
    d.columns = [str(c).strip().lower() for c in d.columns]
    for key in ("time", "date", "datetime"):
        if key in d.columns:
            d = d.set_index(key)
            break
    idx = pd.to_datetime(d.index, errors="coerce", utc=True)
    d.index = idx.tz_convert(None).normalize()
    d = d[d.index.notna()]
    d = d[~d.index.duplicated(keep="last")].sort_index()
    if "close" not in d.columns:
        return None
    for c in ("open", "high", "low", "close", "volume"):
        if c in d.columns:
            d[c] = pd.to_numeric(d[c], errors="coerce")
    d["close"] = d["close"].where(d["close"] > 0)
    return d if d["close"].notna().any() else None


def load_frame(name: str, kinds, loader):
    """(frame|None, 사유). kinds 를 차례로 시도한다. 없는 자료는 만들지 않는다."""
    errs = []
    for kind in kinds:
        try:
            df = loader(name, kind)
        except Exception as e:      # noqa: BLE001  자료 없음·형식 오류는 건너뛰기 사유
            errs.append(f"{kind}:{type(e).__name__}")
            continue
        d = normalize_frame(df)
        if d is not None:
            return d, ""
        errs.append(f"{kind}:없음")
    return None, f"{name} 자료 없음({', '.join(errs)})"


def aligned_close(df, cal, limit: int = 5) -> pd.Series:
    """기준 달력에 맞춘 종가. 직전 실제 종가를 최대 limit 행까지만 이어 쓴다(인과)."""
    c = df["close"]
    return c.reindex(c.index.union(cal)).ffill(limit=limit).reindex(cal)


def close_panel(names, kinds, cal, loader):
    cols, missing = {}, {}
    for n in names:
        df, why = load_frame(n, kinds, loader)
        if df is None:
            missing[n] = why
            continue
        cols[n] = aligned_close(df, cal)
    return pd.DataFrame(cols, index=cal), missing


def rets(C) -> np.ndarray:
    a = np.asarray(C, float)
    b = a if a.ndim == 2 else a[:, None]
    R = np.full(b.shape, np.nan)
    if len(b) > 1:
        R[1:] = b[1:] / b[:-1] - 1.0
    return R if a.ndim == 2 else R[:, 0]


def ann_vol(C, win: int = 63) -> np.ndarray:
    """연율 변동성(직전 win 일 표준편차, t 포함). 인과."""
    return pd.DataFrame(rets(C)).rolling(win, min_periods=win).std().to_numpy() * math.sqrt(252)


def rf_from_irx(irx_close) -> np.ndarray:
    """^IRX(연 %, 할인수익률) → 일 무위험 수익. t 일 수익은 t-1 종가 금리(인과)."""
    y = np.asarray(irx_close, float) / 100.0
    d = np.full(len(y), np.nan)
    d[1:] = y[:-1] / 252.0
    return d


def first_valid(a) -> int | None:
    idx = np.flatnonzero(np.isfinite(np.asarray(a, float)))
    return int(idx[0]) if len(idx) else None


def ready_start(C, min_assets: int, need: int = WINDOW) -> int | None:
    """min_assets 개 이상이 need 일 이력을 갖춘 첫 날 + 1 + LAG(첫 체결 수익일)."""
    ok = np.isfinite(np.asarray(C, float))
    if ok.ndim == 1:
        ok = ok[:, None]
    past = np.zeros_like(ok)
    if len(ok) > need:
        past[need:] = ok[:-need]
    idx = np.flatnonzero((ok & past).sum(axis=1) >= min_assets)
    return None if len(idx) == 0 else int(idx[0]) + 1 + LAG


# ----------------------------------------------------------------------------- 시뮬레이터

def to_schedule(W, tol: float = 1e-12) -> dict:
    """목표비중 행렬(결정일 행만 유한, 나머지 NaN=유지) → {결정일: 비중}. 바뀐 날만."""
    sched, prev = {}, None
    W = np.asarray(W, float)
    for i in range(len(W)):
        w = W[i]
        if not np.all(np.isfinite(w)):
            continue
        if prev is None or np.max(np.abs(w - prev)) > tol:
            sched[i] = w.copy()
            prev = w
    return sched


def sim_book(R, schedule: dict, cash_r, funded=None, rolls=None, lag: int = LAG) -> dict:
    """R (T,M) 일수익(NaN→0), schedule {결정일 i: 목표비중}. 체결 i+1+lag 부터 수익.
    funded[j]=True 현물(자본 사용), False 선물(명목만, 담보는 현금). 현금비중 = 1-Σ현물비중(음수면 cash_r 로 조달).
    rolls[j] = 선물 연 롤 횟수 → 매일 2·|w|·rolls/252 를 선물 회전율에 더한다.
    반환 gross, turn_s(현물 Σ|Δw|), turn_f(선물), short(현물 공매도 명목), gexp(Σ|w|)."""
    R = np.nan_to_num(np.asarray(R, float), nan=0.0, posinf=0.0, neginf=0.0)
    T, M = R.shape
    funded = np.ones(M, bool) if funded is None else np.asarray(funded, bool)
    rolls = np.zeros(M) if rolls is None else np.where(funded, 0.0, np.asarray(rolls, float))
    cash_r = np.broadcast_to(np.nan_to_num(np.asarray(cash_r, float), nan=0.0), (T,))
    eff = {}
    for i, w in schedule.items():
        t = i + 1 + lag
        if t < T:
            eff[t] = np.asarray(w, float)
    out = {k: np.zeros(T) for k in ("gross", "turn_s", "turn_f", "short", "gexp")}
    cur = np.zeros(M)
    for t in range(T):
        if t in eff:
            d = np.abs(eff[t] - cur)
            out["turn_s"][t] = float(d[funded].sum())
            out["turn_f"][t] = float(d[~funded].sum())
            cur = eff[t].copy()
        out["turn_f"][t] += float(2.0 * (np.abs(cur) * rolls).sum() / 252.0)
        out["short"][t] = float(-cur[funded & (cur < 0)].sum())
        out["gexp"][t] = float(np.abs(cur).sum())
        pr = float(cur @ R[t]) + (1.0 - float(cur[funded].sum())) * float(cash_r[t])
        out["gross"][t] = pr
        g = 1.0 + pr
        if abs(g) > 1e-12:
            cur = cur * (1 + R[t]) / g
    return out


def make_variant(s: dict) -> dict:
    """1x 비용(일 수익 단위) = 현물 회전율·0.15% + 선물 회전율·2bp + 공매도·대차/252. 순수익 = gross - 배수·cost."""
    cost = s["turn_s"] * ONE_WAY + s["turn_f"] * FUT_ONE_WAY + s["short"] * BORROW_ANNUAL / 252.0
    return {"gross": s["gross"], "cost": cost, "turn": s["turn_s"] + s["turn_f"], "short": s["short"], "gexp": s["gexp"]}


def vnet(v: dict, mult: float = 1.0) -> np.ndarray:
    return np.asarray(v["gross"], float) - mult * np.asarray(v["cost"], float)


def simulate(W, R, cash_r, funded=None, rolls=None) -> dict:
    return make_variant(sim_book(R, to_schedule(W), cash_r, funded, rolls))


# ----------------------------------------------------------------------------- H0010: TSMOM 변동성 패리티

def tsmom_vp(C, tv: float = 0.10, lb: int = 252, step: int = 21, long_only: bool = False, gross_cap: float = 3.0,
             start: int = WINDOW, vol_win: int = 63) -> np.ndarray:
    """결정일(절대 인덱스 start+k·step) 행만 유한: w = sign(12개월 수익)·(tv/√N)/σ, 총명목 gross_cap 상한. 인과."""
    C = np.asarray(C, float)
    T, M = C.shape
    vol = ann_vol(C, vol_win)
    W = np.full((T, M), np.nan)
    for i in range(max(start, lb), T, step):
        mom = C[i] / C[i - lb] - 1.0
        ok = np.isfinite(mom) & np.isfinite(vol[i]) & (vol[i] > 1e-6)
        w = np.zeros(M)
        n = int(ok.sum())
        if n:
            s = np.sign(mom[ok])
            if long_only:
                s = np.maximum(s, 0.0)
            w[ok] = s * (tv / math.sqrt(n)) / vol[i, ok]
            g = np.abs(w).sum()
            if g > gross_cap:
                w *= gross_cap / g
        W[i] = w
    return W


# ----------------------------------------------------------------------------- H0011: 올웨더 + VIX

def allweather_base(C, method: str = "hrp", step: int = 21, start: int = WINDOW) -> np.ndarray:
    C = np.asarray(C, float)
    T, M = C.shape
    R = rets(C)
    W = np.full((T, M), np.nan)
    for i in range(start, T, step):
        X = R[i - WINDOW + 1: i + 1]
        ok = np.isfinite(X).all(axis=0)
        ok &= np.where(ok, np.nan_to_num(X).std(axis=0), 0.0) > 1e-12
        w = np.zeros(M)
        k = int(ok.sum())
        if k == 1:
            w[ok] = 1.0
        elif k >= 2:
            Xo = X[:, ok]
            if method == "hrp":
                wo = po.hrp_weights(qre.rmt_lw_cov(Xo))
            elif method == "ivp":
                iv = 1.0 / Xo.var(axis=0, ddof=1)
                wo = iv / iv.sum()
            else:
                wo = np.full(k, 1.0 / k)
            w[ok] = wo
        W[i] = w
    return W


def vix_scale(vix, vix3m, derisk: float = 0.5, thr: float = 1.0) -> np.ndarray:
    """VIX/VIX3M > thr(백워데이션) 이면 derisk, 아니면 1. 결측은 1(위험축소 없음)."""
    v, v3 = np.asarray(vix, float), np.asarray(vix3m, float)
    with np.errstate(all="ignore"):
        ratio = v / v3
    return np.where(np.isfinite(ratio) & (ratio > thr), derisk, 1.0)


def allweather_targets(C, vix, vix3m, method: str = "hrp", use_vix: bool = True, derisk: float = 0.5) -> np.ndarray:
    """월간 기본 비중(전방 유지) x 일별 VIX 배율. 남는 몫은 현금(T-bill). 인과."""
    base = pd.DataFrame(allweather_base(C, method)).ffill().to_numpy()
    sc = vix_scale(vix, vix3m, derisk) if use_vix else np.ones(len(base))
    return base * sc[:, None]


# ----------------------------------------------------------------------------- H0012: 군집중립 롱숏

def cluster_labels(X, n_clusters: int = 10) -> np.ndarray:
    """수익 상관거리 평균연결 군집(라벨 1..k). X (n,m) 결측 없음."""
    m = X.shape[1]
    if m < 2:
        return np.ones(m, int)
    with np.errstate(all="ignore"):
        cm = np.corrcoef(np.asarray(X, float).T)
    cm = np.nan_to_num(cm, nan=0.0)
    np.fill_diagonal(cm, 1.0)
    dist = np.sqrt(np.clip((1.0 - cm) / 2.0, 0.0, None))
    dist = (dist + dist.T) / 2.0
    np.fill_diagonal(dist, 0.0)
    link = linkage(squareform(dist, checks=False), method="average")
    return fcluster(link, t=min(n_clusters, m), criterion="maxclust")


def cn_schedule(C, D, F, R, mr, n_top: int, step: int, frac: float = 0.15, n_clusters: int = 10, cluster: bool = True,
                start: int = WINDOW, gross_side: float = 0.5) -> dict:
    """군집마다 같은 수(k)를 롱·숏(군집 달러중립) → 전체 달러중립 + 마지막 열(SPY) 베타 헤지. 결정일 자료만 사용."""
    C, D, R = (np.asarray(a, float) for a in (C, D, R))
    mr = np.nan_to_num(np.asarray(mr, float), nan=0.0)
    T, M = C.shape
    sched = {}
    for i in range(start, T, step):         # 마지막 행도 결정일 후보(잘라도 같은 결과 → 룩어헤드 검사 일관)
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
        lab = cluster_labels(X, n_clusters) if cluster else np.ones(len(uu), int)
        longs, shorts = [], []
        for c in np.unique(lab):
            m = np.flatnonzero(lab == c)
            if len(m) < 4:
                continue
            k = max(1, int(round(len(m) * frac)))
            o = m[np.argsort(s[m], kind="stable")]
            shorts.extend(o[:k].tolist())
            longs.extend(o[-k:].tolist())
        if len(longs) < 5 or len(shorts) < 5:
            continue
        w = np.zeros(M + 1)
        w[uu[longs]] = gross_side / len(longs)
        w[uu[shorts]] = -gross_side / len(shorts)
        q = mr[i - WINDOW + 1: i + 1]
        vq = float(q.var(ddof=1))
        if vq > 0:
            sel = np.array(longs + shorts)
            Xs = X[:, sel]
            beta = ((Xs - Xs.mean(axis=0)).T @ (q - q.mean())) / (len(q) - 1) / vq
            w[M] = -float(w[uu[sel]] @ beta)
        sched[i] = w
    return sched


def vol_manage(g0, gexp, tv: float = 0.08, cap: float = 2.0, win: int = 63, step: int = 5) -> np.ndarray:
    """책(book) 실현변동성(활성일만, t 포함)으로 e=min(cap, tv/σ). 추정 전은 1. 0.1 단위·주 1회 갱신. 인과."""
    g = np.where(np.asarray(gexp, float) > 0, np.asarray(g0, float), np.nan)
    rv = pd.Series(g).rolling(win, min_periods=win).std().to_numpy() * math.sqrt(252)
    with np.errstate(all="ignore"):
        e = np.where(np.isfinite(rv) & (rv > 1e-9), np.minimum(cap, tv / np.where(rv > 1e-9, rv, 1.0)), 1.0)
    e = np.round(e * 10) / 10
    return qre.weekly_hold(e, step, 0)


def apply_scale(s: dict, e, delay: int = LAG + 1) -> dict:
    """노출 배율 e(정보시점)를 delay 일 늦춰 책 전체에 곱한다. 배율 변화 x 총명목을 회전율에 더한다."""
    e = np.asarray(e, float)
    ee = np.concatenate([np.ones(delay), e[:-delay]]) if delay > 0 else e
    prev = np.concatenate([[ee[0]], ee[:-1]])
    return {"gross": ee * s["gross"], "turn_s": ee * s["turn_s"] + np.abs(ee - prev) * s["gexp"], "turn_f": ee * s["turn_f"],
            "short": ee * s["short"], "gexp": ee * s["gexp"]}


def ls_variant(Rq, sched, rf, vm: bool, tv: float = 0.08, cap: float = 2.0) -> dict:
    """롱숏 책(현금 0) → (선택) 변동성 관리 → 담보 전액 T-bill 수익."""
    s = sim_book(Rq, sched, np.zeros(len(Rq)))
    if vm:
        s = apply_scale(s, vol_manage(s["gross"], s["gexp"], tv, cap))
    s = dict(s)
    s["gross"] = s["gross"] + np.nan_to_num(np.asarray(rf, float))
    return make_variant(s)


def cn_signal(X, O, H, L, V, n_top: int = 60) -> np.ndarray:
    """룩어헤드 검사용: 종가 패널 X(마지막 열 SPY) → [목표비중 | 변동성관리 배율]. O,H,L,V 는 같은 행 기준 보조 자료."""
    X = np.asarray(X, float)
    n = len(X)
    C, mc = X[:, :-1], X[:, -1]
    m = C.shape[1]
    F = {k: np.full(C.shape, np.nan) for k in v2.FACTOR_SIGN}
    for j in range(m):
        f = v2.asset_factors(O[:n, j], H[:n, j], L[:n, j], C[:, j], V[:n, j])
        for k in f:
            F[k][:, j] = f[k]
    R = rets(C)
    mr = np.nan_to_num(rets(mc), nan=0.0)
    sch = cn_schedule(C, C * V[:n], F, R, mr, n_top, 21)
    W = np.full((n, m + 1), np.nan)
    for i, w in sch.items():
        W[i] = w
    s = sim_book(np.hstack([np.nan_to_num(R), mr[:, None]]), sch, np.zeros(n))
    e = vol_manage(s["gross"], s["gexp"])
    return np.hstack([W, e[:, None]])


def load_equity(name: str, loader):
    """nyse_daily 와 daily 중 마지막 날짜가 더 늦은(같으면 더 긴) 일봉. 둘 다 없으면 None."""
    got = [d for d in (load_frame(name, (k,), loader)[0] for k in ("nyse_daily", "daily")) if d is not None and d["close"].notna().any()]
    return max(got, key=lambda d: (d["close"].last_valid_index(), len(d)), default=None)


def load_equity_panel(names, cal, loader, top: int, min_names: int = 50, log=print):
    """(P|None, 사유). nyse_daily+daily 종가·거래대금 → 인과 유동성 후보(21일마다 상위 max(top,100))만 OHLCV 를 다시 읽는다."""
    closes, dvols = {}, {}
    for n in names:
        df = load_equity(n, loader)
        if df is None or "volume" not in df.columns or df["close"].notna().sum() < WINDOW + 60:
            continue
        c = aligned_close(df, cal)
        closes[n] = c
        dvols[n] = c * df["volume"].reindex(cal)
    if len(closes) < min_names:
        return None, f"nyse_daily 종목 부족({len(closes)} < {min_names})"
    close = pd.DataFrame(closes, index=cal)
    dvol = pd.DataFrame(dvols, index=cal)
    C, D = close.to_numpy(float), dvol.to_numpy(float)
    R = rets(C)
    cand = set()
    for i in range(WINDOW, len(C), 21):
        cand.update(qre.pick_universe(R[i - WINDOW + 1: i + 1], C[i], np.nanmean(D[max(0, i - 59): i + 1], axis=0), max(top, 100)).tolist())
    cand = sorted(cand)
    if len(cand) < 40:
        return None, f"유동성 후보 부족({len(cand)})"
    syms = [close.columns[j] for j in cand]
    frames = {k: {} for k in ("open", "high", "low", "volume")}
    for s in syms:
        df = load_equity(s, loader)
        for k in frames:
            frames[k][s] = df[k].reindex(cal) if (df is not None and k in df.columns) else pd.Series(np.nan, index=cal)
    P = {"close": close[syms], "dvol": dvol[syms]}
    for k in frames:
        P[k] = pd.DataFrame(frames[k], index=cal)[syms]
    log(f"nyse 패널 {close.shape} 후보 {len(syms)}")
    return P, ""


# ----------------------------------------------------------------------------- H0013: 섹터 순환

def sector_targets(C_sec, C_safe, top: int = 3, filt: bool = True, safe_mode: str = "haven", lb: int = 252, skip: int = 21,
                   sma: int = 200, step: int = 21, start: int = WINDOW) -> np.ndarray:
    """12-1 모멘텀 상위 top 섹터 균등. filt 면 200일선 아래 섹터 몫은 안전자산 균등(haven) 또는 현금(cash). 인과."""
    Cs = np.asarray(C_sec, float)
    Cz = np.asarray(C_safe, float).reshape(len(Cs), -1)
    T, Ms = Cs.shape
    Kz = Cz.shape[1]
    sm = pd.DataFrame(Cs).rolling(sma, min_periods=sma).mean().to_numpy()
    W = np.full((T, Ms + Kz), np.nan)
    for i in range(max(start, lb), T, step):
        mom = Cs[i - skip] / Cs[i - lb] - 1.0
        ok = np.isfinite(mom) & np.isfinite(Cs[i]) & np.isfinite(sm[i])
        w = np.zeros(Ms + Kz)
        idx = np.flatnonzero(ok)
        if len(idx):
            k = min(top, len(idx))
            pick = idx[np.argsort(-mom[idx], kind="stable")[:k]]
            safe_ok = np.flatnonzero(np.isfinite(Cz[i])) if Kz else np.array([], int)
            for j in pick:
                if filt and not (Cs[i, j] > sm[i, j]):
                    if safe_mode == "haven" and len(safe_ok):
                        w[Ms + safe_ok] += (1.0 / k) / len(safe_ok)
                else:
                    w[j] += 1.0 / k
        W[i] = w
    return W


# ----------------------------------------------------------------------------- H0014: 추세 오버레이

def trend_dir(C) -> np.ndarray:
    """SMA100·SMA200·12개월 수익이 모두 위면 +1, 모두 아래면 -1, 섞이면 0. 자료 부족은 NaN. 인과."""
    df = pd.DataFrame(np.asarray(C, float))
    s1 = df.rolling(100, min_periods=100).mean()
    s2 = df.rolling(200, min_periods=200).mean()
    m = df / df.shift(252) - 1.0
    ok = (s1.notna() & s2.notna() & m.notna() & df.notna()).to_numpy()
    up = ((df > s1) & (df > s2) & (m > 0)).to_numpy()
    dn = ((df < s1) & (df < s2) & (m < 0)).to_numpy()
    return np.where(ok, np.where(up, 1.0, np.where(dn, -1.0, 0.0)), np.nan)


def overlay_targets(C, tv: float = 0.10, bound: bool = True, mrate=None, long_only: bool = False, gross_cap: float = 3.0,
                    loss_budget: float = 0.028, gap: float = 1.5, margin_block: float = 0.60, step: int = 5,
                    start: int = WINDOW) -> np.ndarray:
    """w = dir·(tv/√N)/σ, 총명목 상한. bound 면 일 손실추정 Σ|w|·gap·2σ_일 <= loss_budget, 증거금 Σ|w|·mrate <= margin_block 로 축소."""
    C = np.asarray(C, float)
    T, M = C.shape
    d_all = trend_dir(C)
    vol = ann_vol(C)
    mr = None if mrate is None else np.asarray(mrate, float)
    W = np.full((T, M), np.nan)
    for i in range(start, T, step):
        ok = np.isfinite(vol[i]) & (vol[i] > 1e-6) & np.isfinite(d_all[i])
        w = np.zeros(M)
        n = int(ok.sum())
        if n:
            d = d_all[i, ok]
            if long_only:
                d = np.maximum(d, 0.0)
            w[ok] = d * (tv / math.sqrt(n)) / vol[i, ok]
            g = np.abs(w).sum()
            if g > gross_cap:
                w *= gross_cap / g
            if bound:
                sd = np.where(ok, vol[i], 0.0) / math.sqrt(252)
                loss = float((np.abs(w) * gap * 2.0 * sd).sum())
                if loss > loss_budget:
                    w *= loss_budget / loss
                if mr is not None:
                    mu = float((np.abs(w) * np.nan_to_num(mr[i], nan=0.0)).sum())
                    if mu > margin_block:
                        w *= margin_block / mu
        W[i] = w
    return W


def overlay_diagnostics(W, C, mrate, gap: float, ev_start: int) -> dict:
    """평가구간 결정일 목표비중 기준 최대 증거금 사용률·최대 일 손실추정(주중 표류 제외)."""
    W = np.asarray(W, float)
    vol = ann_vol(C)
    mm, ll = 0.0, 0.0
    for i in range(ev_start, len(W)):
        if not np.all(np.isfinite(W[i])):
            continue
        sd = np.nan_to_num(vol[i], nan=0.0) / math.sqrt(252)
        ll = max(ll, float((np.abs(W[i]) * gap * 2.0 * sd).sum()))
        if mrate is not None:
            mm = max(mm, float((np.abs(W[i]) * np.nan_to_num(np.asarray(mrate, float)[i], nan=0.0)).sum()))
    return {"max_margin_use_target": mm if mrate is not None else None, "max_loss_est_target": ll}


# ----------------------------------------------------------------------------- H0015: 역분산 앙상블

def ens_weights(X, method: str = "ivar", step: int = 21, win: int = WINDOW, start: int = WINDOW) -> np.ndarray:
    """X (T,K) 구성 순수익(NaN=아직 없음). 결정 i: 직전 win 일(t 포함) 분산 역수 비중(합 1). 인과."""
    X = np.asarray(X, float)
    T, K = X.shape
    W = np.full((T, K), np.nan)
    for i in range(max(start, win - 1), T, step):
        x = X[i - win + 1: i + 1]
        ok = np.isfinite(x).all(axis=0)
        w = np.zeros(K)
        if ok.any():
            var = x[:, ok].var(axis=0, ddof=1)
            good = var > 1e-14
            okk = np.flatnonzero(ok)[good]
            if len(okk):
                if method == "ivar":
                    iv = 1.0 / var[good]
                    w[okk] = iv / iv.sum()
                else:
                    w[okk] = 1.0 / len(okk)
        W[i] = w
    return W


def combine(W, comps: list) -> dict:
    """슬리브 비중(결정일 행) → LAG+1 일 뒤 적용, 슬리브 간 고정비중 근사. 재조정 |Δw| 는 편도 0.15% 로 비용에 더한다."""
    W = np.asarray(W, float)
    T, K = W.shape
    Wf = pd.DataFrame(W).ffill().fillna(0.0).to_numpy()
    d = LAG + 1
    We = np.vstack([np.zeros((d, K)), Wf[:-d]])
    dW = np.abs(np.diff(We, axis=0, prepend=np.zeros((1, K)))).sum(axis=1)

    def st(key):
        return np.column_stack([np.asarray(c[key], float) for c in comps])
    return {"gross": (We * st("gross")).sum(axis=1), "cost": (We * st("cost")).sum(axis=1) + dW * ONE_WAY,
            "turn": (We * st("turn")).sum(axis=1) + dW, "short": (We * st("short")).sum(axis=1),
            "gexp": (We * st("gexp")).sum(axis=1)}


# ----------------------------------------------------------------------------- 평가 틀

def perf(r) -> dict:
    return qre.perf_stats(np.asarray(r, float))


def ci_mean(x) -> list:
    lo, hi = vl.block_bootstrap_ci(np.asarray(x, float), np.mean, block=10, n=500, seed=0)
    return [float(lo), float(hi)]


def portable_alpha(net, rf, core, k: float = 0.5) -> dict:
    """코어(선물 보유 가정, 조달=rf) + k x (전략 - T-bill). 코어 대비 상승분."""
    p = np.asarray(core, float) + k * (np.asarray(net, float) - np.asarray(rf, float))
    a, b = perf(core), perf(p)
    return {"core": a, "portable": b, "sharpe_lift": b["sharpe"] - a["sharpe"], "cagr_lift": b["cagr"] - a["cagr"],
            "mdd_change": b["mdd"] - a["mdd"]}


def skipped(label: str, hid: str, reason: str) -> dict:
    return {"label": label, "hid": hid, "name": HYPS[label]["name"], "statement": HYPS[label]["statement"],
            "skipped": True, "reason": str(reason)[:400], "gauntlet": None, "holdout_reused": True}


def run_hypothesis(label: str, hid: str, b: dict, ctx: dict, record: bool, hdir: Path, log=print, rerun: bool = False) -> dict:
    """등록(명세) → 룩어헤드 → gauntlet(봉인 홀드아웃 1회, 재사용 표시) → 서술."""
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
    # 재실행은 홀드아웃 미열람: gauntlet 뿐 아니라 모든 통계를 개발구간(dev_idx)만으로 계산한다
    ev = slice(start, start + n_dev if rerun else T)
    edates = ctx["cal"][ev]
    netm = np.column_stack([vnet(variants[n])[ev] for n in names])
    pi = names.index(primary)
    vp = variants[primary]
    gp, cp_ = np.asarray(vp["gross"])[ev], np.asarray(vp["cost"])[ev]
    spy, qqq, rf = ctx["spy_r"][ev], ctx["qqq_r"][ev], ctx["rf"][ev]
    h = af.get(hid) if (record and not rerun) else None
    look = af.lookahead_test(b["signal_fn"], b["look_x"], h if (h and h.get("status") == "specified") else None)
    reused = False
    if rerun:
        # 입력 자료를 고친 재실행: 변종 수를 누적 장부에 더한 뒤 판정한다. 봉인 홀드아웃은 다시 열지 않는다(미실시=실패).
        import experiments
        if look["ok"]:
            experiments.log(f"alpha_lab_v3_rerun:{hid}", len(names), [], f"{label} 입력 자료 수정 재실행(홀드아웃 미열람)")
            res = vl.gauntlet(netm[:, pi], cp_ / 1e-4, netm, cost_bps=1.0, n_boot=300, block=10, seed=0, gross_returns=gp,
                              benchmark_returns={"SPY": spy, "QQQ": qqq} if kind in ("directional", "mixed") else None,
                              risk_free_returns=rf)
        else:
            res = {"checks": {}, "passed": False, "reasons": [f"룩어헤드 기각: {look}"], "n_trials": None}
    elif (not record and look["ok"]) or (h and h.get("status") == "lookahead_tested"):
        bench = {"SPY": spy, "QQQ": qqq} if kind in ("directional", "mixed") else None
        kw = dict(cost_bps=1.0, guard=g, n_boot=300, block=10, seed=0, gross_returns=gp,
                  benchmark_returns=bench, risk_free_returns=rf)
        to_eff = cp_ / 1e-4             # cost_bps=1 → 회전율 환산: gross - k·to_eff·1bp = gross - k·cost (대차 포함, 정확)
        try:
            res = af.run_gauntlet(h, netm[:, pi], to_eff, netm, **kw) if record else vl.gauntlet(netm[:, pi], to_eff, netm, **kw)
        except RuntimeError as e:
            res = {"checks": {}, "passed": False, "reasons": [f"홀드아웃 재열람 금지: {e}"], "n_trials": None}
        except ValueError as e:
            res = {"checks": {}, "passed": False, "reasons": [f"검증 입력 오류: {e}"], "n_trials": None}
    elif h and h.get("gauntlet"):
        reused = True
        res = {"passed": h["gauntlet"]["passed"], "reasons": h["gauntlet"]["reasons"], "checks": {}, "n_trials": h["gauntlet"]["n_trials"]}
    else:
        res = {"passed": False, "reasons": [f"룩어헤드 기각 또는 진행 불가: {look}"], "checks": {}, "n_trials": None}
    net = netm[:, pi]
    hold = None
    if (res.get("checks") or {}).get("holdout", {}).get("value") is not None:
        idx = np.arange(g.start, n_ev)
        hold = {"primary_net_1x": perf(net[idx]), "primary_net_2x": perf((gp - 2.0 * cp_)[idx]),
                "SPY": perf(spy[idx]), "QQQ": perf(qqq[idx]), "TBILL": perf(rf[idx]), "note": HOLDOUT_NOTE}
    row = {"net_1x": perf(net), "gross": perf(gp), "cost_matrix": {str(m): perf(gp - m * cp_) for m in COST_MULTS},
           "annual_turnover": float(np.asarray(vp["turn"])[ev].sum() / (len(edates) / 252.0)),
           "avg_short": float(np.asarray(vp["short"])[ev].mean()), "avg_gross_exposure": float(np.asarray(vp["gexp"])[ev].mean()),
           "yearly_net_1x": qre.yearly_returns(net, edates), "SPY": perf(spy), "QQQ": perf(qqq), "TBILL": perf(rf),
           "dev_net_1x": perf(net[:n_dev]), "excess_vs_TBILL_daily_mean_ci95": ci_mean(net - rf),
           "regression_vs_SPY": v2.regression_stats(net, spy)}
    if kind in ("directional", "mixed"):
        for bn, bb in (("SPY", spy), ("QQQ", qqq)):
            row[f"excess_vs_{bn}"] = {"daily_mean_ci95": ci_mean(net - bb), "rolling3y": qre.rolling_vs_bench(net, bb)}
    if kind in ("neutral", "mixed"):
        row["portable_alpha_0.5x"] = {"SPY": portable_alpha(net, rf, spy), "QQQ": portable_alpha(net, rf, qqq)}
    cp = vl.cpcv_paths_oos_sharpe(net[:n_dev] - rf[:n_dev], 10, 2, purge=5, embargo=5)
    out = {"label": label, "hid": hid, "name": HYPS[label]["name"], "statement": HYPS[label]["statement"], "kind": kind,
           "skipped": False, "primary": primary, "variants": names,
           "eval_start": str(edates[0].date()), "eval_end": str(edates[-1].date()), "n_eval_days": len(edates), "n_dev_days": n_dev,
           "lookahead": look, "primary_stats": row,
           "dev_variants_net_1x": {n: perf(netm[:n_dev, k]) for k, n in enumerate(names)},
           "cpcv_excess_tbill": {"n_paths": cp["n_paths"], "path_sharpe_mean": float(np.mean(cp["path_sharpe"])),
                                 "path_sharpe_min": float(np.min(cp["path_sharpe"])),
                                 "share_paths_positive": float(np.mean(np.array(cp["path_sharpe"]) > 0))},
           "gauntlet": {"passed": bool(res["passed"]), "reasons": res["reasons"], "checks": res.get("checks", {}),
                        "n_trials": res.get("n_trials"), "cost_basis": res.get("cost_basis"), "sharpe_basis": res.get("sharpe_basis"),
                        "reused_previous": reused},
           "rerun": rerun, "stats_window": "dev" if rerun else "full",
           "holdout_reused": True, "holdout_note": HOLDOUT_NOTE, "holdout_descriptive": hold, "info": b.get("info", {})}
    log(f"{label}({hid}) {HYPS[label]['name']} passed={res['passed']} {res['reasons']}")
    return out


# ----------------------------------------------------------------------------- 가설별 구성

def _cols(df: pd.DataFrame, want) -> list:
    return [c for c in want if c in df.columns]


def build_h0010(ctx):
    fut = ctx["fut"]
    fc = _cols(fut, CME_TSMOM)
    if len(fc) < 4:
        return f"CME 계약 부족({len(fc)}/8): {[ctx['fut_missing'].get(c) for c in CME_TSMOM if c not in fc]}"
    Cf = fut[fc].to_numpy(float)
    Rf = rets(Cf)
    rolls = np.array([ROLLS_PER_YEAR.get(c, ROLLS_PER_YEAR["default"]) for c in fc])
    nf = np.zeros(len(fc), bool)
    V = {}
    for tv in (0.10, 0.08, 0.15):
        V[f"cme_vp_tv{int(round(tv * 100))}"] = simulate(tsmom_vp(Cf, tv, gross_cap=3.0), Rf, ctx["rf"], nf, rolls)
    ec = _cols(ctx["etf"], ETF_CROSS)
    if len(ec) >= 4:
        Ce = ctx["etf"][ec].to_numpy(float)
        Re = rets(Ce)
        V["etf_vp_tv10_ls"] = simulate(tsmom_vp(Ce, 0.10, gross_cap=1.5), Re, ctx["rf"])
        V["etf_vp_tv10_long_flat"] = simulate(tsmom_vp(Ce, 0.10, long_only=True, gross_cap=1.0), Re, ctx["rf"])
    st = ready_start(Cf, 4)
    if st is None:
        return "CME 이력 부족"
    return {"variants": V, "primary": "cme_vp_tv10", "start": max(st, ctx["min_start"]),
            "signal_fn": lambda X: tsmom_vp(X, 0.10, gross_cap=3.0), "look_x": Cf[-900:],
            "info": {"contracts": fc, "missing_contracts": {c: ctx["fut_missing"].get(c, "없음") for c in CME_TSMOM if c not in fc},
                     "etf_used": ec, "rolls_per_year": dict(zip(fc, rolls.tolist())),
                     "note": "롤 미조정 연속선물: 롤 날 가격 차이가 수익에 섞임. 증거금 제약은 H0014 에서 검증"}}


def build_h0011(ctx):
    ac = _cols(ctx["etf"], ALLWEATHER)
    if len(ac) < 4:
        return f"올웨더 자산 부족({ac}): {[ctx['etf_missing'].get(c) for c in ALLWEATHER if c not in ac]}"
    if ctx["vix"] is None or ctx["vix3m"] is None:
        return f"VIX 기간구조 자료 없음: {ctx['vix_reason']}"
    Ca = ctx["etf"][ac].to_numpy(float)
    Ra = rets(Ca)
    vx, v3 = ctx["vix"], ctx["vix3m"]
    V = {"hrp_vix": simulate(allweather_targets(Ca, vx, v3, "hrp", True), Ra, ctx["rf"]),
         "hrp_novix": simulate(allweather_targets(Ca, vx, v3, "hrp", False), Ra, ctx["rf"]),
         "ivp_vix": simulate(allweather_targets(Ca, vx, v3, "ivp", True), Ra, ctx["rf"]),
         "ew_vix": simulate(allweather_targets(Ca, vx, v3, "ew", True), Ra, ctx["rf"])}
    st = ready_start(Ca, 4)
    v3_first = first_valid(np.asarray(vx, float) / np.asarray(v3, float))
    if st is None or v3_first is None:
        return "올웨더/VIX 이력 부족"
    na = len(ac)
    return {"variants": V, "primary": "hrp_vix", "start": max(st, v3_first + 1 + LAG, ctx["min_start"]),
            "signal_fn": lambda X: allweather_targets(X[:, :na], X[:, na], X[:, na + 1], "hrp", True),
            "look_x": np.column_stack([Ca, vx, v3])[-900:],
            "info": {"assets": ac, "derisk_share_days": float(np.mean(vix_scale(vx, v3) < 1.0))}}


def build_h0012(ctx):
    etfs = known_etfs()
    names = sorted({canonical(n) for k in ("nyse_daily", "daily") for n in ctx["lister"](k)} - etfs)
    if len(names) < ctx["min_names"]:
        return f"nyse_daily 목록 부족({len(names)})"
    P, why = load_equity_panel(names, ctx["cal"], ctx["loader"], ctx["top"], ctx["min_names"], ctx["log"])
    if P is None:
        return why
    C = P["close"].to_numpy(float)
    M = C.shape[1]
    F = v2.build_factor_panel(P, list(range(M)))
    D = P["dvol"].to_numpy(float)
    R = rets(C)
    mr = ctx["spy_r"]
    Rq = np.hstack([np.nan_to_num(R, nan=0.0), mr[:, None]])
    top = ctx["top"]
    s_cn = cn_schedule(C, D, F, R, mr, top, 21, cluster=True)
    s_ls = cn_schedule(C, D, F, R, mr, top, 21, cluster=False)
    s_bw = cn_schedule(C, D, F, R, mr, top, 10, cluster=True)
    if not s_cn:
        return "군집중립 일정 없음(유니버스 40 미만)"
    rf = ctx["rf"]
    V = {"cn_vm_monthly": ls_variant(Rq, s_cn, rf, True), "cn_monthly": ls_variant(Rq, s_cn, rf, False),
         "ls_vm_monthly": ls_variant(Rq, s_ls, rf, True), "cn_vm_biweekly": ls_variant(Rq, s_bw, rf, True)}
    st = min(s_cn) + 1 + LAG
    k = min(60, M)
    sl = slice(-800, None)
    O, Hh, L, Vv = (P[x].to_numpy(float)[sl, :k] for x in ("open", "high", "low", "volume"))
    look_x = np.column_stack([C[sl, :k], ctx["spy_close"][sl]])
    return {"variants": V, "primary": "cn_vm_monthly", "start": max(st, ctx["min_start"]),
            "signal_fn": lambda X: cn_signal(X, O, Hh, L, Vv, n_top=min(60, k)), "look_x": look_x,
            "info": {"n_candidates": M, "universe_top": top, "survivorship": "현재 S&P 500 구성 종목(daily)+현재 상장 NYSE 목록(nyse_daily): 편입 시점 편향 포함",
                     "note": "H0006 홀드아웃 결과를 본 뒤 재설계 → 같은 구간은 표본 외 아님. 숏 대차 50bp(SPY 헤지 포함)",
                     "lookahead_panel": f"후보 앞 {k}종목·최근 800일"}}


def build_h0013(ctx):
    sc = _cols(ctx["etf"], SECTORS)
    if len(sc) < 9:
        return f"섹터 ETF 부족({len(sc)}/11): {[ctx['etf_missing'].get(c) for c in SECTORS if c not in sc]}"
    zc = _cols(ctx["etf"], SAFE)
    if not zc:
        return f"안전자산 자료 없음: {[ctx['etf_missing'].get(c) for c in SAFE]}"
    Cs, Cz = ctx["etf"][sc].to_numpy(float), ctx["etf"][zc].to_numpy(float)
    Rall = rets(np.column_stack([Cs, Cz]))
    rf = ctx["rf"]
    V = {"top3_sma200_haven": simulate(sector_targets(Cs, Cz, 3, True, "haven"), Rall, rf),
         "top3_sma200_cash": simulate(sector_targets(Cs, Cz, 3, True, "cash"), Rall, rf),
         "top3_nofilter": simulate(sector_targets(Cs, Cz, 3, False), Rall, rf),
         "top5_sma200_haven": simulate(sector_targets(Cs, Cz, 5, True, "haven"), Rall, rf)}
    st = ready_start(Cs, 9)
    if st is None:
        return "섹터 이력 부족"
    ms = len(sc)
    return {"variants": V, "primary": "top3_sma200_haven", "start": max(st, ctx["min_start"]),
            "signal_fn": lambda X: sector_targets(X[:, :ms], X[:, ms:], 3, True, "haven"),
            "look_x": np.column_stack([Cs, Cz])[-900:], "info": {"sectors": sc, "safe": zc}}


def build_h0014(ctx):
    fut, specs = ctx["fut"], ctx["specs"]
    av = _cols(fut, OVERLAY_FUT)
    excluded = {c: ctx["fut_missing"].get(c, "자료 없음") for c in OVERLAY_FUT if c not in av}
    use = []
    for c in av:
        s = specs.get(c) or {}
        if float(s.get("mult") or 0) > 0 and float(s.get("margin_init") or 0) > 0:
            use.append(c)
        else:
            excluded[c] = "futures_risk.CONTRACTS 명세(mult·margin_init) 없음"
    if len(use) < 4:
        return f"오버레이 계약 부족({use}): {excluded}"
    Cf = fut[use].to_numpy(float)
    Rf = rets(Cf)
    mult = np.array([float(specs[c]["mult"]) for c in use])
    marg = np.array([float(specs[c]["margin_init"]) for c in use])
    with np.errstate(all="ignore"):
        mrate = marg[None, :] / (mult[None, :] * Cf)
    rolls = np.array([ROLLS_PER_YEAR.get(c, ROLLS_PER_YEAR["default"]) for c in use])
    nf = np.zeros(len(use), bool)
    bd = dict(loss_budget=ctx["loss_budget"], gap=ctx["gap"], margin_block=ctx["margin_block"])
    Wb = overlay_targets(Cf, 0.10, True, mrate, **bd)
    rf = ctx["rf"]
    V = {"fut_trend_bounded": simulate(Wb, Rf, rf, nf, rolls),
         "fut_trend_unbounded": simulate(overlay_targets(Cf, 0.10, False, None, **bd), Rf, rf, nf, rolls),
         "fut_trend_longflat_bounded": simulate(overlay_targets(Cf, 0.10, True, mrate, long_only=True, **bd), Rf, rf, nf, rolls)}
    px = [c for c in use if ETF_PROXY.get(c) in ctx["etf"].columns]
    if len(px) >= 4:
        Cp = ctx["etf"][[ETF_PROXY[c] for c in px]].to_numpy(float)
        V["etf_proxy_trend_bounded"] = simulate(overlay_targets(Cp, 0.10, True, None, gross_cap=1.5, **bd), rets(Cp), rf)
    st = ready_start(Cf, 4)
    if st is None:
        return "오버레이 이력 부족"
    start = max(st, ctx["min_start"])
    info = {"contracts": use, "excluded": excluded, "etf_proxy": {c: ETF_PROXY[c] for c in px},
            "carry": "자료 없음(근월물 단일 연속선물: 기간구조 없음)", "bounds": bd,
            **overlay_diagnostics(Wb, Cf, mrate, ctx["gap"], start),
            "note": "롤 미조정 연속선물. 제약은 주 1회 목표 비중 기준(표류 미통제). ETF 프록시는 총명목 1.5배·대차 50bp"}
    lx, lm = Cf[-900:], mrate[-900:]
    return {"variants": V, "primary": "fut_trend_bounded", "start": start,
            "signal_fn": lambda X: overlay_targets(X, 0.10, True, lm[:len(X)], **bd), "look_x": lx, "info": info,
            "proxy_name": "etf_proxy_trend_bounded" if "etf_proxy_trend_bounded" in V else None}


def build_h0015(ctx, comps: dict):
    if len(comps) < 2:
        return f"앙상블 구성 부족({list(comps)}): 실행된 주 변종 2개 이상 필요"
    T = ctx["T"]
    labels = list(comps)
    X = np.column_stack([np.where(np.arange(T) >= comps[k]["start"], vnet(comps[k]["v"]), np.nan) for k in labels])
    cl = [comps[k]["v"] for k in labels]
    Wi = ens_weights(X, "ivar", 21)
    V = {"ivar_monthly": combine(Wi, cl), "equal_monthly": combine(ens_weights(X, "equal", 21), cl),
         "ivar_quarterly": combine(ens_weights(X, "ivar", 63), cl)}
    live = np.flatnonzero(np.nan_to_num(Wi).sum(axis=1) > 0)
    if len(live) == 0:
        return "앙상블 비중 산출 불가(구성 이력 부족)"
    return {"variants": V, "primary": "ivar_monthly", "start": max(int(live[0]) + 1 + LAG, ctx["min_start"]),
            "signal_fn": lambda A: ens_weights(A, "ivar", 21), "look_x": X[-900:],
            "info": {"components": labels, "note": "구성 순수익(1x 비용) 기준. 슬리브 간 일일 고정비중 근사"}}


# ----------------------------------------------------------------------------- 등록·본체

def register_all(record: bool, log=print) -> dict:
    """데이터를 읽기 전에 alpha_factory 에 사전 등록(proposed→specified). record=False 면 장부를 건드리지 않는다."""
    if not record:
        return {k: k for k in HYPS}
    import alpha_factory as af
    defs = {k: {"statement": d["statement"], "name": d["name"], "mechanism": d["mechanism"], "spec": {**d["spec"], "kind": d["kind"]}}
            for k, d in HYPS.items()}
    return af.register_presets(defs, "scripts/quant_alpha_lab_v3.py", "human:quant_alpha_lab_v3", COMMON_SPEC, log)


def _contract_specs():
    try:
        import futures_risk as fr
    except ImportError:
        return {}, 0.028, 1.5, 0.60
    return dict(fr.CONTRACTS), float(fr.LOSS_BUDGET), float(fr.GAP_FACTOR), float(fr.MARGIN_BLOCK)


def _jsonable(o):
    """numpy 스칼라·배열 → 기본형(json 직렬화용)."""
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.floating):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)


def _write(out: Path, res: dict) -> dict:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=_jsonable), encoding="utf-8")
    return res


def evaluate(out: Path, record: bool, holdout_dir: Path, loader=None, lister=None, top: int = 500, contract_specs=None,
             min_names: int = 50, log=print, rerun=()) -> dict:
    """rerun 에 적은 가설만 다시 판정하고 나머지는 out 의 기존 결과를 유지한다(같은 입력을 중복 시행하지 않는다)."""
    t0 = time.time()
    if rerun and "H0015" not in rerun:      # H0015 는 H0010~H0014 의 앙상블: 구성이 바뀌면 이전 판정을 재사용할 수 없다
        rerun = (*rerun, "H0015")
    prev = json.loads(Path(out).read_text(encoding="utf-8")) if rerun else None
    ids = register_all(record, log)
    results = {}
    base = {"schema_version": SCHEMA_VERSION, "ts": datetime.now().isoformat(timespec="seconds"),
            "limitations": LIMITATIONS, "holdout_reused": True, "holdout_note": HOLDOUT_NOTE}

    def finish(config: dict) -> dict:
        import experiments
        return _write(out, {**base, "config": config, "hypotheses": results, "experiments_summary": experiments.summary(),
                            "runtime_sec": round(time.time() - t0, 1)})

    def skip_all(reason: str, config: dict) -> dict:
        for k in HYPS:
            results[k] = skipped(k, ids[k], reason)
        log(f"전부 건너뜀: {reason}")
        return finish(config)

    cfg = {"record": record, "lag_days": LAG, "one_way_cost": ONE_WAY, "futures_one_way_cost": FUT_ONE_WAY,
           "borrow_annual": BORROW_ANNUAL, "cost_mults": list(COST_MULTS), "holdout_frac": HOLDOUT_FRAC, "top": top}
    if loader is None:
        loader, why = default_loader()
        if loader is None:
            return skip_all(why, cfg)
    lister = lister or default_lister
    spy, w1 = load_frame("SPY", ETF_KINDS, loader)
    qqq, w2 = load_frame("QQQ", ETF_KINDS, loader)
    irx, w3 = None, ""
    for nm in IRX_NAMES:
        irx, w3 = load_frame(nm, IRX_KINDS, loader)
        if irx is not None:
            break
    if spy is None or qqq is None or irx is None:
        return skip_all("; ".join(x for x in (w1, w2, w3) if x) + " (달력·벤치마크·T-bill 필수)", cfg)
    cal = spy.index[spy["close"].notna()]
    T = len(cal)
    spy_c = spy["close"].reindex(cal).to_numpy(float)
    qqq_c = aligned_close(qqq, cal).to_numpy(float)
    irx_c = aligned_close(irx, cal, limit=10).to_numpy(float)
    med = float(np.nanmedian(irx_c)) if np.isfinite(irx_c).any() else float("nan")
    if not (0.0 <= med < 30.0):
        return skip_all(f"IRX 단위 이상(중앙값 {med}): 연 % 가 아님", cfg)
    rf_raw = rf_from_irx(irx_c)
    rf_first, q_first = first_valid(rf_raw), first_valid(rets(qqq_c))
    if rf_first is None or q_first is None:
        return skip_all("T-bill 또는 QQQ 유효 구간 없음", cfg)
    min_start = max(WINDOW + 1 + LAG, rf_first + 1, q_first + 1)
    ctx = {"cal": cal, "T": T, "spy_r": np.nan_to_num(rets(spy_c), nan=0.0), "qqq_r": np.nan_to_num(rets(qqq_c), nan=0.0),
           "rf": np.nan_to_num(rf_raw, nan=0.0), "spy_close": spy_c, "min_start": min_start, "loader": loader, "lister": lister,
           "top": top, "min_names": min_names, "log": log}
    specs, lb, gap, mb = _contract_specs()
    ctx.update(specs=contract_specs if contract_specs is not None else specs, loss_budget=lb, gap=gap, margin_block=mb)
    etf_names = sorted(set(ETF_CROSS) | set(ALLWEATHER) | set(SECTORS) | set(SAFE) | set(ETF_PROXY.values()))
    ctx["etf"], ctx["etf_missing"] = close_panel(etf_names, ETF_KINDS, cal, loader)
    ctx["fut"], ctx["fut_missing"] = close_panel(sorted(set(CME_TSMOM) | set(OVERLAY_FUT)), FUT_KINDS, cal, loader)
    vx, wv = load_frame("VIX", VIX_KINDS, loader)
    if vx is None:
        vx, wv = load_frame("^VIX", VIX_KINDS, loader)
    v3, wv3 = load_frame("VIX3M", VIX_KINDS, loader)
    if v3 is None:
        v3, wv3 = load_frame("^VIX3M", VIX_KINDS, loader)
    ctx["vix"] = None if vx is None else aligned_close(vx, cal).to_numpy(float)
    ctx["vix3m"] = None if v3 is None else aligned_close(v3, cal).to_numpy(float)
    ctx["vix_reason"] = "; ".join(x for x in (wv, wv3) if x)
    cfg.update({"dates": [str(cal[0].date()), str(cal[-1].date())], "n_days": T, "min_start": str(cal[min(min_start, T - 1)].date()),
                "rf_missing_days_after_start": int(np.isnan(rf_raw[rf_first:]).sum()),
                "qqq_missing_days_after_start": int(np.isnan(rets(qqq_c)[q_first:]).sum()),
                "etf_loaded": list(ctx["etf"].columns), "etf_missing": ctx["etf_missing"],
                "futures_loaded": list(ctx["fut"].columns), "futures_missing": ctx["fut_missing"],
                "vix_loaded": ctx["vix"] is not None and ctx["vix3m"] is not None,
                "loss_budget": lb, "gap_factor": gap, "margin_block": mb})
    log(f"자료 {T}일 ETF {ctx['etf'].shape[1]} 선물 {ctx['fut'].shape[1]} {time.time() - t0:.0f}s")

    builders = {"H0010": build_h0010, "H0011": build_h0011, "H0012": build_h0012, "H0013": build_h0013, "H0014": build_h0014}
    comps = {}
    hd = Path(holdout_dir)
    for label, fn in builders.items():
        try:
            b = fn(ctx)
            if isinstance(b, str):
                results[label] = skipped(label, ids[label], b)
                log(f"{label} 건너뜀: {b}")
                continue
            if rerun and label not in rerun:        # 입력이 같은 가설: 기존 판정 유지, H0015 용 슬리브만 만든다
                results[label] = prev["hypotheses"][label]
                comps[label] = {"v": b["variants"][b["primary"]], "start": int(b["start"])}
                continue
            r = run_hypothesis(label, ids[label], b, ctx, record, hd, log, label in rerun)
            if not r.get("skipped"):
                comps[label] = {"v": b["variants"][b["primary"]], "start": int(b["start"])}
                pn = b.get("proxy_name")
                if pn:
                    ev = slice(int(b["start"]), int(b["start"]) + r["n_eval_days"])
                    dif = vnet(b["variants"][b["primary"]])[ev] - vnet(b["variants"][pn])[ev]
                    r["futures_minus_etf_proxy_net_1x"] = {"stats": perf(dif), "daily_mean_ci95": ci_mean(dif)}
            results[label] = r
        except Exception as e:      # noqa: BLE001  한 가설 오류로 전체를 멈추지 않는다(사유 기록)
            results[label] = skipped(label, ids[label], f"실행 오류: {type(e).__name__}: {e}")
            log(f"{label} 오류: {type(e).__name__}: {e}")
        log(f"{label} {time.time() - t0:.0f}s")
    try:
        b = build_h0015(ctx, comps)
        results["H0015"] = (skipped("H0015", ids["H0015"], b) if isinstance(b, str)
                            else run_hypothesis("H0015", ids["H0015"], b, ctx, record, hd, log, "H0015" in rerun))
    except Exception as e:          # noqa: BLE001
        results["H0015"] = skipped("H0015", ids["H0015"], f"실행 오류: {type(e).__name__}: {e}")
    return finish(cfg)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=500)
    ap.add_argument("--out", default=None)
    ap.add_argument("--no-record", action="store_true", help="장부 기록 없이 시험(홀드아웃 로그·결과는 임시 폴더)")
    ap.add_argument("--rerun", default="", help="입력 자료가 바뀐 가설만 재판정(예: H0012,H0015). 시행 수는 누적하고 홀드아웃은 다시 열지 않는다")
    a = ap.parse_args(argv)
    record = not a.no_record
    hd = ROOT / "data" / "research"
    out = Path(a.out) if a.out else DEFAULT_OUT
    if not record:
        hd = Path(tempfile.mkdtemp(prefix="holdout_dry_v3_"))
        if not a.out:
            out = hd / "alpha_lab_v3_dry.json"
    rerun = tuple(x for x in a.rerun.split(",") if x)
    if rerun and (not record or set(rerun) - set(HYPS)):
        ap.error("--rerun 은 장부 기록 실행에서 H0010~H0015 만 받는다")
    res = evaluate(out, record, hd, top=a.top, rerun=rerun)
    for k, h in res["hypotheses"].items():
        if h.get("skipped"):
            print(k, h.get("name"), "SKIP", h.get("reason"))
            continue
        ps = h["primary_stats"]["net_1x"]
        print(k, h["name"], f"CAGR {ps['cagr']:+.1%} Sh {ps['sharpe']:.2f} MDD {ps['mdd']:.1%}",
              "PASS(참고·홀드아웃 재사용)" if h["gauntlet"]["passed"] else "FAIL " + "; ".join(h["gauntlet"]["reasons"]))
    print("결과:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
