#!/usr/bin/env python3
"""통합 시그널 결합·사전 네팅 엔진 (연구 전용, 주문 연결 없음).

    python scripts/alpha_combiner.py            # 실데이터 1회 평가 -> data/research/alpha_combiner_result.json

신호를 각자 매매하지 않고 신호 벡터 단계에서 직교화(orthogonalization)한 뒤 합쳐, 반대 방향 주문은
체결 전에 내부 상계(netting)한다. 목표 비중은 롱 전용(종목 20% 이하), GP 부분조정 + 무거래 구간,
낙폭 쿠션(줄이기만)을 거친다. 아래 규칙과 상수는 결과를 보기 전에 고정했고 적합(fit)하는 값이 없다.

한계: ETF 일봉이 10년뿐이라 1963~2010 발견 구간이 없다. 2020~2026 은 앞선 연구에서 이미 본 구간이라
봉인 상태가 아니다. 결과가 좋게 나와도 채택 근거가 아니며 전진검증이 필요하다.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import cross_asset_data  # noqa: E402
import data_lake  # noqa: E402
import experiments  # noqa: E402
import structural_arb_lab  # noqa: E402
import tax_fx_engine  # noqa: E402
from quant_core import anytime_valid, portfolio_opt, validation_lab  # noqa: E402
from quant_core.cost_models import HARSH_ONE_WAY_BPS  # noqa: E402

# 현금성 ETF(BIL, SGOV, SHY)는 위험 신호의 대상이 아니다
UNIVERSE = ("SPY", "QQQ", "IWM", "DIA", "TLT", "IEF", "LQD", "HYG", "GLD", "SLV", "DBC", "USO", "UUP", "EFA",
            "EEM", "SMH", "XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY")
COT_PROXY = {"ES": "SPY", "NQ": "QQQ", "GC": "GLD", "ZN": "IEF", "CL": "USO"}
# 직교화 순서(앞 신호가 우선). 값: 이 신호의 반대편에서 누가 왜 잃는가
MECHANISMS = {
    "trend": "자산배분의 느린 재조정·손실회피 매도자가 추세 초입에 반대편에 선다",
    "reversion": "급한 유동성 수요자(강제 청산·환매)가 즉시성의 대가를 낸다",
    "flow": "장중 추격 매매자가 야간 정보 반영분의 반대편에서 손실을 본다",
    "anchoring": "52주 고가에 기준을 둔 투자자가 호재를 덜 반영하고 일찍 판다",
    "lowmax": "복권형 급등 자산에 웃돈을 내는 개인이 잃는다",
    "cot": "한쪽으로 쏠린 비상업 투기자가 쏠림이 풀릴 때 잃는다",
}
MAX_WEIGHT, TRADE_RATE, NO_TRADE_BAND = 0.20, 0.20, 0.01
COV_WINDOW, REBALANCE_COV, WARMUP = 252, 21, 273
VAULTS = {"vault2_2018_2019": ("2018-01-01", "2019-12-31"), "vault3_2020_on": ("2020-01-01", "2100-01-01")}
CRISES = {"2018Q4": ("2018-10-01", "2018-12-31"), "2020코로나": ("2020-02-19", "2020-04-30"),
          "2022긴축": ("2022-01-03", "2022-10-14")}
CAPITAL_KRW, DSR_MIN = 100_000_000, 0.95
OUT = "alpha_combiner_result.json"


def load_panel(symbols=UNIVERSE, loader=cross_asset_data.load) -> dict[str, pd.DataFrame]:
    bars = {s: loader(s) for s in symbols}
    return {f: pd.DataFrame({s: b[f] for s, b in bars.items()}).sort_index() for f in ("open", "close")}


def cot_signal(index: pd.DatetimeIndex, columns, series=data_lake.load_series) -> pd.DataFrame:
    """비상업 순포지션/미결제약정의 156주 z 를 뒤집은 값. 공개일(available_at) 다음 날부터 쓴다."""
    out = pd.DataFrame(np.nan, index=index, columns=columns)
    for market, symbol in COT_PROXY.items():
        if symbol not in out:
            continue
        cols = {k: series(f"cot.{market}.{k}").set_index("date")
                for k in ("noncomm_long", "noncomm_short", "open_interest")}
        net = (cols["noncomm_long"]["value"] - cols["noncomm_short"]["value"]) / cols["open_interest"]["value"]
        z = -(net - net.rolling(156, min_periods=52).mean()) / net.rolling(156, min_periods=52).std()
        known = pd.DataFrame({"at": pd.to_datetime(cols["open_interest"]["available_at"]), "z": z}).dropna()
        s = known.groupby("at")["z"].last().sort_index()
        pos = s.index.searchsorted(index, side="left") - 1
        out[symbol] = np.where(pos >= 0, s.to_numpy()[np.clip(pos, 0, None)], np.nan)
    return out


def raw_signals(panel: dict[str, pd.DataFrame], cot: pd.DataFrame | None = None) -> dict[str, pd.DataFrame]:
    """날짜 t 의 값은 t 종가까지만 쓴다."""
    o, c = panel["open"], panel["close"]
    r = c.pct_change(fill_method=None)
    vol = r.rolling(63).std()
    overnight, intraday = o / c.shift(1) - 1, c / o - 1
    out = {
        "trend": (c.shift(21) / c.shift(252) - 1) / (vol * np.sqrt(231)),
        "reversion": -r.sub(r.mean(axis=1), axis=0).rolling(5).sum() / (vol * np.sqrt(5)),
        "flow": (overnight - intraday).rolling(21).sum() / (vol * np.sqrt(21)),
        "anchoring": c / c.rolling(252).max(),
        "lowmax": -r.rolling(21).max() / vol,
    }
    if cot is not None:
        out["cot"] = cot.reindex(index=c.index, columns=c.columns)
    return out


def zscore(df: pd.DataFrame) -> pd.DataFrame:
    sd = df.std(axis=1).replace(0.0, np.nan)
    return df.sub(df.mean(axis=1), axis=0).div(sd, axis=0).clip(-3, 3)


def orthogonalize(signals: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """날짜별 순차 Gram-Schmidt: 앞 신호들로 설명되는 부분을 빼고 잔차(residual)만 남긴다. 결측은 0(의견 없음)."""
    names = list(signals)
    stack = np.stack([zscore(signals[n]).fillna(0.0).to_numpy() for n in names])  # (K, T, N)
    out = np.zeros_like(stack)
    for t in range(stack.shape[1]):
        basis: list[np.ndarray] = []
        for k in range(len(names)):
            v = stack[k, t] - stack[k, t].mean()
            for q in basis:
                v = v - (v @ q) * q
            norm = np.linalg.norm(v)
            if norm > 1e-8:
                basis.append(v / norm)
                out[k, t] = v
    ref = signals[names[0]]
    return {n: pd.DataFrame(out[k], index=ref.index, columns=ref.columns) for k, n in enumerate(names)}


def covariances(returns: pd.DataFrame) -> list[tuple[int, np.ndarray, np.ndarray]]:
    """(시작 행, 쓸 수 있는 종목 마스크, 정제 공분산). 시작 행 이전 252일만 쓴다(그 행 포함)."""
    out = []
    for t in range(WARMUP, len(returns), REBALANCE_COV):
        win = returns.iloc[t - COV_WINDOW + 1:t + 1]
        ok = win.notna().all().to_numpy() & (win.std().to_numpy() > 0)
        out.append((t, ok, portfolio_opt.rmt_clean_cov(win.to_numpy()[:, ok])))
    return out


def aim_weights(alpha: pd.DataFrame, covs) -> np.ndarray:
    """롱 전용 목표 비중: clip(Σ^-1 α, 0) 을 합 1 이하, 종목 상한으로 자른다."""
    a = alpha.to_numpy()
    w = np.zeros_like(a)
    for i, (start, ok, cov) in enumerate(covs):
        end = covs[i + 1][0] if i + 1 < len(covs) else len(a)
        inv = np.linalg.pinv(cov)
        raw = np.clip(a[start:end][:, ok] @ inv, 0.0, None)
        total = raw.sum(axis=1, keepdims=True)
        raw = np.divide(raw, total, out=np.zeros_like(raw), where=total > 0)
        block = np.zeros((end - start, a.shape[1]))
        block[:, ok] = np.minimum(raw, MAX_WEIGHT)
        w[start:end] = block
    return w


def simulate(aim: np.ndarray, returns: np.ndarray, bps: float, overlay: bool = True,
             cash: np.ndarray | None = None) -> dict:
    """t 종가에 정한 비중을 t+1 종가에 체결해 t+2 수익부터 받는다. 비용은 편도 bps.

    overlay 는 낙폭 쿠션(직전까지의 자기 곡선만 사용)이며 노출을 줄이기만 한다.
    """
    n, m = aim.shape
    target, held = np.zeros(m), np.zeros(m)
    net, turn, nav = np.zeros(n), np.zeros(n), np.ones(n)
    trades = np.zeros((n, m))
    equity = peak = 1.0
    r = np.nan_to_num(returns)
    cash = np.zeros(n) if cash is None else np.asarray(cash, float)   # 일 현금 수익
    for t in range(1, n):
        gross = held @ r[t]
        total_return = gross + (1.0 - held.sum()) * cash[t]
        drifted = held * (1 + r[t]) / (1 + total_return)
        target = portfolio_opt.garleanu_pedersen_step(target, aim[t - 1], trade_rate=TRADE_RATE,
                                                      no_trade_band=NO_TRADE_BAND, max_weight=MAX_WEIGHT)
        scale = 1.0
        if overlay:
            # 곡선 전체가 아니라 (고점, 현재) 두 점이면 쿠션 값이 같다
            scale = portfolio_opt.grossman_zhou_scale([peak, equity])
        new = target * scale
        traded = np.where(np.abs(new - drifted) > NO_TRADE_BAND, new, drifted)
        traded = np.minimum(traded, np.maximum(new, MAX_WEIGHT))
        total = traded.sum()
        if total > 1.0:  # 레버리지 금지
            traded = traded / total
        trades[t] = traded - drifted
        nav[t] = equity * (1 + total_return)  # 체결 시점 자산(당일 비용 차감 전)
        turn[t] = np.abs(trades[t]).sum()
        net[t] = total_return - turn[t] * bps / 1e4
        held = traded
        equity *= 1 + net[t]
        peak = max(peak, equity)
    return {"net": net, "turnover": turn, "trades": trades, "nav": nav}


def netting_report(orth: dict[str, pd.DataFrame], covs, returns: np.ndarray, cash: np.ndarray | None = None) -> dict:
    """신호별 슬리브(처음 자본 1/K)의 실제 체결량 합과, 같은 주문을 내부 상계한 뒤의 체결량.

    목표 차분이 아니라 부분조정·무거래 구간을 거친 체결량으로 잰다. 슬리브 자본은 각자의 순수익으로 표류하며(중간 재배분 없음), t 의 비중은 t 까지의 수익만 쓴다.
    cost_saving 은 신호별 슬리브를 따로 굴릴 때 대비 값이며, 합친 신호 한 포트폴리오(evaluate)의 실제 절감액이 아니다.
    근사: 슬리브 자본은 상계 전 비용으로 계산하고(절감분 미반영), 결측 수익은 simulate 처럼 0 으로 본다.
    """
    k = len(orth)
    sims = [simulate(aim_weights(df, covs), returns, HARSH_ONE_WAY_BPS, cash=cash) for df in orth.values()]
    book = sum(s["nav"] for s in sims)
    trades = [(s["trades"] * (s["nav"] / book)[:, None])[WARMUP + 2:] for s in sims]
    siloed = float(sum(np.abs(t).sum() for t in trades))
    netted = float(np.abs(sum(trades)).sum())
    years = (len(returns) - WARMUP - 2) / 252
    return {"siloed_turnover_per_year": siloed / years, "netted_turnover_per_year": netted / years,
            "turnover_saving": 1 - netted / siloed if siloed else 0.0,
            "cost_saving_bps_per_year": (siloed - netted) * HARSH_ONE_WAY_BPS / years}


def perf(r: pd.Series) -> dict:
    eq = (1 + r).cumprod()
    return {"days": len(r), "cagr": float(eq.iloc[-1] ** (252 / len(r)) - 1), "sharpe": validation_lab.sharpe(r.to_numpy()) * np.sqrt(252),
            "mdd": float((eq / np.maximum(eq.cummax(), 1.0) - 1).min()), "total_return": float(eq.iloc[-1] - 1)}


def after_tax_cagr(r: pd.Series) -> float:
    """연 단위 전량 실현을 가정한 보수적 세후 추정(원화 환율·배당세 미반영, 손실 이월 없음)."""
    value = float(CAPITAL_KRW)
    for _, year in r.groupby(r.index.year):
        gain = value * float((1 + year).prod() - 1)
        value += gain - float(tax_fx_engine.capital_gains_tax(gain))
    return (value / CAPITAL_KRW) ** (252 / len(r)) - 1


def evaluate(panel: dict[str, pd.DataFrame], cot: pd.DataFrame | None, n_trials: int | None = None,
             cash: np.ndarray | None = None) -> dict:
    rets = panel["close"].pct_change(fill_method=None)
    # 손익은 빠진 종가를 직전 값으로 이어 붙여 재개일에 전체 변동을 반영한다(공분산은 원래 결측 유지)
    r = panel["close"].ffill().pct_change(fill_method=None).to_numpy()
    orth = orthogonalize(raw_signals(panel, cot))
    combined = sum(orth.values())
    covs = covariances(rets)
    aim = aim_weights(combined, covs)
    bench_aim = aim_weights(pd.DataFrame(1.0, index=rets.index, columns=rets.columns), covs)  # 신호 없음(최소분산형)
    idx = rets.index[WARMUP + 2:]

    def run(a, mult):
        return pd.Series(simulate(a, r, HARSH_ONE_WAY_BPS * mult, cash=cash)["net"][WARMUP + 2:], index=idx)

    strat, strat2x, bench = run(aim, 1), run(aim, 2), run(bench_aim, 1)
    excess = strat - bench
    info = validation_lab.sharpe(excess.to_numpy()) * np.sqrt(252)
    dsr = validation_lab.deflated_sharpe(excess.to_numpy(), n_trials=n_trials)
    e = anytime_valid.e_process(excess.to_numpy())
    gates = {"dsr": bool(dsr > DSR_MIN), "cost_2x_excess_positive": bool((strat2x - bench).mean() > 0),
             "e_value": bool(anytime_valid.rejects(excess.to_numpy())),
             "both_vaults_excess_positive": all(excess[a:b].mean() > 0 for a, b in VAULTS.values())}
    split = {name: {"strategy": perf(strat[a:b]), "benchmark": perf(bench[a:b]),
                    "excess_sharpe": validation_lab.sharpe(excess[a:b].to_numpy()) * np.sqrt(252)}
             for name, (a, b) in {**VAULTS, **CRISES}.items() if len(strat[a:b]) > 20}
    return {
        "data": {"from": str(idx[0].date()), "to": str(idx[-1].date()), "symbols": len(rets.columns)},
        "flags": ["EXPLORATORY", "VAULT3_ALREADY_SEEN", "NO_1963_2010_DISCOVERY"] + (["CASH_EARNS_ZERO"] if cash is None else []),
        "mechanisms": {k: MECHANISMS[k] for k in orth},
        # net_sharpe 는 시장 노출 몫을 뺀 초과수익의 값이다(베타를 알파로 세지 않는다)
        "net_sharpe": float(info), "total_sharpe_with_beta": perf(strat)["sharpe"],
        "strategy": perf(strat), "benchmark": perf(bench), "strategy_2x_cost": perf(strat2x),
        "after_tax_cagr": after_tax_cagr(strat), "after_tax_cagr_benchmark": after_tax_cagr(bench),
        "dsr_excess": float(dsr), "e_value_max": float(e.max()), "gates": gates,
        "verdict": "PASS" if all(gates.values()) else "REJECTED", "periods": split,
        "netting": netting_report(orth, covs, r, cash),
    }


def main(argv=None) -> int:
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    panel = load_panel()
    cot = cot_signal(panel["close"].index, panel["close"].columns)
    experiments.log("alpha_combiner_v1", 1, [])
    irx_dates, irx = structural_arb_lab.load_close("IRX")
    days = [str(d.date()) for d in panel["close"].index]
    cash = structural_arb_lab.rf_daily(days, irx_dates, irx) * structural_arb_lab.ANN / 252
    res = evaluate(panel, cot, cash=cash, n_trials=max(int(experiments.summary().get("tried", 1)), 1))
    common.save_json(common.DATA / "research" / OUT, res)
    print(json.dumps({k: res[k] for k in ("verdict", "gates", "net_sharpe", "total_sharpe_with_beta", "netting")},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
