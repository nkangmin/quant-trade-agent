"""구조적 차익 연구 실험실 (연구·모의 전용). 주문 없음, 브로커 모듈 없음, 토스로 보내지 않는다.

사전 선언 (실행 전에 고정)
- 거래 상대 메커니즘: 레버리지 롱 수요(개인·추세추종)가 무기한 선물에 프리미엄을 만들고 펀딩을 낸다.
  현물 롱 + 선물 숏은 그 수요에 대차대조표를 빌려주는 대가를 받는다. 펀딩이 음수로 돌면 지불자가 우리다.
- 설정 6개: 진입 신호 창 w∈{3,7,14}일 × 진입 문턱 연 {5%,10%}. 선물 레버리지 2배 고정. 주 설정 w7_t10.
- 신호: t 일 포지션은 t 일 이전 펀딩만 사용, t-1 종가 체결. 최근 3일 평균 펀딩 <= 0 이면 강제 청산.
- 관문: DSR 원/유효 >= 0.95, PBO <= 0.2, SPA p <= 0.05, 2배 비용 초과 샤프 > 0, 마지막 20% 초과 샤프 > 0,
  위기 구간 최악 누적 >= -3%, e-value >= 20 (bound = 모형상 최악 일 초과손실 1+1/365). 모두 통과해도 RESEARCH_ONLY 이다.
  (거래소 부도 위험은 모형에 없고, 이 장소는 집행할 수 없다.)
- 가정: 자본 = 현물 + 선물 증거금. 투입하지 않은 자본(포지션 없는 슬리브)은 무위험(^IRX)을 받고, 투입한 현물·증거금은
  0 이다(옛 가정 '쉬는 자본 수익 0' 은 민감도로만 보고). 날짜 빈 곳은 들고 건너며 그 뒤 첫 행 종가에 청산한다
  (2026-12-24 사후 수정: 처음 선언은 빈 곳 직전 청산이었으나 미래를 아는 규칙이었다). 종목은 오늘 시점의 대형 5개(생존편향 있음).
"""
from __future__ import annotations

import argparse
import bisect
import csv
import gzip
import json
import math
import sys
from datetime import date, datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import experiments  # noqa: E402
from quant_core import anytime_valid, validation_lab as vl  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LAKE = ROOT / "market_data" / "lake"
CME = ROOT / "market_data" / "cme_futures"
RESULT = ROOT / "data" / "research" / "structural_arb_result.json"

LEVERAGE = 2.0
CONFIGS = {f"w{w}_t{int(t * 100)}": {"window": w, "threshold": t} for w in (3, 7, 14) for t in (0.05, 0.10)}
PRIMARY = "w7_t10"
ANN = 365
# e-process 의 bound 는 자료를 보기 전에 모형에서 유도한다. 현물 >= 0, 격리 증거금, 편도 비용 < 유지증거금률이라
# 슬리브 자본은 음수가 되지 않는다(하루 손실 <= 100%). 여기에 차감하는 rf 의 상한(연 100% 가정)을 더한다.
RF_ANN_CAP = 1.0
EBOUND = 1.0 + RF_ANN_CAP / ANN
# 가정: 편도 비율(수수료, 슬리피지)과 유지증거금률. 실제 계정 등급에 따라 다르다.
COSTS = {"spot_fee": 0.0010, "perp_fee": 0.0005, "slip_major": 0.0002, "slip_alt": 0.0005}
MMR = {"major": 0.005, "alt": 0.01}
MAJORS = ("BTCUSDT", "ETHUSDT")
CRISES = {"covid_2020_03": ("2020-03-01", "2020-03-31"), "crash_2021_05": ("2021-05-10", "2021-05-31"),
          "luna_2022_05": ("2022-05-05", "2022-05-31"), "ftx_2022_11": ("2022-11-05", "2022-11-30"),
          "unwind_2024_08": ("2024-08-01", "2024-08-15")}


# ---------------------------------------------------------------- (a) 펀딩 캐리

