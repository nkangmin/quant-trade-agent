"""현물-분기선물 베이시스 캐리 연구 (연구·모의 전용). 주문 없음, 브로커 모듈 없음, 토스로 보내지 않는다.

사전 선언 (데이터를 받기 전에 고정)
- 거래 상대 메커니즘: 만기 있는 선물로 레버리지 롱을 잡으려는 수요가 현물보다 비싼 값을 낸다. 현물 롱 + 분기선물 숏은
  만기에 가격이 수렴할 때까지 대차대조표를 빌려주는 대가를 받는다.
- 대상: Binance BTC·ETH USDT 분기물 전부와 같은 거래소 현물 일봉. 종목별 자본 1/2 씩, 재배분 없음.
- 신호: t-1 종가의 연 베이시스 - ^IRX 가 문턱 h 를 넘고 만기까지 m 일 이상인 가장 가까운 계약을 t 종가에 진입한다.
  설정 4개: h∈{0%,5%} × m∈{14,30}. 주 설정 h5_m14. 선물 레버리지 2배 고정.
- 청산: 만기 하루 전 종가(그날까지 현물·선물 일봉 시각이 같다). 도중 청산 신호 없음. 비용은 양쪽 모두 taker.
- 관문: 펀딩 캐리 실험과 동일(structural_arb_lab.gate_stats). 모두 통과해도 RESEARCH_ONLY.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import experiments  # noqa: E402
import funding_data as fd  # noqa: E402
import structural_arb_lab as sa  # noqa: E402

RESULT = sa.ROOT / "data" / "research" / "basis_carry_result.json"
SYMBOLS = ("BTCUSDT", "ETHUSDT")
CONFIGS = {f"h{int(h * 100)}_m{m}": {"hurdle": h, "min_dte": m} for h in (0.0, 0.05) for m in (14, 30)}
PRIMARY = "h5_m14"
FIELDS = ["date", "expiry", "spot_close", "fut_close", "fut_high"]


def listing(sym: str) -> dict:
    """만기 코드(YYMMDD) → 월별 파일이 있는 달."""
    base = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision?delimiter=/&prefix=data/futures/um/monthly/klines/"
    out = {}
    for code in re.findall(rf"{sym}_(\d{{6}})/<", fd._get(f"{base}{sym}_").decode()):
        xml = fd._get(f"{base}{sym}_{code}/1d/").decode()
        out[code] = sorted(set(re.findall(r"-1d-(\d{4}-\d{2})\.zip<", xml)))
    return out


def download() -> None:
    for sym in SYMBOLS:
        spot: dict = {}
        rows = []
        for code, months in listing(sym).items():
            expiry = datetime.strptime(code, "%y%m%d").date().isoformat()
            for m in months:
                if m not in spot:
                    body, _ = fd.fetch(fd.urls(sym, m)["spot"])
                    spot[m] = {fd.when(r[0]).date().isoformat(): r[4] for r in body or []}
                body, _ = fd.fetch(f"{fd.BASE}/futures/um/monthly/klines/{sym}_{code}/1d/{sym}_{code}-1d-{m}.zip")
                for r in body or []:
                    d = fd.when(r[0]).date().isoformat()
                    if d in spot[m] and d < expiry:
                        rows.append([d, expiry, spot[m][d], r[4], r[2]])
        sa.LAKE.mkdir(parents=True, exist_ok=True)
        with gzip.open(sa.LAKE / f"basis_{sym}.csv.gz", "wt", newline="") as f:
            w = csv.writer(f)
            w.writerow(FIELDS)
            w.writerows(sorted(rows))
        print(sym, len(rows), "rows")


def load(sym: str) -> dict:
    """date → {expiry: (spot, fut, high)}."""
    out: dict = {}
    with gzip.open(sa.LAKE / f"basis_{sym}.csv.gz", "rt") as f:
        for r in csv.DictReader(f):
            out.setdefault(r["date"], {})[r["expiry"]] = tuple(float(r[k]) for k in FIELDS[2:])
    return out


def simulate(data: dict, rf: dict, hurdle: float, min_dte: int, cost_mult: float = 1.0,
             leverage: float = sa.LEVERAGE) -> dict:
    """data: load() 결과, rf: date → 일 무위험. ret[t] 는 t 일까지의 자료에만 의존한다."""
    cs = (sa.COSTS["spot_fee"] + sa.COSTS["slip_major"]) * cost_mult
    cp = (sa.COSTS["perp_fee"] + sa.COSTS["slip_major"]) * cost_mult
    mmr = sa.MMR["major"]
    dates = sorted(data)
    ret = np.zeros(len(dates))
    held = np.zeros(len(dates), dtype=bool)   # 그날 마감에 포지션 보유 여부
    equity, q, margin, expiry, mark, signal = 1.0, 0.0, 0.0, None, None, None
    entries = liquidations = held_days = 0
    for t, d in enumerate(dates):
        start = equity
        row = data[d]
        if t and (date.fromisoformat(d) - date.fromisoformat(dates[t - 1])).days != 1:
            signal = None   # 결측 구간 전의 신호는 버린다
        if q > 0:
            held_days += 1
            if expiry in row:
                s, f, h = row[expiry]
                if margin - q * (h - mark[1]) <= mmr * q * h:   # 격리 증거금 전액 상실, 현물은 종가 매도
                    equity, q = q * s * (1 - cs), 0.0
                    liquidations += 1
                else:
                    margin -= q * (f - mark[1])
                    equity, mark = q * s + margin, (s, f)
                    last = (date.fromisoformat(expiry) - timedelta(days=1)).isoformat()
                    if d >= last:
                        equity, q = equity - q * (s * cs + f * cp), 0.0
                    elif not leverage / 2 <= q * f / max(margin, 1e-12) <= leverage * 1.5:
                        target = equity * leverage / (leverage + 1) / s
                        equity -= abs(target - q) * (s * cs + f * cp)
                        q, margin = target, equity - target * s
            elif d >= expiry:   # 청산일 자료가 빠진 채 만기가 지나면 마지막 관측가로 청산
                equity, q = equity - q * (mark[0] * cs + mark[1] * cp), 0.0
        else:
            if signal in row:
                s, f, _ = row[signal]
                q = equity * leverage / (leverage + 1) / s
                equity -= q * (s * cs + f * cp)
                margin, expiry, mark = equity - q * s, signal, (s, f)
                entries += 1
            else:
                equity *= 1.0 + rf.get(d, 0.0)
        signal = None
        if q == 0:
            for e in sorted(row):
                dte = (date.fromisoformat(e) - date.fromisoformat(d)).days
                if dte >= min_dte:
                    s, f, _ = row[e]
                    if (f / s - 1) * 365 / dte - rf.get(d, 0.0) * sa.ANN > hurdle:
                        signal = e
                    break
        ret[t], held[t] = equity / start - 1.0, q > 0
    if q > 0:   # 표본 끝에 열린 포지션도 청산 비용을 낸다
        ret[-1] -= q * (mark[0] * cs + mark[1] * cp) / start
    return {"dates": dates, "ret": ret, "held": held, "entries": entries, "liquidations": liquidations,
            "days_held_share": round(held_days / len(dates), 3)}


def portfolio(data: dict, rf: dict, cfg: dict, **kw) -> tuple[list[str], np.ndarray, dict]:
    sims = {s: simulate(x, rf, cfg["hurdle"], cfg["min_dte"], **kw) for s, x in data.items()}
    dates = sorted(set().union(*(r["dates"] for r in sims.values())))
    curves = []
    for r in sims.values():
        day = dict(zip(r["dates"], r["ret"]))
        holding, filled = False, []
        hold = dict(zip(r["dates"], r["held"]))
        for d in dates:
            # 보유 중 결측일은 다음 관측일 손익에 포함되므로 무위험 이자를 따로 주지 않는다
            waiting = holding and d < r["dates"][-1]   # 자료가 끝난 뒤는 이미 청산된 현금이다
            filled.append(1 + day.get(d, 0.0 if waiting else rf.get(d, 0.0)))
            holding = hold.get(d, holding)
        curves.append(np.cumprod(filled))
    eq = np.mean(curves, axis=0)
    ret = eq / np.concatenate([[1.0], eq[:-1]]) - 1.0
    return dates, ret, {s: {k: r[k] for k in ("entries", "liquidations", "days_held_share")} for s, r in sims.items()}


def run(record: bool = True, out: Path = RESULT) -> dict:
    data = {s: load(s) for s in SYMBOLS}
    days = sorted(set().union(*data.values()))
    rf_arr = sa.rf_daily(days, *sa.load_close("IRX"))
    rf = dict(zip(days, rf_arr))
    prior = int(experiments.summary()["tried"])
    nets, table = {}, {}
    for name, cfg in CONFIGS.items():
        dates, r, stats = portfolio(data, rf, cfg)
        _, r2, _ = portfolio(data, rf, cfg, cost_mult=2.0)
        nets[name] = r
        table[name] = {**sa.performance(r, rf_arr), "cost_2x": sa.performance(r2, rf_arr), "by_symbol": stats}
    ex = nets[PRIMARY] - rf_arr
    stats, gates, crises = sa.gate_stats(nets, table, rf_arr, days, PRIMARY, prior)
    v = sa.verdict(gates)
    if record:
        for name in CONFIGS:
            experiments.log(f"basis_carry:{name}", 1, [],
                            f"{v} excess_sharpe={table[name]['excess_sharpe']} primary={name == PRIMARY}")
    res = {"generated_at": datetime.now().isoformat(timespec="seconds"), "scope": "research/paper only; no orders",
           "verdict": v, "primary": PRIMARY, "period": [days[0], days[-1]], "days": len(days), "configs": table,
           "statistics": stats, "gates": gates, "crisis": crises,
           "excess_sum_by_year": {y: round(float(ex[[d[:4] == y for d in days]].sum()), 5)
                                  for y in sorted({d[:4] for d in days})},
           "tail_scenarios": sa.tail_scenarios(table[PRIMARY]["ann_excess_mean"]),
           "limits": ["일봉 고가(최종가)로 청산 판정: 마크가격·장중 순서 미반영", "현물·선물 종가를 동시에 체결한다고 가정",
                      "거래소 부도·ADL·스테이블코인 디페그·출금 정지 미모형(tail_scenarios 는 가정)",
                      "USDT 표시: 원화 환전·세금 미반영", "집행 불가 장소(토스)"]}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1, allow_nan=False, default=float), encoding="utf-8")
    return res


def register() -> None:
    import alpha_factory as af
    af.register_presets({"basis_carry": {
        "statement": "Binance BTC·ETH 분기선물 베이시스 캐리(h5_m14, 2배)는 ^IRX 초과 순수익 관문을 모두 통과한다",
        "name": "분기선물 베이시스 캐리", "mechanism": "만기 선물 레버리지 롱 수요가 현물 보유자에게 프리미엄을 낸다",
        "spec": {"configs": CONFIGS, "primary": PRIMARY}}}, "scripts/basis_carry_lab.py", "human:basis_carry_lab")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=("register", "download", "run"))
    ap.add_argument("--no-record", action="store_true")
    a = ap.parse_args()
    if a.step == "run":
        res = run(record=not a.no_record)
        print(json.dumps({k: res[k] for k in ("verdict", "period", "gates", "excess_sum_by_year")}, ensure_ascii=False))
        print(json.dumps(res["statistics"], default=float))
        for n, c in res["configs"].items():
            print(n, c["excess_sharpe"], c["cost_2x"]["excess_sharpe"], c["cagr"], c["max_drawdown"], c["by_symbol"])
    else:
        {"register": register, "download": download}[a.step]()
