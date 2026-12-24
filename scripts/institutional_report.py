"""기관 보고서(일일 보고·주간 메모·월간 서한): 숫자·표는 전부 결정론(numpy), 기본 문장은 템플릿. 네트워크 호출 없음.
--narrative 일 때만 llm_router 'report_ko' 논평을 받고, 수치 가드(verify_narrative_numbers)를 통과해야 반영한다(아니면 템플릿 폴백).

  python scripts/institutional_report.py daily|weekly|monthly [--date YYYY-MM-DD] [--mode paper|live] [--narrative] [--no-send]

시장·텔레메트리 입력이 없으면 '자료 없음', 운용 이력(순자산 2일·체결)이 아직 없어 쌓이지 않은 운용 기록은 '미집계(운영 전)', SPY 기록이 아직 없으면 '미집계(SPY 기록 전)',
보유·체결이 없으면 '보유 없음'·'체결 없음', 표본이 모자라면 '산출불가' 로 적는다. 지어내지 않는다.
"""
from __future__ import annotations

import argparse
import html as _html
import json
import logging
import math
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import modes  # noqa: E402
import telemetry as telemetry_mod  # noqa: E402
import xlsx_writer  # noqa: E402
from client_comms import BRAND, render_period_telegram  # noqa: E402

log = logging.getLogger("institutional_report")

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
MIN_DAYS = 60
LOSS_BUDGET = 0.028
NA_MISSING = "자료 없음"            # 있어야 할 입력이 없다
NA_PREOP = "미집계(운영 전)"        # 운용 이력이 없어 아직 쌓이지 않은 기록(시장 자료에는 쓰지 않는다)
NA = NA_MISSING
NA_UNSET = "미설정"                  # 설정·산출 경로가 아직 없는 값
NA_SPY = "미집계(SPY 기록 전)"
NO_HOLD = "보유 없음"
NO_FILL = "체결 없음"
CME_CLASSES = (("equity_index", "주가지수"), ("metals", "금속"), ("energy", "에너지"), ("rates", "금리"))
NC = "산출불가"
UNATTR = "미귀속"
SECTIONS = ["운용 총평", "성과·벤치마크", "성과 귀속", "리스크·꼬리", "국면·물리·통계",
            "AI 인지 텔레메트리", "포지션·매매 매트릭스", "거버넌스·한계", "TCA·포드귀속", "포워드·프론티어리스크"]
SHEETS = ["표지", "총평", "성과", "귀속", "리스크", "국면", "AI텔레메트리", "포지션", "거버넌스", "TCA·포드귀속", "포워드·프론티어리스크"]
REGIME_CAP = {"BULL": 80, "OVERHEATED": 50, "SIDEWAYS": 60, "BEAR_CRASH": 20}