def simulate(x: dict, window: int, threshold: float, leverage: float = LEVERAGE, cost_mult: float = 1.0,
             major: bool = True, rf: np.ndarray | None = None) -> dict:
    """x: spot, perp, high, f00, frest 배열(+ 있으면 dates). rf 는 행별 일 무위험(쉬는 날에만 적립, 없으면 0).

    ret[t]·held[t] 는 x[:t+1] 에만 의존한다. 빈 구간은 미리 알 수 없으므로 들고 건너고,
    빈 구간 뒤 첫 행(t)의 종가에 청산한다. 빠진 날의 펀딩·고가(청산 위험)는 반영되지 않는다.
    """
    s, p, h = (np.asarray(x[k], float) for k in ("spot", "perp", "high"))
    f00, frest = np.asarray(x["f00"], float), np.asarray(x["frest"], float)
    fsum = f00 + frest
    slip = COSTS["slip_major" if major else "slip_alt"]
    cs, cp = (COSTS["spot_fee"] + slip) * cost_mult, (COSTS["perp_fee"] + slip) * cost_mult
    mmr = MMR["major" if major else "alt"]
    n = len(s)
    rf = np.zeros(n) if rf is None else np.asarray(rf, float)
    gap = np.zeros(n, bool)   # gap[t]: t-1 행과 t 행 사이에 빠진 날이 있다
    if "dates" in x:
        gap[1:] = np.diff([date.fromisoformat(d).toordinal() for d in x["dates"]]) != 1
    ret, held = np.zeros(n), np.zeros(n, bool)
    ret[:1] = rf[:1]
    q = margin = 0.0
    equity, entries, liquidations, rebalances = 1.0, 0, 0, 0
    for t in range(1, n):
        start = equity
        recent = fsum[max(0, t - 3):t].mean()
        if q > 0:
            want = t >= 3 and recent > 0
        else:
            want = t >= max(window, 3) and fsum[t - window:t].mean() * ANN > threshold and recent > 0
        entered = False
        target = equity * leverage / (leverage + 1) / s[t - 1]
        if q > 0 and not want:
            equity -= q * (s[t - 1] * cs + p[t - 1] * cp)
            q = margin = 0.0
        elif want and q == 0:
            equity -= target * (s[t - 1] * cs + p[t - 1] * cp)
            q, entered = target, True
            margin = equity - q * s[t - 1]
            entries += 1
        elif want and not leverage / 2 <= q * p[t - 1] / max(margin, 1e-12) <= leverage * 1.5:
            equity -= abs(target - q) * (s[t - 1] * cs + p[t - 1] * cp)
            q = target
            margin = equity - q * s[t - 1]
            rebalances += 1
        deployed = q > 0
        if q > 0:
            held[t] = True
            fund = (frest[t] + (0.0 if entered else f00[t])) * q * p[t - 1]
            worst = margin + min(fund, 0.0) - q * (h[t] - p[t - 1])
            if worst <= mmr * q * h[t]:
                # 격리 증거금 전액 상실, 남은 현물은 당일 종가에 매도.
                equity = q * s[t] * (1 - cs)
                q = margin = 0.0
                liquidations += 1
            else:
                margin += fund - q * (p[t] - p[t - 1])
                equity = q * s[t] + margin
        if q > 0 and gap[t]:   # 결측은 t 행을 받은 뒤에야 안다
            equity -= q * (s[t] * cs + p[t] * cp)
            q = margin = 0.0
        if not deployed:
            equity *= 1.0 + rf[t]
        ret[t] = equity / start - 1.0
    return {"ret": ret, "held": held, "open": q > 0, "entries": entries, "liquidations": liquidations, "rebalances": rebalances}


def load_symbol(path: Path) -> dict:
    with gzip.open(path, "rt") as f:
        rows = list(csv.DictReader(f))
    keys = {"spot": "spot_close", "perp": "perp_close", "high": "perp_high", "f00": "funding_00",
            "frest": "funding_rest"}
    out = {k: np.array([float(r[v]) for r in rows]) for k, v in keys.items()}
    out["dates"] = [r["date"] for r in rows]
    return out


def load_close(name: str) -> tuple[list[str], np.ndarray]:
    with gzip.open(CME / f"{name}_.csv.gz", "rt") as f:
        rows = [r for r in csv.DictReader(f) if r["close"]]
    return [r["time"][:10] for r in rows], np.array([float(r["close"]) for r in rows])


