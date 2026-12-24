"""폐쇄형펀드(CEF) NAV 할인율 평균회귀 (사전 등록, 연구 전용, 주문 없음).

상대방: 분배금 삭감·연말 절세·공포로 NAV 아래에서 던지는 개인 보유자. 차익거래자는 공매도·규모 제약으로 늦다.
신호: 할인율(종가/NAV-1)의 직전 W일 z 점수가 가장 낮은 20% 동일가중, 21거래일마다 교체.
체결: t 종가·NAV 로 정하고 t+1 종가에 체결(수익은 t+2 부터). 비용 편도 25bp(2배 50bp).
판정 수익: 전략 - 같은 유니버스 동일가중(비용 0) = 능동 수익. 연 252일.
관문: DSR(raw, effective)>=0.95, PBO<=0.2, SPA<=0.05, 2배비용 샤프>0, 마지막 20%>0,
위기 구간 능동 수익>=-3%, e-value>=20(bound 0.10), 생존편향 없음.
유니버스가 현재 상장 펀드뿐이라 마지막 관문은 실패한다. 따라서 이 시험의 최선은 전진검증 후보 판정이다.
"""
from __future__ import annotations

import argparse
import json
import math
from datetime import datetime
from pathlib import Path

import numpy as np

import experiments
import structural_arb_lab as sa
from quant_core import anytime_valid
from quant_core import validation_lab as vl

ROOT = Path(__file__).resolve().parent.parent
LAKE = ROOT / "market_data" / "lake" / "cef_nav.csv.gz"
RESULT = ROOT / "data" / "research" / "cef_discount_result.json"
ANN = 252
COST, REBALANCE, TOP_FRAC, MIN_NAMES, EBOUND, MAX_DISC, MAX_JUMP = 0.0025, 21, 0.2, 30, 0.10, 0.5, 0.4
CONFIGS = {"Z252": {"window": 252}, "Z126": {"window": 126}, "LEVEL": {"window": 0}}
PRIMARY = "Z252"
CRISES = {"gfc_2008": ("2008-09-01", "2009-03-31"), "covid_2020": ("2020-02-20", "2020-04-30"),
          "rates_2022": ("2022-01-01", "2022-10-31")}
UNIVERSE = """ADX GAB GAM USA ASG CET PEO BOE BGY BDJ BME BST BUI CII ETY ETV ETW ETB ETG ETJ ETO EOI EOS EVT EXG
EXD NFJ NIE NCZ NCV UTG UTF RQI RNP RFI RLTY JRS NRO IGR AWP AOD AGD ACP FAX FCO IAF PDI PTY PCN PCM PHK PKO PFL PFN
PML PMF PMX PCQ PCK PNF PNI PYN DSL DBL GOF JQC JFR NSL EFT EFR EVV EVG HIX HIO HYT DSU FRA BGT BLW BKT BTZ HYB
NEA NAD NVG NZF NUV NMZ NAC NKX NXP VMO VKQ VGM IIM MUJ MHD MQY MYD MUC MVF BFK BLE IQI KTF DSM LEO
WIA WIW ERC EAD ERH DNP GDV GUT GGN STK QQQX SPXX DIAX JPC JPS FFC FPF HPI HPS HPF PDT LDP PSF FLC KYN TYG""".split()
HYPOTHESIS = {"statement": "CEF 의 자기 이력 대비 NAV 할인 확대 분위는 같은 CEF 유니버스를 비용 후 초과한다",
              "name": "CEF 할인율 평균회귀", "mechanism": "분배 삭감·절세·공포로 NAV 아래에 던지는 개인 보유자에게 유동성 공급"}


def nav_ticker(sym: str) -> str:
    return f"X{sym}X"


def download(path: Path = LAKE) -> None:
    import pandas as pd
    import yfinance as yf

    def pull(tickers: list[str]):
        return yf.download(tickers, period="max", auto_adjust=False, progress=False, threads=4)

    px, nav = pull(UNIVERSE), pull([nav_ticker(s) for s in UNIVERSE])
    frames = []
    for s in UNIVERSE:
        try:
            f = pd.DataFrame({"close": px["Close"][s], "adj": px["Adj Close"][s], "nav": nav["Close"][nav_ticker(s)]})
        except KeyError:
            continue
        f = f.dropna(how="all")
        if f["nav"].count() and f["close"].count():
            frames.append(f.assign(symbol=s))
    out = pd.concat(frames)
    out.index.name = "date"
    path.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(path)