# ---------------------------------------------------------------- 수치 도구
def _f(x):
    """유한한 실수만 통과, 나머지는 None."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _vix_parts(v):
    """VIX 가 float 이든 {close, avg20, percentile_1y} dict 든 (종가, 20일평균, 1년백분위) 로 푼다. 없으면 None."""
    if isinstance(v, dict):
        c = _f(v.get("close", v.get("value", v.get("vix"))))
        return c, _f(v.get("avg20")), _f(v.get("percentile_1y"))
    if isinstance(v, str):    # "20.38 (+1.2%)" 처럼 설명이 붙은 문자열은 앞의 숫자만
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(?:\(.*\))?\s*", v)
        v = m.group(1) if m else None
    return _f(v), None, None


def _vix_text(v) -> str:
    c, a, p = _vix_parts(v)
    if c is None:
        return NA
    t = num(c)
    ex = []
    if a is not None:
        ex.append(f"20일 평균 {num(a)}")
    if p is not None:
        ex.append(f"1년 백분위 {num(p * 100 if 0 <= p <= 1 else p, 0)}%")
    return t + (f" ({', '.join(ex)})" if ex else "")


def _known_posterior(rp) -> dict:
    """균등 확률은 텔레메트리의 '모름' 표시이므로 빈 dict 로 돌린다."""
    if not isinstance(rp, dict) or not rp:
        return {}
    vals = [_f(v) for v in rp.values()]
    if len(vals) > 1 and all(v is not None and abs(v - 1 / len(vals)) < 1e-9 for v in vals):
        return {}
    return rp


def _empty(d) -> str:
    """운용 기록 항목이 비었을 때의 표시: 운용 전이면 미집계, 운용 중이면 자료 없음."""
    return NA_PREOP if d["perf"].get("n_days", 0) < 1 and not d["trades"].get("n_trades") else NA_MISSING


def _bench_empty(d, name) -> str:
    """벤치마크 비교가 비었을 때의 표시. 운용 중인데 SPY 기록만 없으면 따로 적는다."""
    e = _empty(d)
    return NA_SPY if name == "SPY" and e != NA_PREOP else e


def _cme_exposure(state: dict):
    """장부의 CME 선물 자산군별 명목 노출($). 장부가 없거나 계산할 수 없으면 None."""
    if not state:
        return None
    try:
        import futures_book
        return futures_book.exposure_by_class(state.get("futures") or [], state.get("futures_prices") or {})
    except Exception:       # noqa: BLE001
        return None


def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return _f(o)
    if isinstance(o, np.integer):
        return int(o)
    return o


def pct(x, nd=2, sign=True):
    v = _f(x)
    return NC if v is None else f"{v * 100:{'+' if sign else ''}.{nd}f}%"


def num(x, nd=2):
    v = _f(x)
    return NC if v is None else f"{v:,.{nd}f}"


def usd(x):
    v = _f(x)
    return NC if v is None else f"${v:,.2f}"


def _nav_pairs(nav) -> list[tuple[str, float]]:
    out = []
    for i, r in enumerate(nav or []):
        if isinstance(r, dict):
            e, d = _f(r.get("equity", r.get("nav"))), str(r.get("date", i))
        else:
            e, d = _f(r), str(i)
        if e is not None and e > 0:
            out.append((d, e))
    return out


def _bench_ret(b, n):
    """벤치마크 일수익률 리스트를 마지막 n 개로 정렬. 길이가 모자라면 None."""
    if b is None:
        return None
    a = [_f(x) for x in b]
    if len(a) < n or any(x is None for x in a[-n:]) or n == 0:
        return None
    return np.array(a[-n:], dtype=float)


def _compound(r):
    return float(np.prod(1 + r) - 1) if len(r) else None


def evt_cvar(returns, q=0.99, min_n=100, min_exc=10):
    """GPD(초과분) 기반 VaR/ES. 적합은 quant_core.stat_econometrics.evt_var_es 에 맡긴다. 표본 부족·비정상 적합이면 None(산출불가)."""
    loss = -np.asarray(returns, dtype=float)
    if len(loss) < min_n or not np.all(np.isfinite(loss)):
        return None
    u = float(np.quantile(loss, 0.90))
    n_exc = int(np.sum(loss > u))
    if n_exc < min_exc:
        return None
    try:
        from quant_core import stat_econometrics as se
        m = se.evt_var_es(loss, p=q, q=0.90)
    except Exception:
        return None
    xi, beta = _f(m.get("xi")), _f(m.get("beta"))
    var, es = _f(m.get("var")), _f(m.get("es"))
    if None in (xi, beta, var, es) or xi >= 1 or beta <= 0:
        return None
    return {"var": var, "es": es, "xi": xi, "n_exceed": n_exc}


def beta_fit(r, b, min_n=10):
    if b is None or len(r) < min_n or len(r) != len(b) or float(np.var(b)) < 1e-14:
        return None
    vb = float(np.var(b, ddof=1))
    beta = float(np.cov(r, b, ddof=1)[0, 1] / vb)
    alpha = float(np.mean(r) - beta * np.mean(b))
    resid = r - (alpha + beta * b)
    sst = float(np.sum((r - np.mean(r)) ** 2))
    r2 = 1 - float(np.sum(resid ** 2)) / sst if sst > 0 else None
    return {"beta": beta, "alpha_daily": alpha, "r2": r2}


# ---------------------------------------------------------------- 지표
def perf_metrics(nav, date=None) -> dict:
    pairs = _nav_pairs(nav)
    m = {"n_days": 0}
    if len(pairs) < 2:
        m.update(nav=pairs[-1][1] if pairs else None)
        return m
    dates = [p[0] for p in pairs]
    e = np.array([p[1] for p in pairs])
    r = e[1:] / e[:-1] - 1
    n = len(r)
    ann = (e[-1] / e[0]) ** (252 / n) - 1 if n else None
    sd = float(np.std(r, ddof=1)) if n > 1 else None
    mu = float(np.mean(r))
    dd = float(np.sqrt(np.mean(np.minimum(r, 0) ** 2)))
    peak = np.maximum.accumulate(e)
    draw = e / peak - 1
    mdd = float(draw.min())
    day = date or dates[-1]
    year = str(day)[:4]
    ytd0 = next((i for i, d in enumerate(dates) if d[:4] == year and year.isdigit()), 0)
    if ytd0 > 0:
        ytd0 -= 1  # 연초 직전 종가를 기준으로
    m.update(
        n_days=n, nav=float(e[-1]), nav_prev=float(e[-2]), returns=[float(x) for x in r], dates=dates,
        day=float(r[-1]), week=float(e[-1] / e[max(0, len(e) - 6)] - 1), month=float(e[-1] / e[max(0, len(e) - 22)] - 1),
        ytd=float(e[-1] / e[ytd0] - 1), cum=float(e[-1] / e[0] - 1), ann_return=float(ann) if ann is not None else None,
        vol=sd * math.sqrt(252) if sd is not None else None,
        sharpe=mu / sd * math.sqrt(252) if sd else None,
        sortino=mu / dd * math.sqrt(252) if dd > 0 else None,
        mdd=mdd, dd_now=float(draw[-1]),
        calmar=(ann / abs(mdd)) if (ann is not None and mdd < 0) else None,
        var95=float(-np.quantile(r, 0.05)) if n >= 20 else None,
        var99=float(-np.quantile(r, 0.01)) if n >= 20 else None,
        evt=evt_cvar(r),
        loss_budget_used=max(0.0, -float(r[-1])) / LOSS_BUDGET,
    )
    return _clean(m)


def trade_metrics(trades, nav0=None) -> dict:
    pnl = [_f(t.get("realized_pnl")) for t in trades or [] if t.get("realized_pnl") is not None]
    pnl = [p for p in pnl if p is not None]
    fees = sum(_f(t.get("fee")) or 0.0 for t in trades or [])
    wins, losses = [p for p in pnl if p > 0], [p for p in pnl if p < 0]
    gl = -sum(losses)
    out = {"n_trades": len(trades or []), "n_closed": len(pnl), "fees": fees,
           "win_rate": len(wins) / len(pnl) if pnl else None,
           "profit_factor": sum(wins) / gl if gl > 0 else None,
           "payoff": (np.mean(wins) / -np.mean(losses)) if wins and losses else None,
           "realized": sum(pnl), "fee_drag": fees / nav0 if nav0 else None}
    return _clean(out)


def _pnl_bridge(trades, pos_rows, nav0) -> dict:
    """총/순 수익을 거래원장에서 명시 계산. realized_pnl 은 수수료 차감 후 값이라고 가정하고 총수익 = realized_pnl + 수수료 + 미실현 평가손익."""
    trades = trades or []
    realized = sum(_f(t.get("realized_pnl")) or 0.0 for t in trades)
    fees = sum(_f(t.get("fee")) or 0.0 for t in trades)
    n_fee = sum(1 for t in trades if _f(t.get("fee")) is not None)
    unreal = sum(x["pnl"] for x in pos_rows)
    cover = "no_trades" if not trades else ("full" if n_fee == len(trades) else ("none" if n_fee == 0 else "partial"))
    notes = ["가정: realized_pnl 은 수수료 차감 후 값으로 보고, 총수익 = realized_pnl + 수수료 + 미실현 평가손익, 순수익 = realized_pnl + 미실현 평가손익으로 계산합니다."]
    if cover == "partial":
        notes.append(f"수수료 기록이 부분적입니다(체결 {len(trades)}건 중 {n_fee}건). 기록 없는 건은 0으로 두어 총수익이 과소 추정될 수 있습니다.")
    elif cover == "none":
        notes.append("체결에 수수료 기록이 없어 수수료를 0으로 두었습니다. 총수익과 순수익이 같게 나옵니다.")
    net, gross = realized + unreal, realized + fees + unreal
    return _clean({"realized": realized, "fees": fees, "unrealized": unreal, "gross": gross, "net": net, "fee_coverage": cover,
                   "gross_pct": gross / nav0 if nav0 else None, "net_pct": net / nav0 if nav0 else None, "note": " ".join(notes)})


def build_daily(date, state, nav, trades=None, benchmarks=None, telemetry=None, anip=None, mode="paper",
                integrity=None, regime_vix=None, extras=None) -> dict:
    """nav: [{date,equity}|float] 일별 순자산(수수료 차감 후). benchmarks: {QQQ,SPY,shadow: 일수익률 리스트(nav 수익률과 같은 날짜 정렬)}."""
    state, telemetry, anip, benchmarks = state or {}, telemetry or {}, anip or {}, benchmarks or {}
    p = perf_metrics(nav, date)
    n = p["n_days"]
    r = np.array(p.get("returns") or [], dtype=float)
    nav0 = _nav_pairs(nav)[0][1] if _nav_pairs(nav) else None
    t = trade_metrics(trades, nav0)
    d: dict = {"date": str(date), "mode": mode, "book": "실전" if mode == "live" else "모의", "currency": "USD",
               "perf": {k: v for k, v in p.items() if k not in ("returns", "dates")}, "trades": t, "sample_warning": n < MIN_DAYS}
    # 벤치마크
    bench = {}
    for name in ("QQQ", "SPY", "shadow"):
        b = _bench_ret(benchmarks.get(name), n) if n else None
        c = _compound(b) if b is not None else None
        bench[name] = {"cum": c, "excess": (p["cum"] - c) if (c is not None and "cum" in p) else None}
    d["benchmarks"] = bench
    # 귀속: 시장 베타
    reg = None
    for name in ("QQQ", "SPY"):
        b = _bench_ret(benchmarks.get(name), n) if n else None
        reg = beta_fit(r, b)
        if reg:
            reg["benchmark"] = name
            break
    prices = state.get("last_prices") or {}
    positions = state.get("positions") or {}
    eq = _f(p.get("nav")) or (float(state.get("cash_usd") or 0) + sum(float(v.get("qty", 0)) * float(prices.get(k, v.get("avg_price", 0))) for k, v in positions.items()))
    by_sym, by_fam = {}, {}
    fam_of = {k: v.get("model_family") for k, v in positions.items()}
    for tr in trades or []:
        if tr.get("model_family"):
            fam_of.setdefault(tr.get("ticker"), tr["model_family"])
    for tr in trades or []:
        rp = _f(tr.get("realized_pnl"))
        if rp is not None:
            by_sym[tr.get("ticker", "?")] = by_sym.get(tr.get("ticker", "?"), 0.0) + rp
    pos_rows, rc_raw = [], {}
    for k, v in positions.items():
        qty, avg = float(v.get("qty", 0)), float(v.get("avg_price", 0))
        px = float(prices.get(k, avg))
        by_sym[k] = by_sym.get(k, 0.0) + qty * (px - avg)
        vol = _f(v.get("vol")) or _f((((anip.get("symbols") or {}).get(k)) or {}).get("vol"))
        w = qty * px / eq if eq else 0.0
        rc_raw[k] = w * (vol if vol else 1.0)
        pos_rows.append({"symbol": k, "qty": qty, "weight": w, "entry": avg, "last": px, "stop": _f(v.get("stop_loss")),
                         "target": _f(v.get("target")),
                         "rr": ((_f(v.get("target")) - px) / (px - _f(v.get("stop_loss")))) if (_f(v.get("target")) and _f(v.get("stop_loss")) and px > _f(v.get("stop_loss"))) else None,
                         "pnl": qty * (px - avg), "vol_known": bool(vol),
                         "falsification": _plain(v.get("falsification_trigger") or NA_UNSET), "family": v.get("model_family")})
    tot = sum(rc_raw.values())
    for row in pos_rows:
        row["risk_contrib"] = rc_raw[row["symbol"]] / tot if tot > 0 else None
    for k, v in by_sym.items():
        by_fam[fam_of.get(k) or UNATTR] = by_fam.get(fam_of.get(k) or UNATTR, 0.0) + v
    d["attribution"] = {"market": reg, "by_symbol": by_sym, "by_family": by_fam, "nav0": nav0}
    d["positions"] = pos_rows
    gross = sum(x["weight"] for x in pos_rows)
    d["exposure"] = gross
    d["pnl_bridge"] = _pnl_bridge(trades, pos_rows, nav0)
    pairs = _nav_pairs(nav)
    if pairs:
        ev = np.array([x[1] for x in pairs])
        d["series"] = {"dates": [x[0] for x in pairs], "equity": [float(x) for x in ev], "dd": [float(x) for x in ev / np.maximum.accumulate(ev) - 1]}
    # 스트레스
    beta = reg["beta"] if reg else None
    basis = "회귀 β" if beta is not None else "가정 β=1.0×주식 비중"
    eff = beta if beta is not None else gross
    d["stress"] = {"basis": basis, "rows": [{"shock": s, "pnl_pct": eff * s, "pnl_usd": eff * s * eq} for s in (-0.05, -0.10, -0.20)]}
    # 텔레메트리·국면
    d["telemetry"] = telemetry
    d["anip"] = anip
    d["regime_vix"] = regime_vix if regime_vix is not None else telemetry.get("vix")
    d["integrity"] = integrity
    d["cme_exposure"] = _cme_exposure(state)
    d["state_flags"] = {"emergency_halt": bool(state.get("emergency_halt")), "cash": _f(state.get("cash_usd"))}
    x = extras or {}
    d["by_pod"] = telemetry_mod.attribution("pod", trades, positions, prices)
    d["by_model_family"] = telemetry_mod.attribution("model_family", trades, positions, prices)
    d["tca_summary"] = telemetry_mod.tca_summary(x.get("tca_rows"))
    d["microstructure_summary"] = x.get("microstructure_summary") or telemetry.get("microstructure_summary") or {}
    d["alpha_dsl_stats"] = x.get("alpha_dsl_stats") or telemetry.get("alpha_dsl_stats") or {}
    d["watchdog_alerts"] = x.get("watchdog_alerts")
    d["pod"] = x.get("pod")
    d["frontier"] = x.get("frontier")
    d["regime_rows"] = _regime_rows(x.get("regime_history"))
    d["summary"] = _summary(d)
    return _clean(d)


# ---------------------------------------------------------------- 포워드·프론티어리스크(로컬 자료 읽기만)
LEDGER_ERROR = "장부 오류"
FORWARD_DAYS = 60


def _dict(x) -> dict:
    return x if isinstance(x, dict) else {}


def _show(v, fmt=num) -> str:
    return NA if _f(v) is None else fmt(_f(v))


def _forward_summary(date, data: Path) -> dict | None:
    """평가일까지의 전진검증 성적. 기록이 없으면 None, 장부가 깨졌으면 error(보고서는 계속 만든다)."""
    try:
        import forward_tracker as ft
    except ImportError as e:
        log.warning("forward_tracker 를 불러오지 못함: %s", e)
        return None
    try:
        rows = ft.verify(data / "research" / "forward_ledger.jsonl")
        rows = [r for r in rows if r["date"] <= str(date)]
        if not rows:
            return None
        sb = ft.scoreboard(rows)
        return {"day": sb["window"], **{k: sb.get(k) for k in ("status", "missed_days", "net", "mdd", "vol", "tbill", "qqq")}}
    except Exception as e:  # noqa: BLE001  장부 손상·형식 오류 모두 '장부 오류'
        log.warning("전진검증 장부 오류: %s", e)
        return {"error": LEDGER_ERROR}


def frontier_inputs(date, data: Path | None = None) -> dict:
    """전진검증 장부·포트폴리오 진단·알파랩 V5 요약. 없는 항목은 None."""
    data = Path(data) if data else DATA
    opt = _dict(_load(data / "portfolio_opt.json"))
    lab = _dict(_load(data / "research" / "alpha_lab_v5_result.json"))
    hyps = []
    for key, h in _dict(lab.get("hypotheses")).items():
        h = _dict(h)
        gate = _dict(h.get("gauntlet"))
        checks = _dict(gate.get("checks"))
        net = _dict(_dict(h.get("primary_stats")).get("net_1x"))
        hyps.append({"label": str(h.get("label") or key), "name": str(h.get("name") or NA), "skipped": bool(h.get("skipped")),
                     "passed": gate.get("passed"), "sharpe": net.get("sharpe"), "mdd": net.get("mdd"),
                     **{k: _dict(checks.get(k)).get("value") for k in ("psr", "dsr", "pbo", "spa")}})
    return {"forward": _forward_summary(date, data),
            "diagnostics": _dict(opt.get("diagnostics")) or None, "diagnostics_ts": opt.get("ts"),
            "lab": {"ts": lab.get("ts"), "holdout_reused": lab.get("holdout_reused"), "rows": hyps} if hyps else None}


def _forward_text(fw) -> str:
    if not fw:
        return NA
    return fw.get("error") or f"Day {fw['day']}/{FORWARD_DAYS} · {fw.get('status') or NA}"


def _frontier_blocks(fr) -> list:
    fr = _dict(fr)
    fw = fr.get("forward")
    rows = [["전진검증", _forward_text(fw)]]
    if fw and not fw.get("error"):
        one = lambda v: pct(v, 1, False)  # noqa: E731
        rows += [["누락 거래일", str(fw.get("missed_days", NA))], ["누적 순수익", _show(fw.get("net"), pct)],
                 ["최대 낙폭", _show(fw.get("mdd"), pct)], ["연율 변동성", _show(fw.get("vol"), one)],
                 ["같은 구간 T-bill", _show(fw.get("tbill"), pct)], ["같은 구간 QQQ", _show(fw.get("qqq"), pct)]]
    blocks = [_tbl(["전진검증(모의)", "값"], rows)]

    diag = _dict(fr.get("diagnostics"))
    if not diag:
        blocks.append(_tbl(["프론티어 리스크", "값"], [["포트폴리오 진단", NA]]))
    else:
        gz = _dict(diag.get("drawdown_cushion"))
        ok = bool(gz.get("available"))       # 입력이 없을 때의 배수 1 은 측정값이 아니다
        blocks.append(_tbl(["프론티어 리스크", "값"], [
            ["진단 생성 시각", str(fr.get("diagnostics_ts") or NA)],
            ["GZ 낙폭 쿠션 배수", _show(gz.get("multiplier"), num) if ok else NA],
            ["GZ 기준 낙폭", _show(gz.get("drawdown"), lambda v: pct(v, 1, False)) if ok else NA]]))
        tail, jump, width = (_dict(diag.get(k)) for k in ("tail_dependence", "jump_ratio", "conformal_width"))

        def lam(sym, name):
            x = _dict(_dict(tail.get(sym)).get(name))
            return NA if _f(x.get("lambda_L")) is None else f"{num(_f(x['lambda_L']))} ({x.get('with') or NA})"

        share = lambda v: pct(v, 1, False)  # noqa: E731
        syms = sorted(set(tail) | set(jump) | set(width))
        blocks.append(_tbl(["종목", "λ_L Student-t(상대)", "λ_L Clayton(상대)", "점프 비율", "conformal 90% 폭"],
                           [[s, lam(s, "student_t"), lam(s, "clayton"), _show(jump.get(s), share), _show(width.get(s), share)]
                            for s in syms] or [[NA, "", "", "", ""]]))

    lab = _dict(fr.get("lab"))
    hyps = lab.get("rows") or []
    if not hyps:
        blocks.append(_tbl(["알파랩 V5", "값"], [["결과", NA]]))
        return blocks
    passed = sum(h.get("passed") is True for h in hyps)
    note = " 홀드아웃 구간은 재사용되어 새 표본 밖 증거가 아닙니다." if lab.get("holdout_reused") else ""
    blocks.append(_para(f"알파랩 V5({str(lab.get('ts') or NA)[:10]}): {len(hyps)}개 가설 중 관문 통과 {passed}개.{note}"))
    stats = [(k, ko) for k, ko in (("sharpe", "순 Sharpe"), ("mdd", "MDD"), ("psr", "PSR"), ("dsr", "DSR"), ("pbo", "PBO"), ("spa", "SPA p"))
             if any(_f(h.get(k)) is not None for h in hyps)]

    def verdict(h):
        if h.get("skipped"):
            return "건너뜀"
        return {True: "통과", False: "기각"}.get(h.get("passed"), NA)

    blocks.append(_tbl(["가설", "이름", "판정"] + [ko for _, ko in stats],
                       [[h["label"], h["name"], verdict(h)] + [_show(h.get(k), pct if k == "mdd" else num) for k, _ in stats] for h in hyps]))
    return blocks


def _regime_rows(history) -> list[list]:
    """[날짜, 최우선 국면, 확률]. 확률이 없거나 균등('모름')인 날은 싣지 않는다."""
    rows = []
    for r in history or []:
        post = _known_posterior(r.get("regime_posterior"))
        if post:
            top = max(post, key=lambda k: _f(post[k]) or 0)
            rows.append([str(r.get("date", "")), top, _f(post[top])])
    return rows


def _summary(d) -> str:
    p = d["perf"]
    n = p.get("n_days", 0)
    if n < 1:
        return "주인님, 순자산 이력이 부족하여 수익률과 위험 지표를 산출하지 못했습니다. 산출되지 않은 값은 추정해 채우지 않았습니다."
    s1 = f"주인님, {d['date']} 평가 결과를 위험부터 보고드립니다."
    s2 = f"현재 낙폭은 {pct(p.get('dd_now'))}, 최대 낙폭은 {pct(p.get('mdd'))}이며 일 손실 예산(-2.8%) 소진율은 {pct(p.get('loss_budget_used'), 1, False)}입니다."
    s3 = f"{d['book']} 장부 순자산은 {usd(p.get('nav'))}, 전일 대비 {pct(p.get('day'))}, 누적 {pct(p.get('cum'))}입니다."
    q = d["benchmarks"]["QQQ"]["excess"]
    s4 = (f"QQQ 대비 초과수익은 {pct(q)}입니다." if q is not None else "벤치마크 자료가 없어 초과수익은 산출하지 못했습니다.")
    s5 = (f"거래일 {n}일로 표본이 {MIN_DAYS}일에 못 미쳐 통계 지표는 참고용이며, 위험 확대의 근거로 쓰지 않겠습니다."
          if d["sample_warning"] else "위험 한도 안에서 계획대로 운용하겠습니다.")
    return " ".join([s1, s2, s3, s4, s5])


# ---------------------------------------------------------------- 사람이 읽는 표기(원시 JSON 금지)
FAMILY_KO = {"claude": "Claude", "gemini": "Gemini", "antigravity": "Antigravity", "codex": "Codex"}
USAGE_KEYS = (("calls", "호출"), ("ok", "성공"), ("fail", "실패"), ("timeouts", "시간초과"))
DSL_STATUS = {"shadow": "그림자", "rejected": "기각", "promoted": "승격", "proposed": "제안"}


def _plain(v) -> str:
    """dict·list 를 중괄호 없는 '키 값 · 키 값' 문장으로 푼다."""
    if isinstance(v, dict):
        return " · ".join(f"{k} {_plain(x)}" for k, x in v.items()) or NA
    if isinstance(v, (list, tuple)):
        return ", ".join(_plain(x) for x in v) or NA
    return NA if v is None else str(v)


def _te_text(te) -> str:
    """TE 연결을 큰 값부터 'A → B (0.073)' 로 적는다. 읽을 수 없으면 자료 없음."""
    links = te.get("links") if isinstance(te, dict) else None
    good = [(str(x["src"]), str(x["dst"]), _f(x.get("te"))) for x in links or []
            if isinstance(x, dict) and x.get("src") and x.get("dst") and _f(x.get("te")) is not None]
    return ", ".join(f"{a} → {b} ({v:.3f})" for a, b, v in sorted(good, key=lambda x: -x[2])) or NA


def _usage_text(usage) -> str:
    """모델 가족별 '가족: 호출 n · 성공 n · 실패 n · 시간초과 n'."""
    lines = [f"{FAMILY_KO.get(k, k)}: " + " · ".join(f"{ko} {v.get(key, NA)}" for key, ko in USAGE_KEYS)
             for k, v in sorted(usage.items()) if isinstance(v, dict)] if isinstance(usage, dict) else []
    return " / ".join(lines) or NA


def _dsl_blocks(dsl, empty) -> list:
    """알파 DSL 요약 한 줄과 상위 수식 표(그림자·인과 통과·최신 순, 최대 10개)."""
    items = [x for x in dsl.get("items") or [] if isinstance(x, dict)]
    if dsl.get("total") is None and not items:
        return [_tbl(["알파 DSL 항목", "값"], [[empty, ""]])]
    head = f"전체 {dsl.get('total', len(items))}건 · 그림자 {dsl.get('shadow', NA)}건 · 기각 {dsl.get('failed', NA)}건"
    blocks = [_tbl(["알파 DSL 항목", "값"], [["요약", head]])]
    if items:
        top = sorted(items, key=lambda x: str(x.get("ts") or ""), reverse=True)
        top.sort(key=lambda x: (x.get("status") != "shadow", not x.get("causal_ok")))
        blocks.append(_tbl(["ID", "상태", "인과검증", "수식"],
                           [[str(x.get("id") or NA), DSL_STATUS.get(x.get("status"), str(x.get("status") or NA)),
                             "통과" if x.get("causal_ok") else "미통과", str(x.get("formula") or NA)] for x in top[:10]]))
    return blocks


# ---------------------------------------------------------------- 구조(공용)
def _tbl(head, rows):
    return {"t": "table", "head": head, "rows": rows}


def _para(s):
    return {"t": "p", "s": s}


def _sections(d) -> list[tuple[str, list]]:
    p, t, tel, an = d["perf"], d["trades"], d.get("telemetry") or {}, d.get("anip") or {}
    b = d["benchmarks"]
    pb = d.get("pnl_bridge") or {}
    empty = _empty(d)
    ex = lambda k: pct(b[k]["excess"]) if b[k]["excess"] is not None else _bench_empty(d, k)  # noqa: E731
    bc = lambda k: pct(b[k]["cum"]) if b[k]["cum"] is not None else _bench_empty(d, k)  # noqa: E731
    out = []
    out.append((SECTIONS[0], [_para(d["summary"])] + _narrative_blocks(d)))
    out.append((SECTIONS[1], [_tbl(["지표", "값"], [
        ["일", pct(p.get("day"))], ["주", pct(p.get("week"))], ["월", pct(p.get("month"))], ["YTD", pct(p.get("ytd"))], ["누적", pct(p.get("cum"))],
        ["연율 변동성", pct(p.get("vol"), 2, False)], ["Sharpe", num(p.get("sharpe"))], ["Sortino", num(p.get("sortino"))], ["Calmar", num(p.get("calmar"))],
        ["순자산 누적(NAV 기준)", pct(p.get("cum"))],
        ["총수익(원장·수수료 전)", pct(pb.get("gross_pct"))], ["순수익(원장·수수료 후)", pct(pb.get("net_pct"))],
        ["실현손익 / 미실현 / 수수료", f"{usd(pb.get('realized'))} / {usd(pb.get('unrealized'))} / {usd(pb.get('fees'))}"],
        ["QQQ 누적(벤치마크)", bc("QQQ")], ["SPY 누적(벤치마크)", bc("SPY")],
        ["QQQ 대비 초과수익", ex("QQQ")],["SPY 대비 초과수익", ex("SPY")], ["규칙만 대비 초과수익", ex("shadow")]])]))
    at = d["attribution"]
    no_rows = NO_HOLD if t.get("n_trades") else NO_FILL
    mk = at.get("market")
    blocks = [_para(pb["note"])] if pb.get("note") else []
    blocks.append(_para(f"시장 베타 회귀({mk['benchmark']}): β {num(mk['beta'])}, 일 알파 {pct(mk['alpha_daily'], 3)}, R² {num(mk['r2'])}" if mk else "시장 베타 회귀: 표본(10일 미만) 또는 벤치마크 부족으로 산출불가"))
    blocks.append(_tbl(["종목", "기여 손익(USD)"], [[k, usd(v)] for k, v in sorted(at["by_symbol"].items())] or [[no_rows, ""]]))
    blocks.append(_tbl(["모델 가족", "기여 손익(USD)"], [[k, usd(v)] for k, v in sorted(at["by_family"].items())] or [[no_rows, ""]]))
    out.append((SECTIONS[2], blocks))
    evt = p.get("evt")
    out.append((SECTIONS[3], [_tbl(["지표", "값"], [
        ["현재 낙폭", pct(p.get("dd_now"))], ["최대 낙폭(MDD)", pct(p.get("mdd"))],
        ["95% VaR(역사적)", pct(p.get("var95"), 2, False)], ["99% VaR(역사적)", pct(p.get("var99"), 2, False)],
        ["99% VaR(EVT)", pct(evt["var"], 2, False) if evt else NC], ["99% CVaR(EVT)", pct(evt["es"], 2, False) if evt else NC],
        ["손실 예산(-2.8%) 소진율", pct(p.get("loss_budget_used"), 1, False)],
        ["승률", pct(t.get("win_rate"), 1, False) if t.get("win_rate") is not None else NC],
        ["Profit Factor", num(t.get("profit_factor"))], ["Payoff", num(t.get("payoff"))], ["주식 비중", pct(d.get("exposure"), 1, False)]]),
        _tbl(["시장 충격", f"추정 손익({d['stress']['basis']})", "USD"],
             [[pct(r["shock"], 0), pct(r["pnl_pct"]), usd(r["pnl_usd"])] for r in d["stress"]["rows"]])]))
    rp = _known_posterior(tel.get("regime_posterior"))
    rmt = tel.get("rmt") or {}
    reg_rows = [["HMM 국면 확률", ", ".join(f"{k} {pct(v, 1, False)}" for k, v in sorted(rp.items(), key=lambda kv: -(_f(kv[1]) or 0))) if rp else NA],
                ["VIX", _vix_text(d.get("regime_vix"))],
                ["흡수비(absorption ratio)", num(rmt.get("absorption_ratio"), 3) if _f(rmt.get("absorption_ratio")) is not None else NA],
                ["유효 순위(effective rank)", num(rmt.get("effective_rank")) if _f(rmt.get("effective_rank")) is not None else NA],
                ["순열 엔트로피", num(tel.get("permutation_entropy"), 3) if _f(tel.get("permutation_entropy")) is not None else NA],
                ["Transfer Entropy 주도 흐름", _te_text(tel.get("transfer_entropy"))],
                ["기간구조(단기/3개월 변동성)", num(tel.get("vix_term_ratio"), 3) if _f(tel.get("vix_term_ratio")) is not None else NA],
                ["변화점 확률(BOCPD)", pct(tel.get("bocpd_change_prob"), 1, False) if _f(tel.get("bocpd_change_prob")) is not None else NA]]
    out.append((SECTIONS[4], [_tbl(["항목", "값"], reg_rows)]))
    hyp = tel.get("hypotheses") or {}
    ms = tel.get("model_scores") or {}
    syms = an.get("symbols") or {}
    reduced = [k for k, v in syms.items() if (_f(v.get("stress_multiplier")) is not None and _f(v["stress_multiplier"]) < 1)]
    refused = [k for k, v in syms.items() if _f(v.get("kelly")) is not None and _f(v["kelly"]) <= 0]
    vetoes = tel.get("vetoes_today") or []
    jbs = tel.get("jsd_by_symbol") or {}
    no_jsd = NA_UNSET if empty == NA_MISSING else empty
    tele = [_tbl(["항목", "값"], [
        ["가설 생성/기각/통과", " / ".join(str(hyp.get(k, NA)) for k in ("generated", "rejected", "passed")) if hyp else empty],
        ["그림자/승격", f"{hyp.get('shadow', NA)} / {hyp.get('promoted', NA)}" if hyp else empty],
        ["레드팀 JSD 평균", num(tel.get("jsd_mean"), 3) if _f(tel.get("jsd_mean")) is not None and tel.get("jsd_by_symbol") != {} else no_jsd],
        ["종목별 레드팀 JSD", ", ".join(f"{k} {num(v, 3)}" for k, v in sorted(jbs.items())) if jbs else no_jsd],
        ["반증으로 축소된 주문(스트레스 승수<1)", ", ".join(reduced) or "없음" if syms else empty],
        ["반증으로 거부된 주문(켈리≤0)", ", ".join(refused) or "없음" if syms else empty],
        ["VETO 내역", "; ".join(_plain(v) for v in vetoes) if vetoes else ("없음" if tel else empty)],
        ["LLM 사용량", _usage_text(tel.get("llm_usage")) if tel.get("llm_usage") else empty]])]
    if ms:
        tele.append(_tbl(["모델 가족", "Brier", "LogLoss", "BSS", "n"],
                         [[k, num(v.get("brier"), 4), num(v.get("logloss"), 4), num(v.get("bss"), 3), str(v.get("n", NA))] for k, v in sorted(ms.items())]))
    else:
        tele.append(_para(f"모델 교정(Brier) {empty}"))
    out.append((SECTIONS[5], tele))
    pr = d["positions"]
    pos_tbl = _tbl(["종목", "비중", "위험기여도", "진입", "현재", "손절", "목표", "손익비", "평가손익", "가설 무효화 조건"],
                   [[x["symbol"], pct(x["weight"], 1, False), pct(x["risk_contrib"], 1, False) if x["risk_contrib"] is not None else NC,
                     usd(x["entry"]), usd(x["last"]), usd(x["stop"]) if x["stop"] else NA_UNSET, usd(x["target"]) if x["target"] else NA_UNSET,
                     num(x["rr"]) if x["rr"] is not None else NA, usd(x["pnl"]), x["falsification"]] for x in pr] or [[NO_HOLD] + [""] * 9])
    cme = d.get("cme_exposure")
    blk = [pos_tbl, _tbl(["CME 선물 자산군", "명목 노출(USD)"], [[ko, usd(cme.get(k))] for k, ko in CME_CLASSES] if cme else [[NA, ""]])]
    if pr and not all(x["vol_known"] for x in pr):
        blk.append(_para("일부 종목의 변동성 자료가 없어 위험기여도는 해당 종목을 변동성 1로 두고 비중 기준으로 정규화한 값입니다."))
    out.append((SECTIONS[6], blk))
    gov = []
    if d["sample_warning"]:
        gov.append(_para(f"표본 경고: 거래일 {p.get('n_days', 0)}일로 {MIN_DAYS}일 미만이므로 실력과 운을 구분할 수 없으며 통계 지표의 신뢰도가 낮습니다."))
    ig = d.get("integrity")
    if ig is None:
        gov.append(_para(f"데이터 정합성: {NA}"))
    else:
        probs = ig.get("problems") or []
        gov.append(_para(f"데이터 정합성({ig.get('date', NA)}): " + ("이상 없음" if not probs else "; ".join(_plain(x) for x in probs))))
    gov.append(_para("한계 고지: 본 수치는 모의·추정에 기반하며 생존편향, 체결 슬리피지, 표본 부족의 영향을 받습니다. 수익은 보장되지 않으며 과거 성과는 미래를 약속하지 않습니다."))
    if d["state_flags"]["emergency_halt"]:
        gov.append(_para("비상 정지(emergency_halt)가 활성 상태이며 모든 주문이 거부됩니다."))
    gov += _narrative_fallback_blocks(d)
    out.append((SECTIONS[7], gov))
    out.append((SECTIONS[8], _v5_blocks(d, empty)))
    out.append((SECTIONS[9], _frontier_blocks(d.get("frontier"))))
    return out


def _v5_blocks(d, empty) -> list:
    """TCA·포드귀속(일·주·월 공용). empty: 운용 기록이 아직 없을 때의 표시."""
    def opt(v, fmt=num, none=NC):
        return none if _f(v) is None else fmt(v)

    blocks = []
    for label, key in (("포드", "by_pod"), ("모델 가족", "by_model_family")):
        g = d.get(key) or {}
        rows = [[k, str(v["n_trades"]), str(v["n_closed"]), opt(v["realized_pnl"], usd, "청산 없음"), opt(v["fees"], usd, "기록 없음"),
                 str(v["n_positions"]), opt(v["unrealized_pnl"], usd, NC if v["n_positions"] else NO_HOLD)] for k, v in sorted(g.items())]
        blocks.append(_tbl([label, "체결", "청산", "실현손익", "수수료", "보유 종목", "평가손익"], rows or [[NO_FILL, "", "", "", "", NO_HOLD, ""]]))
    tc = d.get("tca_summary") or {}
    if tc.get("n"):
        a = tc["avg"]
        blocks.append(_tbl(["TCA 항목(단순 평균)", "bps"], [["체결 건수", str(tc["n"])]] + [[ko, opt(a.get(k))] for k, ko in
                      (("delay_bps", "지연"), ("spread_bps", "스프레드"), ("impact_bps", "시장 충격"), ("timing_bps", "타이밍"), ("total_tca_bps", "총비용"))]))
        for label, key in (("포드", "by_pod"), ("모델 가족", "by_model_family")):
            blocks.append(_tbl([f"TCA {label}", "건수", "총비용(bps)"], [[k, str(v["n"]), opt(v["total_tca_bps"])] for k, v in sorted(tc[key].items())]))
    else:
        blocks.append(_tbl(["TCA", "값"], [["체결 비용", NO_FILL]]))
    syms = (d.get("microstructure_summary") or {}).get("symbols") or {}
    blocks.append(_tbl(["미시구조 종목", "스프레드(bps)", "OBI L5", "VPIN", "마이크로프라이스 엣지(bps)", "유동성 절벽", "산출 시각"],
                       [[k, opt(v.get("spread_bps"), none=NA), opt(v.get("obi_l5"), none=NA), opt(v.get("vpin"), none=NA), opt(v.get("microprice_edge_bps"), none=NA),
                         {True: "예", False: "아니오"}.get(v.get("liquidity_cliff"), NA), str(v.get("asof") or NA)] for k, v in sorted(syms.items())]
                       or [[NA] + [""] * 6]))
    blocks += _dsl_blocks(d.get("alpha_dsl_stats") or {}, empty)
    al = d.get("watchdog_alerts")
    none_row = [NA_PREOP if al is None else "경보 없음", "", "", "", ""]
    blocks.append(_tbl(["감시 경보 시각", "종목", "종류", "사유", "조치"],
                       [[_plain(a.get(k) or "") if a.get(k) else "" for k in ("ts", "symbol", "kind", "reason", "action")] for a in (al or [])[-20:]] or [none_row]))
    return blocks


def _cover(d):
    p = d["perf"]
    pod = modes.normalize_pod(d.get("pod"))
    return [["평가일", d["date"]], ["통화", "USD"], ["모드", d["mode"]], ["장부", d["book"]],
            ["운용 pod(생성 시 설정)", modes.PODS[pod]["ko"] if pod else NA],
            ["NAV", usd(p.get("nav"))], ["전일 대비", pct(p.get("day")) if p.get("day") is not None else NA]]


# ---------------------------------------------------------------- 렌더러
def _classification(d) -> str:
    return f"대외비 · 주인님 전용 · {d.get('book') or '모의'} 운용"


def render_markdown(d) -> str:
    def cell(s):
        return str(s).replace("|", "\\|").replace("\n", " ")
    L = [f"# 일일 운용 보고서 {d['date']}", "", f"{BRAND} · {_classification(d)}", ""]
    L += [f"- {k}: {v}" for k, v in _cover(d)] + [""]
    for i, (title, blocks) in enumerate(_sections(d), 1):
        L += [f"## {i}. {title}", ""]
        for b in blocks:
            if b["t"] == "p":
                L += [b["s"], ""]
            else:
                L += ["| " + " | ".join(cell(h) for h in b["head"]) + " |", "|" + "---|" * len(b["head"])]
                L += ["| " + " | ".join(cell(c) for c in r) + " |" for r in b["rows"]] + [""]
    return "\n".join(L)


CSS = (
    ":root{--bg:#0f1419;--fg:#e6e6e6;--mut:#8b98a5;--acc:#8ab4f8;--card:#17202a;--line:#2a3541;--pos:#4cc38a;--neg:#f2706b}"
    "*{box-sizing:border-box}body{background:var(--bg);color:var(--fg);font-family:-apple-system,'Apple SD Gothic Neo','Malgun Gothic','Noto Sans KR',sans-serif;"
    "max-width:980px;margin:0 auto;padding:2.2em 1.2em 3em;line-height:1.65;font-size:15px;font-variant-numeric:tabular-nums}"
    "header.top{border-bottom:2px solid var(--acc);padding-bottom:.6em;margin-bottom:1.2em}"
    "h1{font-size:1.7em;margin:.15em 0;letter-spacing:-.02em;color:#fff}.sub{color:var(--mut);font-size:.9em;margin-top:.2em}"
    ".brand{font-size:.75em;font-weight:700;letter-spacing:.18em;color:var(--acc)}.cls{float:right;font-size:.75em;color:var(--mut);border:1px solid var(--line);padding:1px 8px;border-radius:3px}"
    ".tw{overflow-x:auto;-webkit-overflow-scrolling:touch}.na{color:var(--mut);margin:.4em 0}"
    "h2{font-size:1.2em;color:var(--acc);margin:1.8em 0 .5em;padding-bottom:.25em;border-bottom:1px solid var(--line)}"
    "p{margin:.5em 0;word-break:keep-all;overflow-wrap:anywhere}"
    "table{border-collapse:collapse;width:100%;margin:.7em 0;font-size:.92em}th,td{border:1px solid var(--line);padding:5px 9px;text-align:left;vertical-align:top}"
    "th{background:#1c2733;color:#cfd8e3;font-weight:600}tr:nth-child(even) td{background:#131b24}"
    ".kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:1em 0}"
    ".kpi{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 12px}"
    ".kpi .k{display:block;color:var(--mut);font-size:.78em}.kpi b{font-size:1.35em;font-weight:650}"
    ".kpi.pos b{color:var(--pos)}.kpi.neg b{color:var(--neg)}"
    "figure{margin:.8em 0;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px 10px}"
    "figcaption{color:var(--mut);font-size:.82em;margin-bottom:2px}svg{width:100%;height:auto;display:block}"
    "svg text{fill:#9aa7b4;font-size:10px}svg .ln{stroke:var(--acc);fill:none;stroke-width:1.6}svg .ar{fill:rgba(242,112,107,.25);stroke:var(--neg);stroke-width:1.2}"
    "svg .ax{stroke:#3a4756;stroke-width:1}svg .br{fill:var(--acc)}"
    "footer{margin-top:2.5em;color:var(--mut);font-size:.8em;border-top:1px solid var(--line);padding-top:.7em}"
    "@page{size:A4;margin:14mm}"
    "@media (max-width:640px){.kpis{grid-template-columns:repeat(2,1fr)}body{padding:1.2em .8em;padding-left:max(.8em,env(safe-area-inset-left));"
    "padding-right:max(.8em,env(safe-area-inset-right));font-size:14px}.cls{float:none;display:inline-block;margin-bottom:.4em}table{font-size:.82em}th,td{padding:4px 6px}.kpi b{font-size:1.1em}}"
    "@media print{.tw{overflow:visible}.brand{color:#0b4fbf}.cls{color:#444;border-color:#999}thead,tr:first-child{break-after:avoid}body{background:#fff;color:#111;max-width:none;padding:0;font-size:11pt}h1{color:#000}h2{color:#123;border-color:#999;break-after:avoid;page-break-after:avoid}"
    "h2.pb{break-before:page;page-break-before:always}.sub,footer,figcaption,.kpi .k{color:#444}"
    "table,figure,.kpi,tr{break-inside:avoid;page-break-inside:avoid}th{background:#eee;color:#000}tr:nth-child(even) td{background:#fff}th,td,.kpi,figure{border-color:#999}"
    ".kpi,figure{background:#fff}.kpi.pos b{color:#0a6b3a}.kpi.neg b{color:#a11}svg text{fill:#333}svg .ln{stroke:#0b4fbf}svg .ar{fill:#f3c4c2;stroke:#a11}svg .br{fill:#0b4fbf}}")

_E = _html.escape
_PALETTE = {"BULL": "#4cc38a", "OVERHEATED": "#f0b429", "SIDEWAYS": "#8ab4f8", "BEAR_CRASH": "#f2706b"}


def _c(v) -> str:
    """좌표 문자열. 유한값만 허용한다(그 외는 ValueError)."""
    x = _f(v)
    if x is None:
        raise ValueError("non-finite coordinate")
    return f"{x:.1f}"


def _svg_wrap(w, h, body, label) -> str:
    # 외부 자원 0: xmlns 선언도 넣지 않는다(HTML 인라인 SVG 에는 불필요)
    return f'<svg viewBox="0 0 {_c(w)} {_c(h)}" role="img" aria-label="{_E(label)}">{body}</svg>'


def _svg_line(vals, label, fmt=num, area=False, w=640, h=170) -> str:
    pts = [x for x in (_f(v) for v in vals or []) if x is not None]
    if len(pts) < 2:
        return ""
    lo, hi = (min(pts), 0.0) if area else (min(pts), max(pts))
    span = (hi - lo) or 1.0
    pad, n = 34, len(pts)
    co = [(pad + i * (w - 2 * pad) / (n - 1), h - pad - (v - lo) / span * (h - 2 * pad)) for i, v in enumerate(pts)]
    d = "M" + " L".join(f"{_c(x)},{_c(y)}" for x, y in co)
    base = _c(h - pad - (0.0 - lo) / span * (h - 2 * pad)) if area else _c(h - pad)
    body = f'<line class="ax" x1="{_c(pad)}" y1="{base}" x2="{_c(w - pad)}" y2="{base}"/>'
    if area:
        body += f'<path class="ar" d="{d} L{_c(co[-1][0])},{base} L{_c(co[0][0])},{base} Z"/>'
    else:
        body += f'<path class="ln" d="{d}"/>'
    body += (f'<text x="4" y="{_c(pad)}">{_E(str(fmt(hi)))}</text><text x="4" y="{_c(h - pad)}">{_E(str(fmt(lo)))}</text>'
             f'<text x="{_c(pad)}" y="{_c(h - 8)}">{_E(label)} ({n}점)</text>')
    return _svg_wrap(w, h, body, label)


def _svg_hbars(items, label, w=640) -> str:
    rows = [(str(k), _f(v)) for k, v in items or []]
    rows = [(k, min(max(v, 0.0), 1.0)) for k, v in rows if v is not None]
    if not rows:
        return ""
    row_h, lw = 22, 120
    h = row_h * len(rows) + 8
    body = ""
    for i, (k, v) in enumerate(rows):
        y = 4 + i * row_h
        body += (f'<text x="2" y="{_c(y + 14)}">{_E(k)}</text><rect class="br" x="{_c(lw)}" y="{_c(y + 3)}" width="{_c(v * (w - lw - 60))}" height="14" '
                 f'fill="{_PALETTE.get(k, "#8ab4f8")}" style="fill:{_PALETTE.get(k, "#8ab4f8")}"/><text x="{_c(lw + v * (w - lw - 60) + 6)}" y="{_c(y + 14)}">{_E(pct(v, 1, False))}</text>')
    return _svg_wrap(w, h, body, label)


def _svg_regime_cols(rows, label, w=640, h=150) -> str:
    """rows: [(date, 최우선 국면, 확률)] -> 일별 막대(높이=확률, 색=국면)."""
    pts = [(str(a), str(b), _f(c)) for a, b, c in rows or []]
    pts = [(a, b, min(max(c, 0.0), 1.0)) for a, b, c in pts if c is not None]
    if not pts:
        return ""
    pad, n = 30, len(pts)
    bw = (w - 2 * pad) / n
    body = f'<line class="ax" x1="{_c(pad)}" y1="{_c(h - pad)}" x2="{_c(w - pad)}" y2="{_c(h - pad)}"/>'
    for i, (a, b, c) in enumerate(pts):
        bh = c * (h - 2 * pad)
        col = _PALETTE.get(b, "#8b98a5")
        body += (f'<rect x="{_c(pad + i * bw + bw * 0.1)}" y="{_c(h - pad - bh)}" width="{_c(bw * 0.8)}" height="{_c(bh)}" fill="{col}" style="fill:{col}">'
                 f'<title>{_E(a)} {_E(b)} {_E(pct(c, 1, False))}</title></rect>')
    legend = " ".join(sorted({b for _, b, _ in pts}))
    body += f'<text x="{_c(pad)}" y="{_c(h - 8)}">{_E(label)}: {_E(legend)} ({n}일)</text>'
    return _svg_wrap(w, h, body, label)


def _kpi_html(kpis) -> str:
    cards = []
    for label, value, tone in kpis or []:
        cls = "kpi" + (f" {tone}" if tone in ("pos", "neg") else "")
        cards.append(f'<div class="{cls}"><span class="k">{_E(str(label))}</span><b>{_E(str(value))}</b></div>')
    return f'<div class="kpis">{"".join(cards)}</div>' if cards else ""


def _tone(v):
    x = _f(v)
    return "" if x is None or x == 0 else ("pos" if x > 0 else "neg")


def _html_doc(title, classification, asof, cover, sections, kpis=None, charts=None, footer="") -> str:
    """charts: [(제목, svg, 비었을 때 문구)]."""
    e = _E
    h = [f"<!DOCTYPE html><html lang=\"ko\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1,viewport-fit=cover\">"
         f"<title>{e(title)}</title><style>{CSS}</style></head><body>",
         f"<header class=\"top\"><span class=\"cls\">{e(classification)}</span><div class=\"brand\">{e(BRAND)}</div>"
         f"<h1>{e(title)}</h1><div class=\"sub\">평가일 {e(str(asof))} · USD</div></header>",
         _kpi_html(kpis),
         "<table>" + "".join(f"<tr><th>{e(str(k))}</th><td>{e(str(v))}</td></tr>" for k, v in cover) + "</table>"]
    for cap, svg, none in charts or []:
        h.append(f"<figure><figcaption>{e(str(cap))}</figcaption>{svg or f'<p class=na>{e(none)}</p>'}</figure>")
    for i, (t, blocks) in enumerate(sections, 1):
        cls = ' class="pb"' if i in (3, 5, 7) else ""
        h.append(f"<section><h2{cls}>{i}. {e(t)}</h2>")
        for b in blocks:
            if b["t"] == "p":
                h.append(f"<p>{e(str(b['s']))}</p>")
            else:
                h.append("<div class=\"tw\"><table><tr>" + "".join(f"<th>{e(str(x))}</th>" for x in b["head"]) + "</tr>"
                         + "".join("<tr>" + "".join(f"<td>{e(str(c))}</td>" for c in r) + "</tr>" for r in b["rows"]) + "</table></div>")
        h.append("</section>")
    h.append(f"<footer>{e(footer or '수익은 보장되지 않으며 과거 성과는 미래를 약속하지 않습니다. 본 수치는 모의·추정에 기반합니다.')}</footer></body></html>")
    return "".join(h)


def _or(v, fmt, none=NA):
    return none if _f(v) is None else fmt(v)


def render_html(d) -> str:
    p, b = d["perf"], d["benchmarks"]
    mdd = _f(p.get("mdd"))
    kp = [("순자산 NAV", _or(p.get("nav"), usd), ""), ("1D", _or(p.get("day"), pct), _tone(p.get("day"))),
          ("누적", _or(p.get("cum"), pct), _tone(p.get("cum"))),
          ("QQQ 대비", _or(b["QQQ"]["excess"], pct, _bench_empty(d, "QQQ")), _tone(b["QQQ"]["excess"])),
          ("SPY 대비", _or(b["SPY"]["excess"], pct, _bench_empty(d, "SPY")), _tone(b["SPY"]["excess"])),
          ("Sharpe", num(p.get("sharpe")), ""), ("최대 낙폭", _or(mdd, pct), "neg" if (mdd or 0) < 0 else ""),
          ("손실 예산 사용률", _or(p.get("loss_budget_used"), lambda v: pct(v, 1, False)), "")]
    ser = d.get("series") or {}
    rp = _known_posterior((d.get("telemetry") or {}).get("regime_posterior"))
    empty = _empty(d)
    charts = [("자산곡선(순자산)", _svg_line(ser.get("equity"), "NAV", usd), empty),
              ("낙폭(고점 대비)", _svg_line(ser.get("dd"), "낙폭", pct, area=True), empty),
              ("HMM 국면 확률", _svg_hbars(sorted(rp.items(), key=lambda kv: -(_f(kv[1]) or 0)), "국면 확률"), NA),
              ("일별 국면 타임라인(막대 높이=확률)", _svg_regime_cols(d.get("regime_rows"), "국면"), NA)]
    return _html_doc(f"일일 운용 보고서 {d['date']}", _classification(d), d["date"], _cover(d), _sections(d), kp, charts)


def render_xlsx(d, path) -> Path:
    secs = _sections(d)
    sheets = [{"name": SHEETS[0], "rows": [["항목", "값"]] + [list(r) for r in _cover(d)], "widths": [18, 40]}]
    for name, (title, blocks) in zip(SHEETS[1:], secs):
        rows = [[title, ""]]
        for b in blocks:
            if b["t"] == "p":
                rows.append([b["s"], ""])
            else:
                rows.append(list(b["head"]))
                rows += [list(r) for r in b["rows"]]
        sheets.append({"name": name, "rows": rows, "widths": [34, 28, 18, 14, 14, 14, 14, 12, 14, 40]})
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(xlsx_writer.build(sheets))
    return path


def _frontier_line(fr) -> str:
    """텔레그램용 한 줄."""
    fr = _dict(fr)
    gz = _dict(_dict(fr.get("diagnostics")).get("drawdown_cushion"))
    return f"포워드 {_forward_text(fr.get('forward'))} / GZ 배수 {_show(gz.get('multiplier')) if gz.get('available') else NA}"


def render_telegram(d) -> str:
    """주인님 앞 브리핑(10~14줄)."""
    p, t, b = d["perf"], d["trades"], d["benchmarks"]
    cover = dict(_cover(d))
    tc = d.get("tca_summary") or {}
    avg = (tc.get("avg") or {}).get("total_tca_bps")
    tca = NO_FILL if not tc.get("n") else (NA if avg is None else f"평균 {num(avg, 1)}bps ({tc['n']}건 누적)")
    one = lambda v: pct(v, 1, False)  # noqa: E731
    note = (f"표본 경고: 거래일 {p.get('n_days', 0)}일(<{MIN_DAYS}), 지표는 참고용입니다." if d["sample_warning"]
            else f"거버넌스: 거래일 {p.get('n_days', 0)}일 표본 기준입니다.")
    L = [f"{BRAND} · 일일 보고",
         f"주인님, 평가일 {d['date']} · [{d['book']}] 장부 · pod {cover['운용 pod(생성 시 설정)']} 보고드립니다."]
    if (d.get("state_flags") or {}).get("emergency_halt"):
        L.append("비상 정지 활성: 모든 주문이 거부됩니다.")
    L += [f"NAV {_or(p.get('nav'), usd)} (USD)",
          f"1D {_or(p.get('day'), pct)} / YTD {_or(p.get('ytd'), pct)} / 누적 {_or(p.get('cum'), pct)}",
          f"SPY 대비 {_or(b['SPY']['excess'], pct, _bench_empty(d, 'SPY'))} / QQQ 대비 {_or(b['QQQ']['excess'], pct, _bench_empty(d, 'QQQ'))}",
          f"Sharpe {num(p.get('sharpe'))} / MDD {_or(p.get('mdd'), pct)} / 손실 예산(-2.8%) 사용률 {_or(p.get('loss_budget_used'), one)}",
          f"승률 {_or(t.get('win_rate'), one, NC)} / PF {num(t.get('profit_factor'))}",
          f"보유 {len(d['positions'])}종목 / 주식 비중 {one(d.get('exposure'))}",
          f"TCA {tca}"]
    if d.get("frontier"):
        L[-1] += f" · {_frontier_line(d['frontier'])}"  # 줄 수 제한 때문에 TCA 줄에 붙인다
    L.append(f"{note} 수익은 보장되지 않습니다.")
    return "\n".join(L[:14])


def write_all(d, outdir=None) -> dict:
    out = Path(outdir) if outdir else DATA / "reports"
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{d['date']}_daily"
    md, ht = out / f"{stem}.md", out / f"{stem}.html"
    md.write_text(render_markdown(d), encoding="utf-8")
    ht.write_text(render_html(d), encoding="utf-8")
    xl = render_xlsx(d, out / f"{stem}.xlsx")
    return {"md": md, "html": ht, "xlsx": xl}


# ---------------------------------------------------------------- 주간·월간
def _period(kind, date, nav, regime_history, alpha, calib_history, benchmarks, days, trades=None, extras=None):
    pairs = _nav_pairs(nav)
    seg = pairs[-(days + 1):]
    p = perf_metrics([{"date": a, "equity": b} for a, b in seg], date) if len(seg) >= 2 else {"n_days": 0}
    title = "주간 메모" if kind == "weekly" else "월간 서한"
    sec = []
    if p["n_days"]:
        q = _bench_ret((benchmarks or {}).get("QQQ"), p["n_days"])
        qc = _compound(q) if q is not None else None
        span = "이번 주" if kind == "weekly" else "이번 달"
        sec.append(("기간 성과", [_para(f"주인님, {span} 운용을 위험부터 보고드립니다. 최대 낙폭 {pct(p['mdd'])}, 연율 변동성 {pct(p.get('vol'), 1, False)}이며 기간 수익률은 {pct(p['cum'])}입니다."
                                       + (f" QQQ 대비 초과수익은 {pct(p['cum'] - qc)}입니다." if qc is not None else " 벤치마크 자료가 없습니다."))]))
    else:
        sec.append(("기간 성과", [_para("순자산 이력이 부족하여 성과를 산출하지 못했습니다.")]))
    rh = regime_history or []
    rows, last, trans, chart_rows, dwell = [], None, 0, [], {}
    for r in rh:
        post = _known_posterior(r.get("regime_posterior"))
        if post:
            top = max(post.items(), key=lambda kv: _f(kv[1]) or 0)[0]
            rows.append([str(r.get("date", "")), top, pct(post[top], 1, False)])
            chart_rows.append((str(r.get("date", "")), top, _f(post[top])))
            dwell[top] = dwell.get(top, 0) + 1
            if last is not None and top != last:
                rows[-1].append("전환")
                trans += 1
            last = top
    if rows:
        reg_blocks = [_para(f"관측 {len(rows)}일, 국면 전환 {trans}회입니다."),
                      _tbl(["일자", "최우선 국면", "확률", "비고"], [x + [""] * (4 - len(x)) for x in rows]),
                      _tbl(["국면", "체류일수"], [[k, str(v)] for k, v in sorted(dwell.items(), key=lambda kv: -kv[1])])]
    else:
        reg_blocks = [_para(NA)]
    sec.append(("국면 전환 리뷰", reg_blocks))
    a = alpha or {}
    sec.append(("알파 팩토리 파이프라인", [_tbl(["단계", "건수"], [["제안", str(a.get("generated", NA))], ["통과", str(a.get("passed", NA))], ["폐기", str(a.get("rejected", NA))]])] if a else [_para(NA)]))
    ch = calib_history or []
    if ch:
        fams = sorted({f for c in ch for f in (c.get("model_scores") or {})})
        rws = []
        for f in fams:
            ser = [_f(((c.get("model_scores") or {}).get(f) or {}).get("brier")) for c in ch]
            ser = [x for x in ser if x is not None]
            if ser:
                rws.append([f, num(ser[0], 4), num(ser[-1], 4), num(min(ser), 4), num(max(ser), 4), str(len(ser)),
                            "개선" if ser[-1] < ser[0] else ("악화" if ser[-1] > ser[0] else "동일")])
        sec.append(("모델 교정 추이(Brier)", [_tbl(["모델 가족", "기간 초", "기간 말", "최소", "최대", "관측일수", "추이"], rws)] if rws else [_para(NA)]))
    else:
        sec.append(("모델 교정 추이(Brier)", [_para(NA_PREOP if not p["n_days"] else NA)]))
    cap = REGIME_CAP.get(last) if last else None
    budget = [["일 손실 예산", "-2.8% (고정)"], ["일 전량 정리선", "-2.5% (고정)"],
              ["국면 주식 상한", f"{last} {cap}%" if cap else NA]]
    if p["n_days"] and p.get("dd_now") is not None and p["dd_now"] <= -0.05:
        budget.append(["권고", "현재 낙폭 -5% 이하이므로 신규 비중을 보수적으로 줄이겠습니다."])
    sec.append(("다음 기간 리스크 예산", [_tbl(["항목", "값"], budget)]))
    if p["n_days"] < MIN_DAYS:
        sec.append(("거버넌스·한계", [_para(f"표본 경고: 거래일 {p['n_days']}일(기간 기준)로 통계 지표의 신뢰도가 낮습니다. 수익은 보장되지 않습니다.")]))
    else:
        sec.append(("거버넌스·한계", [_para("수익은 보장되지 않으며 생존편향·추정 한계가 있습니다.")]))
    # 기간 귀속·TCA: 기준일(구간 첫 종가) 다음부터 date 까지. 이력이 없으면 date 까지 전부.
    start = seg[0][0] if len(seg) >= 2 else ""

    def within(rows, key):
        return [r for r in rows or [] if start < str(r.get(key, ""))[:10] <= str(date)]

    x = extras or {}
    tr = within(trades, "date")
    v5 = {"by_pod": telemetry_mod.attribution("pod", tr), "by_model_family": telemetry_mod.attribution("model_family", tr),
          "tca_summary": telemetry_mod.tca_summary(within(x.get("tca_rows"), "ts")),
          "microstructure_summary": x.get("microstructure_summary") or {}, "alpha_dsl_stats": x.get("alpha_dsl_stats") or {},
          "watchdog_alerts": None if x.get("watchdog_alerts") is None else within(x["watchdog_alerts"], "ts")}
    sec.insert(len(sec) - 1, (SECTIONS[8], _v5_blocks(v5, NA_PREOP if not p["n_days"] and not tr else NA)))
    sec.insert(len(sec) - 1, (SECTIONS[9], _frontier_blocks(x.get("frontier"))))
    series = {"dates": [x[0] for x in seg], "equity": [x[1] for x in seg]}
    if seg:
        ev = np.array(series["equity"])
        series["dd"] = [float(x) for x in ev / np.maximum.accumulate(ev) - 1]
    return _clean({"kind": kind, "date": str(date), "title": f"{title} {date}", "metrics": {k: v for k, v in p.items() if k not in ("returns", "dates")},
                   **v5, "frontier": x.get("frontier"), "sections": sec, "series": series, "regime_rows": [list(x) for x in chart_rows], "regime_transitions": trans})


def build_weekly_memo(date, nav, regime_history=None, alpha=None, calib_history=None, benchmarks=None, trades=None, extras=None) -> dict:
    return _period("weekly", date, nav, regime_history, alpha, calib_history, benchmarks, 5, trades, extras)


def build_monthly_letter(date, nav, regime_history=None, alpha=None, calib_history=None, benchmarks=None, trades=None, extras=None) -> dict:
    return _period("monthly", date, nav, regime_history, alpha, calib_history, benchmarks, 21, trades, extras)


def render_period_markdown(m) -> str:
    L = [f"# {m['title']}", ""]
    for i, (t, blocks) in enumerate(m["sections"], 1):
        L += [f"## {i}. {t}", ""]
        for b in blocks:
            if b["t"] == "p":
                L += [b["s"], ""]
            else:
                L += ["| " + " | ".join(map(str, b["head"])) + " |", "|" + "---|" * len(b["head"])] + ["| " + " | ".join(str(c).replace("|", "\\|") for c in r) + " |" for r in b["rows"]] + [""]
    return "\n".join(L)


def render_period_html(m) -> str:
    p = m.get("metrics") or {}
    mdd = _f(p.get("mdd"))
    none = NA if p.get("n_days") else NA_PREOP
    kp = [("기말 NAV", _or(p.get("nav"), usd), ""), ("기간 수익률", _or(p.get("cum"), pct), _tone(p.get("cum"))),
          ("최대 낙폭", _or(mdd, pct), "neg" if (mdd or 0) < 0 else ""), ("현재 낙폭", _or(p.get("dd_now"), pct), ""),
          ("연율 변동성", _or(p.get("vol"), lambda v: pct(v, 1, False)), ""), ("Sharpe", num(p.get("sharpe")), ""),
          ("Sortino", num(p.get("sortino")), ""), ("거래일수", str(p.get("n_days", 0)), "")]
    ser = m.get("series") or {}
    charts = [("자산곡선(순자산)", _svg_line(ser.get("equity"), "NAV", usd), none),
              ("낙폭(고점 대비)", _svg_line(ser.get("dd"), "낙폭", pct, area=True), none),
              ("일별 최우선 국면(막대 높이=확률)", _svg_regime_cols(m.get("regime_rows"), "국면"), NA)]
    kind = "주간 메모" if m.get("kind") == "weekly" else "월간 LP 서한"
    return _html_doc(m["title"], f"대외비 · 주인님 전용 · {kind}", m["date"], [["평가일", m["date"]], ["통화", "USD"]], m["sections"], kp, charts)


# ---------------------------------------------------------------- 서사 계층(LLM 논평 + 결정론 수치 가드)
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_NUM_RE = re.compile(r"(?<![\w.])([-+−]?)(\$?)(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(%?)")
_NARR_LIMITS = {"daily_loss_budget": LOSS_BUDGET, "daily_liquidate": 0.025, "sample_min_days": MIN_DAYS}


def _collect_numbers(o, out: list) -> list:
    if isinstance(o, bool):
        return out
    if isinstance(o, (int, float, np.integer, np.floating)):
        v = _f(o)
        if v is not None:
            out.append(abs(v))
    elif isinstance(o, dict):
        for v in o.values():
            _collect_numbers(v, out)
    elif isinstance(o, (list, tuple)):
        for v in o:
            _collect_numbers(v, out)
    return out


# 구조 숫자 허용 정책(환각 우회 통로 차단):
#  (1) 서수·카운터: 단위 없는 정수 ≤10 이 "차·단계·가지·개·번째·건·회·분기·개월·주" 접미사와 붙은 경우, 또는 정수 ≤400 + "거래일".
#      %·$·소수·bps·Sharpe 등 금융 지표어와 붙은 숫자에는 적용하지 않는다.
#  (2) 정책 상수(2.8 2.5 3 5 60 95 99 1.7)는 바로 앞 문맥에 '한도·상한·기준·임계·예산·정리·신뢰수준·하한·최소·손익비' 가 있고
#      수익률·Sharpe 같은 성과어가 없을 때만 허용. 그 외 "수익률 2.8%" 처럼 metrics 에 없으면 차단.
_COUNTER_RE = re.compile(r"\s?(차|단계|가지|개월|개|번째|건|회|분기|주|거래일)")
_POLICY_CONSTS = (2.8, 2.5, 3.0, 5.0, 60.0, 95.0, 99.0, 1.7)
_LIMIT_CTX = re.compile(r"한도|상한|기준|임계|예산|정리|신뢰수준|신뢰구간|하한|최소|손익비|허용")
_PERF_CTX = re.compile(r"수익|손익|Sharpe|Sortino|Calmar|Brier|JSD|bps|비율|낙폭|MDD|변동성|알파|베타|초과|PnL|pnl|샤프|소르티노|칼마", re.I)


def _structural_ok(text: str, m, whole: str, frac, dollar: str, ispct: str, v: float) -> bool:
    if dollar:
        return False
    after = text[m.end():m.end() + 6]
    before = text[max(0, m.start() - 14):m.start()]
    cm = _COUNTER_RE.match(after)
    if cm and not frac and not ispct and "," not in whole:
        if cm.group(1) == "거래일":
            return v <= 400
        return v <= 10
    if any(abs(v - c) < 1e-9 for c in _POLICY_CONSTS) and _LIMIT_CTX.search(before) and not _PERF_CTX.search(before):
        return True
    return False


def verify_narrative_numbers(text, metrics_json) -> tuple[bool, list[str]]:
    """본문에 인용된 모든 %·$·비율·숫자가 metrics_json 의 값과 (표기 소수 자릿수만큼의 반올림 허용오차 내) 일치해야 한다.

    %: 값(비율)×100 또는 값 자체와 비교. 부호는 무시(하락/손실 표현 차이). ISO 날짜는 제외.
    예외는 위 '구조 숫자 허용 정책'(서수·카운터, 한도 문맥의 정책 상수)뿐. 하나라도 미검증이면 (False, 미검증 토큰들)."""
    allowed = _collect_numbers(metrics_json, [])
    offenders = []
    body = _DATE_RE.sub(lambda mm: " " * len(mm.group(0)), str(text or ""))
    for m in _NUM_RE.finditer(body):
        _, dollar, whole, frac, ispct = m.groups()
        dec = len(frac) - 1 if frac else 0
        v = float(whole.replace(",", "") + (frac or ""))
        tol = 0.5 * 10 ** (-dec) + 1e-9
        ok = any((abs(a * 100.0 - v) <= tol or abs(a - v) <= tol) if ispct else abs(a - v) <= tol for a in allowed)
        if not ok and _structural_ok(body, m, whole, frac, dollar, ispct, v):
            ok = True
        if not ok:
            offenders.append(m.group(0))
    return (not offenders), offenders


def _scalars(d: dict) -> dict:
    return {k: v for k, v in (d or {}).items() if isinstance(v, (int, float)) and not isinstance(v, bool)}


def metrics_for_narrative(obj) -> dict:
    """LLM 에 넘기는 '검증된 지표' JSON. 이 안의 숫자만 본문에 인용할 수 있다."""
    if "sections" in obj:       # 주간·월간
        m = {"kind": obj["kind"], "date": obj["date"], "metrics": _scalars(obj.get("metrics")),
             "regime_transitions": obj.get("regime_transitions"), "regime_days": len(obj.get("regime_rows") or [])}
    else:
        b = obj.get("benchmarks") or {}
        m = {"kind": "daily", "date": obj["date"], "book": obj["book"], "perf": _scalars(obj.get("perf")), "trades": _scalars(obj.get("trades")),
             "benchmark_excess": {k: v.get("excess") for k, v in b.items() if v.get("excess") is not None},
             "pnl_bridge": _scalars(obj.get("pnl_bridge")), "exposure": obj.get("exposure"),
             "stress": [{"shock": r["shock"], "pnl_pct": r["pnl_pct"]} for r in (obj.get("stress") or {}).get("rows", [])],
             "regime_posterior": (obj.get("telemetry") or {}).get("regime_posterior")}
    m["limits"] = dict(_NARR_LIMITS)
    return _clean(m)


def _narrative_prompt(metrics: dict) -> str:
    return ("아래 검증된 지표 JSON 만 근거로 한국어 LP 논평을 4~6문장으로 쓰세요. 계량 헤지펀드 CIO 가 주인님께 올리는 보고체, 절제된 어조, 원인과 결과를 잇는 서술, "
            "리스크를 먼저 다루고 귀속·집행 품질·한계를 숨기지 않습니다. "
            "JSON 에 없는 숫자·종목·사건을 쓰지 말고, 숫자는 JSON 값을 반올림만 해서 인용하며 날짜·순번 숫자는 쓰지 마세요. 수익을 보장하는 표현은 금지입니다. "
            "논평 본문만 출력하세요.\n지표 JSON:\n" + json.dumps(metrics, ensure_ascii=False, sort_keys=True))


def apply_narrative(obj: dict, router=None) -> dict:
    """llm_router 'report_ko' 논평을 받아 수치 가드를 통과하면 붙이고, 아니면 템플릿으로 폴백(사실 기록). router(task, prompt)->{ok,text} 주입 가능."""
    metrics = metrics_for_narrative(obj)
    text, reason = "", ""
    try:
        if router is None:
            import llm_router
            router = llm_router.route
        r = router("report_ko", _narrative_prompt(metrics)) or {}
        if not r.get("ok") or not str(r.get("text") or "").strip():
            reason = "LLM 응답 없음"
        else:
            text = str(r["text"]).strip()
            ok, bad = verify_narrative_numbers(text, metrics)
            if not ok:
                reason = "미검증 수치 " + ", ".join(bad[:5])
                text = ""
    except Exception as e:      # noqa: BLE001  report_ko 사슬 없음·호출 실패도 폴백 사유일 뿐이다
        reason, text = f"호출 예외({type(e).__name__})", ""
    if text:
        res = {"status": "ok", "text": text}
    else:
        res = {"status": "fallback", "reason": reason}
        log.warning("서사 폴백(결정론 템플릿 사용): %s", reason)
    obj["narrative"] = res
    if "sections" in obj:       # 주간·월간은 섹션이 정적이라 직접 붙인다
        if text:
            obj["sections"][0][1].append(_para("LP 논평(AI 서사, 수치 검증 통과): " + text))
        else:
            obj["sections"][-1][1].extend(_narrative_fallback_blocks(obj))
    return obj


def _narrative_blocks(d) -> list:
    n = d.get("narrative") or {}
    return [_para("LP 논평(AI 서사, 수치 검증 통과): " + n["text"])] if n.get("status") == "ok" else []


def _narrative_fallback_blocks(d) -> list:
    n = d.get("narrative") or {}
    return [_para(f"서사 폴백: AI 논평을 쓰지 않고 결정론 템플릿으로 대체했습니다({n.get('reason', '사유 미상')}).")] if n.get("status") == "fallback" else []


# ---------------------------------------------------------------- 입력·CLI·전달
def _load(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def _history(date) -> list[dict]:
    """data/telemetry_history.jsonl(일 1줄)을 날짜순으로. 없으면 []."""
    out = []
    try:
        for ln in (DATA / "telemetry_history.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if isinstance(r, dict) and str(r.get("date", "")) <= str(date):
                out.append(r)
    except OSError:
        pass
    by_day = {}
    for r in out:
        by_day[str(r.get("date", ""))] = r     # 같은 날 중복은 마지막 줄
    return [by_day[k] for k in sorted(by_day)]


def _inputs(date, mode):
    rows = [r for r in (_load(DATA / "scorecard.json", []) or []) if str(r.get("date", "")) <= date]
    nav = [{"date": r["date"], "equity": r["equity"]} for r in rows]

    def rets(key):
        v = [_f(r.get(key)) for r in rows]
        return [v[i] / v[i - 1] - 1 if v[i] and v[i - 1] else None for i in range(1, len(v))]
    bm = {"QQQ": rets("qqq"), "SPY": rets("spy"), "shadow": rets("rules")}   # 구 행에 spy 가 없으면 None → SPY 비교는 '미집계(SPY 기록 전)'
    trades = []
    try:
        for ln in (DATA / "trade_log.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                tr = json.loads(ln)
            except ValueError:
                continue
            book = str(tr.get("book", ""))
            if str(tr.get("date", "")) <= date and ((mode == "live") == book.startswith("실전")) and "재현" not in book:
                trades.append(tr)
    except OSError:
        pass
    return nav, bm, trades


def _trading(day: date) -> bool:
    try:
        from safety import NYSE_HOLIDAYS, NY, market_open_local
        if NY is None or NYSE_HOLIDAYS.get(day.year) is None:
            return day.weekday() < 5
        return market_open_local(datetime(day.year, day.month, day.day, 10, 0, tzinfo=NY))[0]
    except Exception:
        return day.weekday() < 5


def is_week_close(date_str) -> bool:
    """그 주의 마지막 거래일(보통 금요일, 금요일이 휴장이면 그 앞 거래일)인가."""
    d = date.fromisoformat(str(date_str))
    return d.weekday() < 5 and _trading(d) and not any(_trading(d + timedelta(days=k)) for k in range(1, 5 - d.weekday()))


def is_month_close(date_str) -> bool:
    """그 달의 마지막 거래일인가."""
    d = date.fromisoformat(str(date_str))
    if not _trading(d):
        return False
    n = d + timedelta(days=1)
    for _ in range(10):
        if _trading(n):
            return n.month != d.month
        n += timedelta(days=1)
    return False


def _build_daily_report(date, mode, narrative, router, outdir):
    import common
    nav, bm, trades = _inputs(date, mode)
    path = DATA / ("portfolio_state_live.json" if mode == "live" else "portfolio_state.json")
    state = common.load_state(path)
    d = build_daily(date, state, nav, trades, bm, _load(DATA / "telemetry.json", {}), _load(DATA / "anip_bus" / "latest.json", {}), mode, _load(DATA / "integrity.json"),
                    extras={**telemetry_mod.v5_inputs(DATA, date), "pod": modes.get_pod(DATA / "mode.json"), "regime_history": _history(date)[-21:], "frontier": frontier_inputs(date)})
    if narrative:
        apply_narrative(d, router)
    files = write_all(d, outdir)
    return d, [str(v) for v in files.values()]


def _build_period_report(kind, date, mode, narrative, router, outdir):
    nav, bm, trades = _inputs(date, mode)
    days = 5 if kind == "weekly" else 21
    hist = _history(date)
    tel = _load(DATA / "telemetry.json", {}) or {}
    reg = [r for r in hist if r.get("regime_posterior")][-days:]
    cal = [r for r in hist if r.get("model_scores")][-days:]
    if not reg and tel.get("regime_posterior"):
        reg = [dict(tel, date=date)]
    if not cal and tel.get("model_scores"):
        cal = [dict(tel, date=date)]
    alpha = tel.get("hypotheses") or next((r["hypotheses"] for r in reversed(hist) if r.get("hypotheses")), None)
    m = (build_weekly_memo if kind == "weekly" else build_monthly_letter)(date, nav, reg, alpha, cal, bm, trades,
                                                                          {**telemetry_mod.v5_inputs(DATA, date), "frontier": frontier_inputs(date)})
    if narrative:
        apply_narrative(m, router)
    m["book"] = "실전" if mode == "live" else "모의"
    out = Path(outdir) if outdir else DATA / "reports"
    out.mkdir(parents=True, exist_ok=True)
    md, ht = out / f"{date}_{kind}.md", out / f"{date}_{kind}.html"
    md.write_text(render_period_markdown(m), encoding="utf-8")
    ht.write_text(render_period_html(m), encoding="utf-8")
    return m, [str(md), str(ht)]


def _period_brief(m) -> str:
    brief = render_period_telegram(m)
    return f"{brief}\n\n{_frontier_line(m['frontier'])}" if m.get("frontier") else brief


def _send(summary, files, send_fn, doc_fn, tag=""):
    """실패는 예외 대신 로그. 첨부는 .xlsx·.html 만."""
    sent = 0
    try:
        if send_fn is None:
            import send_telegram
            send_fn = send_telegram.send_telegram
        send_fn(summary)
        sent += 1
    except Exception as e:      # noqa: BLE001
        log.warning("텔레그램 요약 전송 실패: %s", type(e).__name__)
    for f in files:
        if Path(f).suffix.lower() not in (".xlsx", ".html"):
            continue
        try:
            if doc_fn is None:
                import send_telegram
                doc_fn = send_telegram.send_document
            doc_fn(Path(f), f"{tag}{Path(f).name}")
            sent += 1
        except Exception as e:      # noqa: BLE001
            log.warning("문서 첨부 실패(%s): %s", Path(f).name, type(e).__name__)
    return sent


def deliver(date=None, send=True, send_fn=None, narrative=False, *, router=None, doc_fn=None, mode="paper", outdir=None) -> list[str]:
    """일일 보고 생성 + (그 주 마지막 거래일이면) 주간 메모 + (그 달 마지막 거래일이면) 월간 서한, 텔레그램 요약(14줄 이내)과 .xlsx·.html 첨부.
    주간·월간이 있는 날은 일일 요약 뒤에 기간 브리핑을 한 통씩 더 보낸다.
    실패는 예외 대신 로그와 빈/부분 결과(생성된 파일 경로 목록)."""
    date = str(date or datetime.now().strftime("%Y-%m-%d"))
    files, summary, extras, briefs = [], None, [], []
    try:
        d, fs = _build_daily_report(date, mode, narrative, router, outdir)
        files += fs
        summary = render_telegram(d)
    except Exception as e:      # noqa: BLE001
        log.warning("일일 보고 생성 실패: %s: %s", type(e).__name__, e)
    for kind, check in (("weekly", is_week_close), ("monthly", is_month_close)):
        try:
            if check(date):
                m, fs = _build_period_report(kind, date, mode, narrative, router, outdir)
                files += fs
                briefs.append(_period_brief(m))
                extras.append("주간 메모" if kind == "weekly" else "월간 서한")
        except Exception as e:      # noqa: BLE001
            log.warning("%s 생성 실패: %s: %s", kind, type(e).__name__, e)
    if send and files:
        text = summary or f"[{date}] 보고서 일부만 생성됨"
        if extras:
            text = "\n".join(text.splitlines()[:13] + ["첨부 포함: " + ", ".join(extras)])
        _send(text, files, send_fn, doc_fn, f"{date} ")
        for brief in briefs:
            _send(brief, [], send_fn, doc_fn)
    return files


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["daily", "weekly", "monthly"])
    ap.add_argument("--date")
    ap.add_argument("--mode", choices=["paper", "live"], default="paper")
    ap.add_argument("--narrative", action="store_true", help="llm_router report_ko 논평(수치 가드 통과분만 반영)")
    ap.add_argument("--no-send", action="store_true", help="텔레그램 전송 없이 파일만 생성")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    date = a.date or datetime.now().strftime("%Y-%m-%d")
    if a.kind == "daily":
        d, files = _build_daily_report(date, a.mode, a.narrative, None, None)
        summary = render_telegram(d)
    else:
        m, files = _build_period_report(a.kind, date, a.mode, a.narrative, None, None)
        summary = _period_brief(m)
    print("\n".join(files))
    if not a.no_send:
        _send(summary, files, None, None, f"{date} ")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