def rf_daily(dates: list[str], irx_dates: list[str], irx: np.ndarray) -> np.ndarray:
    """날짜 d 에는 d 이전에 알려진 마지막 ^IRX(연 %)를 쓴다."""
    out = np.zeros(len(dates))
    for i, d in enumerate(dates):
        j = bisect.bisect_left(irx_dates, d) - 1
        out[i] = irx[j] / 100.0 / ANN if j >= 0 else 0.0   # 첫 고시 전에는 미래값을 쓰지 않는다
    return out


def date_gaps(dates: list[str]) -> dict:
    d = np.diff([date.fromisoformat(v).toordinal() for v in dates])
    return {"gaps": int((d != 1).sum()), "missing_days": int((d[d > 1] - 1).sum())}


def portfolio(data: dict, cfg: dict, irx: tuple | None = None, **kw) -> tuple[list[str], np.ndarray, dict]:
    """슬리브별 복리 자본 가중 수익. 종목 간 재배분은 하지 않는다(비용 없는 재조정 가정 제거).
    새로 상장된 슬리브는 그날의 평균 자본으로 들어오며 기존 보유분 축소 비용을 낸다.
    상장 뒤 자료가 없는 날의 슬리브는 rf(없으면 0)를 번다. 먼저 끝나는 슬리브는 청산 비용을 낸다."""
    total: dict = {}
    held: dict = {}
    legs: dict = {}
    deployed_share = LEVERAGE / (LEVERAGE + 1)   # 슬리브 자본 대비 한 다리 명목(근사)
    end = max(x["dates"][-1] for x in data.values())
    mult = kw.get("cost_mult", 1.0)
    stats = {}
    for sym, x in data.items():
        idle = None if irx is None else rf_daily(x["dates"], *irx)
        r = simulate(x, cfg["window"], cfg["threshold"], major=sym in MAJORS, rf=idle, **kw)
        stats[sym] = {"entries": r["entries"], "liquidations": r["liquidations"], "rebalances": r["rebalances"],
                      "days_held_share": round(float(r["held"].mean()), 3)}
        slip = COSTS["slip_major" if sym in MAJORS else "slip_alt"]
        legs[sym] = (COSTS["spot_fee"] + COSTS["perp_fee"] + 2 * slip) * mult * deployed_share
        ret = np.array(r["ret"], float)
        if r["open"]:   # 표본 끝까지 연 포지션도 청산 비용을 낸다
            ret[-1] -= legs[sym]
        for d, v, h in zip(x["dates"], ret, r["held"]):
            total.setdefault(d, {})[sym] = v
            held.setdefault(d, {})[sym] = bool(h)
    dates = sorted(total)
    cap: dict = {}
    out = np.zeros(len(dates))
    open_: dict = {}
    for i, d in enumerate(dates):
        day = dict(total[d])
        start = float(np.mean(list(cap.values()))) if cap else 1.0
        new = [s for s in day if s not in cap]
        cost = 0.0
        if cap and new:
            old = sum(cap.values())
            cost = len(new) * start / (old + len(new) * start) * sum(cap[s] * legs[s] for s in cap if open_.get(s)) / old
        for s in new:
            cap[s] = start
        idle = 0.0 if irx is None else float(rf_daily([d], *irx)[0])
        for s in cap:   # 자료 빈 날에도 들고 있던 슬리브는 rf 를 받지 않는다
            if s not in day:
                day[s] = 0.0 if open_.get(s) and d <= data[s]["dates"][-1] else idle
        out[i] = sum(cap[s] * v for s, v in day.items()) / sum(cap.values()) - cost
        open_.update(held[d])
        for s, v in day.items():
            cap[s] *= 1 + v
    return dates, out, stats


def performance(r: np.ndarray, rf: np.ndarray) -> dict:
    ex = r - rf
    curve = np.cumprod(1 + r)
    peak = np.maximum.accumulate(np.maximum(curve, 1.0))
    return {"cagr": round(float(curve[-1] ** (ANN / len(r)) - 1), 5),
            "ann_excess_mean": round(float(ex.mean() * ANN), 5),
            "ann_vol": round(float(r.std(ddof=1) * math.sqrt(ANN)), 5),
            "excess_sharpe": round(vl.sharpe(ex) * math.sqrt(ANN), 3),
            "max_drawdown": round(float((curve / peak - 1).min()), 5),
            "worst_day": round(float(r.min()), 5)}