def load(path: Path = LAKE) -> dict:
    import pandas as pd
    wide = pd.read_csv(path, parse_dates=["date"]).pivot_table(index="date", columns="symbol",
                                                               values=["close", "adj", "nav"], dropna=False)
    return {"dates": [d.strftime("%Y-%m-%d") for d in wide.index], "symbols": list(wide["close"].columns),
            **{k: wide[k].to_numpy(float) for k in ("close", "adj", "nav")}}


def signals(close: np.ndarray, nav: np.ndarray, window: int) -> tuple[np.ndarray, np.ndarray]:
    """(점수, 자격). 점수는 t 까지의 자료만 쓰며 낮을수록 싸다. window=0 은 할인율 수준."""
    import pandas as pd
    with np.errstate(divide="ignore", invalid="ignore"):
        disc = close / nav - 1.0
    disc[~(np.abs(disc) <= MAX_DISC)] = np.nan
    d = pd.DataFrame(disc)
    # 자격은 모든 설정이 같다(직전 252행 중 200개 이상): 같은 유니버스에서 비교한다.
    ok = (d.rolling(252, min_periods=200).count().to_numpy() >= 200) & np.isfinite(disc)
    if not window:
        return np.where(ok, disc, np.nan), ok
    roll = d.rolling(window, min_periods=int(window * 0.8))
    with np.errstate(divide="ignore", invalid="ignore"):
        z = (disc - roll.mean().to_numpy()) / roll.std().to_numpy()
    ok = ok & np.isfinite(z)
    return np.where(ok, z, np.nan), ok


def returns_from(adj: np.ndarray) -> tuple[np.ndarray, int]:
    """일 총수익. 결측은 다음 관측에서 한 번에 반영하고, 40% 넘는 변동은 자료 오류로 0 처리해 센다."""
    import pandas as pd
    filled = pd.DataFrame(adj).ffill().to_numpy()
    r = np.zeros_like(filled)
    with np.errstate(divide="ignore", invalid="ignore"):
        r[1:] = filled[1:] / filled[:-1] - 1.0
    r[~np.isfinite(r)] = 0.0
    bad = np.abs(r) > MAX_JUMP
    r[bad] = 0.0
    return r, int(bad.sum())


def simulate(score: np.ndarray, ok: np.ndarray, ret: np.ndarray, start: int, cost_mult: float = 1.0) -> dict:
    """book[i], bench[i] 는 날짜 start+2+i 의 수익. 비중은 이틀 전 자료로 정한다."""
    n, k = score.shape
    w, b = np.zeros(k), np.zeros(k)
    book, bench, turnover = [], [], 0.0
    for t in range(start + 1, n):
        day = (t - start - 1) % REBALANCE == 0
        r_book, r_bench = float(w @ ret[t]), float(b @ ret[t])
        w, b = w * (1 + ret[t]) / (1 + r_book), b * (1 + ret[t]) / (1 + r_bench)
        cost = 0.0
        if day:                                  # t-1 신호를 t 종가에 체결
            idx = np.flatnonzero(ok[t - 1])
            if len(idx):
                pick = idx[np.argsort(score[t - 1, idx], kind="stable")][:max(1, int(len(idx) * TOP_FRAC))]
                target = np.zeros(k)
                target[pick] = 1.0 / len(pick)
                traded = float(np.abs(target - w).sum())
                turnover += traded
                cost = traded * COST * cost_mult
                w = target
                b = np.zeros(k)
                b[idx] = 1.0 / len(idx)
        if t >= start + 2:
            book.append((1 + r_book) * (1 - cost) - 1)
            bench.append(r_bench)
        else:
            entry_cost = cost
    book_arr = np.array(book)
    if len(book_arr):
        book_arr[0] = (1 + book_arr[0]) * (1 - entry_cost) - 1   # 첫 진입 비용
    return {"book": book_arr, "bench": np.array(bench), "turnover": turnover}


def sharpe(x: np.ndarray) -> float:
    return float(vl.sharpe(x) * math.sqrt(ANN))