def crisis_windows(dates: list[str], r: np.ndarray, rf: np.ndarray) -> dict:
    out = {}
    for name, (a, b) in CRISES.items():
        m = np.array([a <= d <= b for d in dates])
        if m.any():
            out[name] = {"days": int(m.sum()), "return": round(float(np.prod(1 + r[m]) - 1), 5),
                         "excess": round(float((r[m] - rf[m]).sum()), 5), "worst_day": round(float(r[m].min()), 5)}
    return out


def tail_scenarios(ann_excess: float, leverage: float = LEVERAGE) -> dict:
    """자본 1 기준 손실. 과거 자료에 없는 사건이라 전부 가정값이다."""
    notional = leverage / (leverage + 1)
    sc = {"exchange_failure_recovery_0": 1.0,
          "exchange_failure_recovery_30pct": 0.7,
          "adl_hedge_lost_then_spot_minus_30pct": round(notional * 0.30, 4),
          "stablecoin_depeg_20pct_on_margin": round((1 - notional) * 0.20, 4),
          "stablecoin_depeg_20pct_all_quoted_in_stable": 0.20}
    return {name: {"loss": v, "breaches_3pct_daily": v > 0.03,
                   "breakeven_annual_probability": round(max(ann_excess, 0.0) / v, 4)} for name, v in sc.items()}


def verdict(gates: dict) -> str:
    """통과해도 PASS 가 아니다: 거래소 부도 위험 미모형 + 집행 불가 장소."""
    return "RESEARCH_ONLY" if gates and all(v is True for v in gates.values()) else "REJECTED"


def gate_stats(nets: dict, table: dict, rf: np.ndarray, dates: list[str], primary: str, prior: int) -> tuple[dict, dict, dict]:
    """설정별 순수익·성과표에서 통계, 관문, 위기 구간을 만든다."""
    matrix = np.column_stack([nets[n] - rf for n in nets])
    ex = nets[primary] - rf
    cut = int(len(ex) * 0.8)
    try:
        e = anytime_valid.e_process(ex, bound=EBOUND)
        evalue = {"final": float(e[-1]), "max": float(e.max()), "bound": EBOUND,
                  "note": "bound 약 1 이라 검정력이 거의 없다. 미달은 우위가 없다는 증거가 아니다"}
    except ValueError as err:
        evalue = {"final": None, "max": None, "bound": EBOUND, "error": str(err)}
    crises = crisis_windows(dates, nets[primary], rf)
    n_trials = max(1, prior + len(nets))
    stats = {"dsr_raw": vl.deflated_sharpe(ex, n_trials=n_trials), "dsr_raw_trials": n_trials,
             "dsr_effective": vl.dsr_effective(ex, matrix), "n_eff": vl.effective_trials(matrix),
             "dsr_effective_note": f"이번 {len(nets)}개 설정의 상관만 반영(관대)",
             "pbo": vl.pbo(matrix), "spa_p": vl.hansen_spa(matrix)["p_value"],
             "net_excess_sharpe_2x_cost": table[primary]["cost_2x"]["excess_sharpe"],
             "last20pct_excess_sharpe": vl.sharpe(ex[cut:]) * math.sqrt(ANN), "last20pct_from": dates[cut],
             "last20pct_ann_excess": float(ex[cut:].mean() * ANN), "evalue": evalue}
    worst = min((c["return"] for c in crises.values()), default=None)
    gates = {"dsr_raw": stats["dsr_raw"] >= 0.95, "dsr_effective": stats["dsr_effective"] >= 0.95,
             "pbo": stats["pbo"] <= 0.2, "spa": stats["spa_p"] <= 0.05,
             "cost_2x": stats["net_excess_sharpe_2x_cost"] > 0, "last20pct": stats["last20pct_excess_sharpe"] > 0,
             "crisis": worst is not None and worst >= -0.03,
             "evalue": evalue["final"] is not None and evalue["final"] >= 20}
    gates = {k: bool(v) for k, v in gates.items()}
    return stats, gates, crises


def funding_carry(record: bool) -> dict:
    data = {p.name.split("_")[1].split(".")[0]: load_symbol(p) for p in sorted(LAKE.glob("funding_*.csv.gz"))}
    if not data:
        return {"status": "NO_DATA", "verdict": "REJECTED", "note": "scripts/funding_data.py 를 먼저 실행"}
    irx_dates, irx = load_close("IRX")
    prior = int(experiments.summary()["tried"])
    nets, nets2, table, zero, dates, rf = {}, {}, {}, {}, None, None
    for name, cfg in CONFIGS.items():
        dates, r, stats = portfolio(data, cfg, irx=(irx_dates, irx))
        _, r2, _ = portfolio(data, cfg, irx=(irx_dates, irx), cost_mult=2.0)
        _, r0, _ = portfolio(data, cfg)
        _, r02, _ = portfolio(data, cfg, cost_mult=2.0)
        rf = rf_daily(dates, irx_dates, irx)
        nets[name], nets2[name] = r, r2
        table[name] = {**performance(r, rf), "cost_2x": performance(r2, rf), "by_symbol": stats}
        zero[name] = {**performance(r0, rf), "cost_2x": performance(r02, rf)}
    ex = nets[PRIMARY] - rf
    stats, gates, crises = gate_stats(nets, table, rf, dates, PRIMARY, prior)
    v = verdict(gates)
    if record:
        for name in CONFIGS:
            experiments.log(f"structural_arb:funding_carry:{name}", 1, [],
                            f"{v} excess_sharpe={table[name]['excess_sharpe']} primary={name == PRIMARY}")
    by_year = {y: round(float(ex[[d[:4] == y for d in dates]].sum()), 5) for y in sorted({d[:4] for d in dates})}
    return {"status": "MEASURED", "verdict": v, "primary": PRIMARY, "leverage": LEVERAGE,
            "period": [dates[0], dates[-1]], "days": len(dates), "symbols": list(data), "configs": table,
            "statistics": stats, "gates": gates, "crisis": crises, "excess_sum_by_year": by_year,
            "rf_ann_mean": float(rf.mean() * ANN), "tail_scenarios": tail_scenarios(table[PRIMARY]["ann_excess_mean"]),
            "assumptions": {"costs_one_way": COSTS, "mmr": MMR, "idle_capital_yield": "^IRX (undeployed sleeves only)",
                            "deployed_capital_yield": 0.0, "evalue_bound": "1 + RF_ANN_CAP/365", "rf_ann_cap": RF_ANN_CAP},
            "date_gaps": {s: date_gaps(x["dates"]) for s, x in data.items()},
            "sensitivity": {"label": "SENSITIVITY: old assumption, idle capital yields 0 (not used for gates)",
                            "configs": zero},
            "limits": ["빈 날짜 구간의 펀딩·장중 고가(청산 위험)는 자료가 없어 미반영(구간 뒤 첫 종가에 청산)", "일봉 고가(최종가)로 청산 판정: 마크가격·장중 순서 미반영",
                       "펀딩 명목은 전일 선물 종가로 근사", "종목 선택 생존편향",
                       "거래소 부도·ADL·스테이블코인 디페그·출금 정지 미모형(tail_scenarios 는 가정)"]}


# ---------------------------------------------------------------- (b) 현물-선물 베이시스

def cash_and_carry() -> dict:
    return {"status": "UNMEASURABLE",
            "reason": "market_data/cme_futures 는 연속 근월물 1개 시계열이다. 만기별 가격(기간구조)과 만기일이 없고 "
                      "롤 조정이 섞여 있어 베이시스 수익률을 정직하게 계산할 수 없다. 동시각 현물 지수도 없다."}


# ---------------------------------------------------------------- (c) 옵션 내재금리, VIX 기간구조