def evaluate(data: dict, rf: np.ndarray, prior: int) -> dict:
    ret, bad = returns_from(data["adj"])
    sig = {n: signals(data["close"], data["nav"], c["window"]) for n, c in CONFIGS.items()}
    enough = np.ones(len(ret), bool)
    for _, ok in sig.values():
        enough &= ok.sum(axis=1) >= MIN_NAMES
    start = int(np.argmax(enough))
    if not enough[start]:
        raise ValueError("자격 종목이 MIN_NAMES 에 못 미친다")
    dates, rf = data["dates"][start + 2:], rf[start + 2:]
    active, table = {}, {}
    for name, (score, ok) in sig.items():
        one, two = simulate(score, ok, ret, start), simulate(score, ok, ret, start, 2.0)
        active[name] = one["book"] - one["bench"]
        table[name] = {"active_sharpe": round(sharpe(active[name]), 3),
                       "active_sharpe_2x_cost": round(sharpe(two["book"] - two["bench"]), 3),
                       "ann_active": round(float(active[name].mean() * ANN), 5),
                       "long_only_excess_sharpe": round(sharpe(one["book"] - rf), 3),
                       "bench_excess_sharpe": round(sharpe(one["bench"] - rf), 3),
                       "long_only_max_drawdown": round(float(vl_drawdown(one["book"])), 4),
                       "annual_turnover": round(one["turnover"] / (len(active[name]) / ANN), 2)}
    ex = active[PRIMARY]
    matrix = np.column_stack(list(active.values()))
    cut = int(len(ex) * 0.8)
    crisis = {}
    for name, (a, b) in CRISES.items():
        m = np.array([a <= d <= b for d in dates])
        if m.any():
            crisis[name] = round(float(ex[m].sum()), 5)
    try:
        evalue = float(anytime_valid.e_process(ex, bound=EBOUND)[-1])
    except ValueError:
        evalue = None
    trials = prior + len(active)
    stats = {"dsr_raw": vl.deflated_sharpe(ex, n_trials=trials), "dsr_raw_trials": trials,
             "dsr_effective": vl.dsr_effective(ex, matrix), "n_eff": vl.effective_trials(matrix),
             "pbo": vl.pbo(matrix), "spa_p": vl.hansen_spa(matrix)["p_value"],
             "last20pct_sharpe": round(sharpe(ex[cut:]), 3), "last20pct_from": dates[cut], "evalue": evalue}
    gates = {"dsr_raw": stats["dsr_raw"] >= 0.95, "dsr_effective": stats["dsr_effective"] >= 0.95,
             "pbo": stats["pbo"] <= 0.2, "spa": stats["spa_p"] <= 0.05,
             "cost_2x": table[PRIMARY]["active_sharpe_2x_cost"] > 0, "last20pct": stats["last20pct_sharpe"] > 0,
             "crisis": bool(crisis) and min(crisis.values()) >= -0.03,
             "evalue": evalue is not None and evalue >= 20, "survivorship_free": False}
    gates = {g: bool(v) for g, v in gates.items()}
    return {"verdict": sa.verdict(gates), "primary": PRIMARY, "period": [dates[0], dates[-1]], "days": len(dates),
            "symbols": len(data["symbols"]), "bad_return_cells": bad, "configs": table, "statistics": stats,
            "gates": gates, "crisis_active": crisis,
            "forward_candidate": all(v for g, v in gates.items() if g != "survivorship_free")}


def vl_drawdown(r: np.ndarray) -> float:
    curve = np.cumprod(1 + r)
    return float((curve / np.maximum.accumulate(np.maximum(curve, 1.0)) - 1).min())


def register() -> str:
    import alpha_factory as af
    spec = {"configs": CONFIGS, "primary": PRIMARY, "cost_per_side": COST, "rebalance_days": REBALANCE,
            "top_frac": TOP_FRAC, "min_names": MIN_NAMES, "evalue_bound": EBOUND, "crises": CRISES,
            "universe": UNIVERSE, "extra_gate": "survivorship_free"}
    return af.register_presets({"CEF1": {**HYPOTHESIS, "spec": spec}}, "scripts/cef_discount_lab.py",
                               "human:cef_discount_lab")["CEF1"]


def run(out: Path = RESULT) -> dict:
    import alpha_factory as af
    if out.exists():
        raise SystemExit(f"이미 평가했다(한 번만 실행): {out}")
    hid = register()
    data = load()
    rf = sa.rf_daily(data["dates"], *sa.load_close("IRX")) * sa.ANN / ANN
    res = evaluate(data, rf, int(experiments.summary()["tried"]))
    for name, row in res["configs"].items():
        experiments.log(f"cef_discount:{name}", 1, [], f"{res['verdict']} active_sharpe={row['active_sharpe']}")
    res = {"generated_at": datetime.now().isoformat(timespec="seconds"), "scope": "research only; no orders",
           "hypothesis": hid, **res}
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1, allow_nan=False, default=float), encoding="utf-8")
    h = next(x for x in af.load() if x["id"] == hid)
    if res["verdict"] == "REJECTED" and h.get("status") == "specified":
        failed = ", ".join(g for g, v in res["gates"].items() if not v)
        af.reject(h, f"{PRIMARY} 능동샤프 {res['configs'][PRIMARY]['active_sharpe']}: 미달 {failed}", "gauntlet")
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=("register", "download", "run"))
    step = ap.parse_args().step
    if step == "register":
        print(register())
    elif step == "download":
        download()
    else:
        print(json.dumps(run(), ensure_ascii=False, indent=1, default=float))