def parity_rate(rows: list[dict], asof: date, expiry: str, commission: float = 0.0065) -> dict | None:
    """C-P = A - DF*K 회귀 기울기와 박스 실행가격(호가)으로 내재금리(연속, 연율). commission 은 주당 다리별."""
    t = (date.fromisoformat(expiry) - asof).days / 365.0
    quotes: dict = {}
    for r in rows:
        if r["expiry"] == expiry and r["bid"] > 0 and r["ask"] >= r["bid"]:
            quotes.setdefault(r["strike"], {})[r["kind"]] = (r["bid"], r["ask"])
    both = {k: v for k, v in quotes.items() if "call" in v and "put" in v}
    if t <= 0 or len(both) < 5:
        return None
    mid = {k: (sum(v["call"]) - sum(v["put"])) / 2 for k, v in both.items()}
    atm = min(mid, key=lambda k: abs(mid[k]))
    ks = sorted(k for k in mid if abs(k / atm - 1) <= 0.05)
    if len(ks) < 5:
        return None
    slope = float(np.polyfit(ks, [mid[k] for k in ks], 1)[0])
    k1, k2 = ks[0], ks[-1]
    lo, hi = both[k1], both[k2]
    pay = lo["call"][1] - hi["call"][0] + hi["put"][1] - lo["put"][0] + 4 * commission
    get = lo["call"][0] - hi["call"][1] + hi["put"][0] - lo["put"][1] - 4 * commission

    def rate(price):
        return math.log((k2 - k1) / price) / t if price > 0 else None

    return {"expiry": expiry, "t_years": round(t, 4), "strikes": len(ks), "box": [k1, k2],
            "mid_parity_rate": math.log(-1 / slope) / t if slope < 0 else None,
            "box_lend_rate_executable": rate(pay), "box_borrow_rate_executable": rate(get)}


def options_section() -> dict:
    irx_dates, irx = load_close("IRX")
    out = {}
    files = sorted((LAKE / "options").glob("*/*/*.json.gz"))
    for f in files:
        with gzip.open(f, "rt") as fh:
            snap = json.load(fh)
        asof = datetime.fromisoformat(snap["captured_at"]).date()
        rates = [parity_rate(snap["rows"], asof, e) for e in sorted({r["expiry"] for r in snap["rows"]})
                 if (date.fromisoformat(e) - asof).days >= 30]
        rates = [r for r in rates if r]
        rf = float(rf_daily([asof.isoformat()], irx_dates, irx)[0] * ANN)

        def med(key):
            v = [r[key] for r in rates if r[key] is not None]
            return round(float(np.median(v)), 5) if v else None

        out[f"{snap['symbol']}@{snap['captured_at'][:19]}"] = {
            "expiries_used": len(rates), "irx": round(rf, 5), "median_mid_parity_rate": med("mid_parity_rate"),
            "median_box_lend": med("box_lend_rate_executable"),
            "median_box_borrow": med("box_borrow_rate_executable"), "by_expiry": rates}
    return {"status": "SMALL_SAMPLE" if files else "NO_DATA", "snapshots": len(files), "results": out,
            "caveats": ["스냅샷 1시점뿐이라 통계 검정 불가", "SPY/QQQ 는 미국형: 조기행사 때문에 패리티는 근사",
                        "13:05 UTC(미국 장 전) 호가라 실행 가능성 미확인", "핀·배정 위험, 증거금 요건 미반영"]}


def vix_term_structure() -> dict:
    d1, v1 = load_close("VIX")
    d3, v3 = load_close("VIX3M")
    a, b = dict(zip(d1, v1)), dict(zip(d3, v3))
    days = sorted(set(a) & set(b))
    ratio = np.array([a[d] / b[d] for d in days])
    return {"status": "DESCRIPTIVE_ONLY", "days": len(days), "period": [days[0], days[-1]],
            "contango_share": round(float((ratio < 1).mean()), 4), "median_ratio": round(float(np.median(ratio)), 4),
            "latest_ratio": round(float(ratio[-1]), 4),
            "note": "지수는 거래할 수 없다. VIX 선물 만기별 자료가 없어 수익률은 측정하지 않는다."}


# ---------------------------------------------------------------- (d) Grinold-Kahn

def grinold_kahn_frontier(ic: float, breadth: float, cost_bps: float, turnover: float, vol: float,
                          tc: float = 1.0, max_leverage: float = 3.0, daily_loss: float = 0.028,
                          kelly_fraction: float = 0.25) -> dict:
    """IR = TC*IC*sqrt(breadth). turnover: 연간 편도 거래금액/자본, cost_bps: 편도, vol: 연율(레버리지 1).

    safe_leverage = min(부분 켈리, 3시그마 하루 손실 예산, 장소 상한). 순알파<=0 이면 0.
    """
    if not (-1 <= ic <= 1) or breadth <= 0 or vol <= 0 or cost_bps < 0 or turnover < 0 or not 0 <= tc <= 1:
        raise ValueError("입력 범위 오류")
    gross = tc * ic * math.sqrt(breadth) * vol
    cost = turnover * cost_bps / 1e4
    net = gross - cost
    lev = 0.0
    if net > 0:
        lev = min(kelly_fraction * net / vol**2, daily_loss / (3 * vol / math.sqrt(252)), max_leverage)
    return {"ir_gross": gross / vol, "ir_net": net / vol, "alpha_gross": gross, "cost_drag": cost,
            "alpha_net": net, "breakeven_ic": cost / (tc * math.sqrt(breadth) * vol) if tc > 0 else None,
            "safe_leverage": lev, "expected_net_at_safe_leverage": lev * net}


VENUES = {  # 모두 가정값(측정 아님)
    "toss_us_equity_long_only": {"ic": 0.02, "breadth": 250, "cost_bps": 15, "turnover": 12, "vol": 0.18,
                                 "tc": 0.4, "max_leverage": 1.0},
    "cme_micro_futures_paper": {"ic": 0.02, "breadth": 100, "cost_bps": 2, "turnover": 20, "vol": 0.15,
                                "tc": 0.6, "max_leverage": 3.0},
    "crypto_perp_not_executable": {"ic": 0.02, "breadth": 200, "cost_bps": 8, "turnover": 30, "vol": 0.60,
                                   "tc": 0.7, "max_leverage": 2.0},
}


def run(record: bool = True, out: Path = RESULT) -> dict:
    res = {"generated_at": datetime.now().isoformat(timespec="seconds"), "scope": "research/paper only; no orders",
           "declared": {"configs": CONFIGS, "primary": PRIMARY, "counterparty": "레버리지 롱 수요가 펀딩을 지불"},
           "funding_carry": funding_carry(record), "cash_and_carry": cash_and_carry(),
           "options_implied_rate": options_section(), "vix_term_structure": vix_term_structure(),
           "grinold_kahn": {"label": "ASSUMPTION: IC·breadth·비용·회전·변동성 모두 가정값",
                            "venues": {k: {"assumptions": a, "result": grinold_kahn_frontier(**a)}
                                       for k, a in VENUES.items()}}}
    res["verdict"] = res["funding_carry"]["verdict"]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1, allow_nan=False, default=float), encoding="utf-8")
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-record", action="store_true", help="실험 장부에 남기지 않음(개발용)")
    res = run(record=not ap.parse_args().no_record)
    fc = res["funding_carry"]
    print("verdict", res["verdict"])
    if fc["status"] == "MEASURED":
        print(json.dumps({"primary": {k: v for k, v in fc["configs"][PRIMARY].items() if k != "by_symbol"},
                          "stats": fc["statistics"], "gates": fc["gates"], "crisis": fc["crisis"],
                          "by_year": fc["excess_sum_by_year"], "date_gaps": fc["date_gaps"],
                          "zero_yield_primary": fc["sensitivity"]["configs"][PRIMARY],
                          "liq": {s: v["liquidations"] for s, v in fc["configs"][PRIMARY]["by_symbol"].items()}},
                         default=float))
    print(json.dumps({k: {x: y for x, y in v.items() if x != "by_expiry"}
                      for k, v in res["options_implied_rate"]["results"].items()}))
    print(json.dumps({k: v for k, v in res["vix_term_structure"].items() if k != "note"}))
    print(json.dumps({k: [round(v["result"][x], 4) for x in ("ir_net", "breakeven_ic", "safe_leverage")]
                      for k, v in res["grinold_kahn"]["venues"].items()}))


if __name__ == "__main__":
    main()
