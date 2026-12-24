"""포트폴리오 구성 제안(결정론). 주문을 만들지도 보내지도 않는다. 결과는 data/portfolio_opt.json 뿐이다.

  python scripts/portfolio_constructor.py

공분산(RMT 정제 + Ledoit-Wolf) → HRP·NCO → Black-Litterman(ANIP 뷰) → CVaR 최적화 → 한도로 깎기.
깎기는 비중을 줄이기만 한다(다시 키우지 않는다). 실제 주문은 언제나 risk_calculator 판정을 따로 거친다.
자료가 없거나 5일 넘게 낡았으면 빈 제안이다. CME 선물은 ETF 대용(etf_proxy)으로 표시한다.
slices 의 qty 는 부호가 있다(음수 = 줄이기).
낙폭 쿠션(Grossman-Zhou)은 위험자산 총비중 상한에 0~1 을 곱할 뿐이다. 낙폭 정보가 없으면 1(기존과 동일).
diagnostics(꼬리의존·점프·컨포멀 폭)는 참고값이며 비중을 바꾸지 않는다. 값이 없으면 None.
"""
from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import engine_context  # noqa: E402
import futures_risk as fr  # noqa: E402
import loss_guard  # noqa: E402
import modes  # noqa: E402
import risk_calculator as rc  # noqa: E402
import risk_policy  # noqa: E402
import safety  # noqa: E402
from quant_core import conformal_drift as cd  # noqa: E402
from quant_core import dependence_copula as dc  # noqa: E402
from quant_core import execution_tca as tca  # noqa: E402
from quant_core import jump_and_vol as jv  # noqa: E402
from quant_core import portfolio_opt as po  # noqa: E402

METHOD = "rmt+ledoit_wolf>hrp/nco>black_litterman>cvar>clip"
MAX_AGE = timedelta(days=5)
MIN_OBS, MAX_OBS = 60, 250
ANIP_HORIZON = 5        # cognitive_round.HORIZON (일봉 수): 기대수익을 하루치로 나눈다
STEPS = 5
EPS = 1e-9
TAIL_MAX_ASSETS = 8     # 꼬리의존은 비중이 큰 위험자산끼리만(쌍 수 제한)
MIN_JUMP_BARS = 30      # 점프 검정에 필요한 당일 5분 수익률 수


def _when(value) -> datetime | None:
    """epoch 초 또는 ISO 문자열 → UTC 시각. 해석 못 하면 None."""
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, timezone.utc)
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def _fresh(value, now: datetime) -> bool:
    t = _when(value)
    return t is not None and -timedelta(days=1) <= now - t <= MAX_AGE


def _unit(x) -> float:
    """ANIP 배수: [0,1] 로 자른다. 해석 못 하면 0(가장 보수적)."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return 0.0
    return min(max(v, 0.0), 1.0) if math.isfinite(v) else 0.0


def _proxy(symbol: str) -> tuple[str, str | None]:
    """(가격 자료를 쓸 종목, etf_proxy). CL·ES 같은 맨 기호가 상장 종목이면 주식으로 본다."""
    root = symbol[:-2] if symbol.endswith("=F") else symbol
    if root in fr.CONTRACTS and (symbol.endswith("=F") or symbol not in modes.all_known_symbols()):
        etf = fr.CONTRACTS[root]["etf_proxy"]
        return etf, etf
    return symbol, None


def _empty(notes: list[str], now: datetime) -> dict:
    return {"ts": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "method": METHOD, "rows": [], "cash_weight": 1.0, "notes": notes}


def _optimize(R: np.ndarray, assets: list[str], beliefs: list[dict], notes: list[str]) -> np.ndarray:
    n = len(assets)
    if n == 1:
        cov = np.atleast_2d(R.var(axis=0))
        base = np.ones(1)
    else:
        cov = (po.rmt_clean_cov(R) + po.ledoit_wolf(R)[0]) / 2
        nco = np.clip(po.nco_weights(cov), 0, None)
        base = (po.hrp_weights(cov) + nco / nco.sum()) / 2
    P, Q, Om = po.anip_views(beliefs, assets=assets)
    mu, _ = po.black_litterman(cov, base, P=P if len(Q) else None, Q=Q, Omega=Om)
    # 현금(수익 0) 열을 섞어야 종목 상한 20% 에서도 합 1 이 풀린다
    cash_cols = math.ceil(1 / common.MAX_SINGLE_WEIGHT)
    scen = np.hstack([R - R.mean(axis=0) + mu, np.zeros((len(R), cash_cols))])
    res = po.cvar_optimize(scen, target_cvar=risk_policy.RISK_BUDGET, max_weight=common.MAX_SINGLE_WEIGHT)
    if res["mode"] != "target":
        notes.append("CVaR 목표를 만족하는 해가 없어 CVaR 최소 해를 사용")
    return np.clip(res["weights"][:n], 0, None)


def _drawdown_scale(peak, equity) -> dict:
    """고점·현재 자산 → GZ 배수. 값이 없거나 깨졌으면 배수 1 (available=False)."""
    try:
        p, e = float(peak), float(equity)
        if not (math.isfinite(p) and math.isfinite(e) and p > 0 and e > 0):
            raise ValueError
    except (TypeError, ValueError):
        return {"available": False, "multiplier": 1.0, "drawdown": None}
    p = max(p, e)
    return {"available": True, "multiplier": po.grossman_zhou_scale([p, e]), "drawdown": round(1 - e / p, 4)}


def _finite_or_none(x) -> float | None:
    return round(float(x), 4) if math.isfinite(float(x)) else None


def _tail_dependence(R: np.ndarray, assets: list[str], idx: list[int]) -> dict:
    """idx 종목 쌍의 하방 꼬리의존 λ_L. 종목마다 가장 큰 값(상대 종목 포함)."""
    out: dict = {}
    for n, i in enumerate(idx):
        for j in idx[n + 1:]:
            for name, fn in (("student_t", dc.student_t_lower_tail), ("clayton", dc.clayton_lower_tail)):
                lam = _finite_or_none(fn(R[:, i], R[:, j])["lambda_L"])
                if lam is None:
                    continue
                for a, b in ((i, j), (j, i)):
                    row = out.setdefault(assets[a], {})
                    if lam > row.get(name, {}).get("lambda_L", -1.0):
                        row[name] = {"lambda_L": lam, "with": assets[b]}
    return out


def _jump_ratio(symbol: str, data: Path, now: datetime) -> float | None:
    """마지막 거래일 5분 수익률의 BNS 점프 비율 J/RV. 봉이 부족·낡음·NaN 이면 None."""
    try:
        bars = (common.load_json(data / "charts" / f"{symbol}.json", {}) or {}).get("m5") or []
        if not bars or not _fresh(bars[-1][0], now):
            return None
        day = _when(bars[-1][0]).date()
        px = np.array([float(b[4]) for b in bars if _when(b[0]).date() == day])
        if len(px) <= MIN_JUMP_BARS or not (np.isfinite(px).all() and (px > 0).all()):
            return None
        res = jv.bns_jump_ratio(np.diff(px) / px[:-1])
        return _finite_or_none(res["J"] / res["rv"]) if res["rv"] > 0 else None
    except (OSError, ValueError, TypeError, IndexError, AttributeError):
        return None


def _conformal_width(r: np.ndarray) -> float | None:
    """다음 하루 수익률의 90% 컨포멀 구간 폭. 자료 부족·NaN 이면 None."""
    if not np.isfinite(r).all() or not (r != 0).any():
        return None
    band = cd.aci_intervals(np.append(r, np.nan))      # 마지막 칸 = 아직 모르는 다음 날
    return _finite_or_none(band["hi"][-1] - band["lo"][-1])


def _diagnostics(R: np.ndarray, assets: list[str], w: dict, data: Path, now: datetime) -> dict:
    risky = [i for i, s in enumerate(assets) if modes.is_risk_asset(s)]
    top = sorted(risky, key=lambda i: -w[assets[i]])[:TAIL_MAX_ASSETS]
    out: dict = {}
    for name, fn in (("tail_dependence", lambda: _tail_dependence(R, assets, top)),
                     ("jump_ratio", lambda: {s: _jump_ratio(s, data, now) for s in assets}),
                     ("conformal_width", lambda: {s: _conformal_width(R[:, i]) for i, s in enumerate(assets)})):
        try:
            out[name] = fn()
        except Exception as e:  # noqa: BLE001  진단 실패가 제안을 비우지 않는다
            out[name] = None
            out.setdefault("errors", []).append(f"{name}: {type(e).__name__}")
    return out


def _slices(symbol: str, qty: int, px: float, sigma: float, adv: float, data: Path) -> list[dict]:
    """당일 거래량 모양이 있으면 VWAP, 없거나 참여율 10% 를 넘으면 Almgren-Chriss."""
    if not qty:
        return []
    total, sign = abs(qty), 1 if qty > 0 else -1
    path = None
    bars = (common.load_json(data / "charts" / f"{symbol}.json", {}) or {}).get("m5") or []
    try:
        last = [b for b in bars if _when(b[0]).date() == _when(bars[-1][0]).date()]
        if len(last) >= STEPS:
            profile = [sum(float(b[5]) for b in chunk) for chunk in np.array_split(np.array(last, float), STEPS)]
            path = tca.vwap_schedule(profile, total)
    except (ValueError, TypeError, IndexError, AttributeError):
        path = None
    if path is None:
        eta = px * max(sigma, 1e-6) / max(adv, 1.0)
        path = tca.almgren_chriss_trajectory(total, 1.0, STEPS, sigma * px, eta, lam=1e-6)["trades"]
    cum = np.rint(np.cumsum(path)).astype(int)       # 누적 반올림: 합이 정확히 총수량
    cum[-1] = total
    steps = np.diff(np.concatenate([[0], cum]))
    return [{"step": i + 1, "qty": sign * int(q)} for i, q in enumerate(steps) if q > 0]


def build(data: Path | None = None, now: datetime | None = None, write: bool = True) -> dict:
    data = Path(data) if data else common.DATA
    now = now or datetime.now(timezone.utc)
    try:
        out = _build(data, now)
    except Exception as e:  # noqa: BLE001  제안 실패는 빈 제안이다
        out = _empty([f"계산 실패: {type(e).__name__}: {e}"], now)
    if write:
        common.save_json(data / "portfolio_opt.json", out)
    return out


def _build(data: Path, now: datetime) -> dict:
    brief = common.load_json(data / "anip_brief.json", {}) or {}
    alloc_doc = common.load_json(data / "pod_allocation.json", {}) or {}
    market = common.load_json(data / "market_meta.json", {}) or {}
    weights = alloc_doc.get("weights")
    missing = [name for name, ok in (
        ("anip_brief", bool(brief.get("symbols")) and _fresh(brief.get("ts"), now)),
        ("pod_allocation", bool(weights) and _fresh(alloc_doc.get("ts"), now)),
        ("market_meta", _fresh(market.get("date"), now))) if not ok]
    if missing:
        return _empty([f"자료 없음 또는 5일 초과: {', '.join(missing)}"], now)

    # 실전/모의 장부 분리는 load_state 가 맡는다. data 를 따로 준 경우(시험)만 그 폴더의 장부를 읽는다.
    state = common.load_state() if data == common.DATA else common.load_state(data / "portfolio_state.json")
    if state.get("emergency_halt"):
        return _empty(["emergency_halt: 제안 없음"], now)
    held = state.get("positions") or {}
    notes = ["제안일 뿐 주문이 아니다. 주문은 risk_calculator 판정을 거쳐야 한다."]

    entries, proxies = {}, {}          # 가격 종목 → ANIP 행 / etf_proxy
    for sym, row in brief["symbols"].items():
        key, etf = _proxy(str(sym).upper())
        if key in entries and etf:     # 같은 대용 ETF 로 겹치면 먼저 온 것(현물 우선)
            continue
        entries[key] = row if isinstance(row, dict) else {}
        proxies[key] = etf

    series, frames = {}, {}
    for sym in sorted(set(entries) | set(held)):
        d = engine_context.daily(sym, data)
        if d is None or len(d) <= MIN_OBS or not _fresh(d["t"].iloc[-1].item() if hasattr(d["t"].iloc[-1], "item") else d["t"].iloc[-1], now):
            notes.append(f"{sym}: 일봉 자료 없음·부족·낡음으로 제외")
            continue
        d = d.tail(MAX_OBS + 1)
        if d["close"].nunique() < 2:      # 분산 0 이면 공분산 최적화가 전체를 비운다
            notes.append(f"{sym}: 가격 변동 없음(멈춘 자료)으로 제외")
            continue
        series[sym] = pd.Series(d["close"].to_numpy(float), index=d["t"].to_numpy())
        frames[sym] = d
    if not series:
        return _empty([*notes, "쓸 수 있는 가격 자료가 없다"], now)
    closes = pd.concat(series, axis=1, join="inner").sort_index()
    if len(closes) <= MIN_OBS:
        return _empty([*notes, "공통 거래일이 부족하다"], now)
    flat = [s for s in closes.columns if closes[s].nunique() < 2]     # 공통 구간에서만 멈춘 종목
    if flat:
        notes += [f"{s}: 가격 변동 없음(멈춘 자료)으로 제외" for s in flat]
        closes = closes.drop(columns=flat)
        if closes.empty or not len(closes.columns):
            return _empty([*notes, "쓸 수 있는 가격 자료가 없다"], now)
    assets = list(closes.columns)
    R = closes.pct_change().iloc[1:].to_numpy(float)
    sigma = R.std(axis=0, ddof=1)

    prices = {s: float(closes[s].iloc[-1]) for s in assets}
    prices.update({s: float(p) for s, p in {**(state.get("last_prices") or {}), **(market.get("prices") or {})}.items() if p})
    equity = risk_policy.equity_of(state.get("cash_usd", 0), held, prices)
    if equity <= 0:
        return _empty([*notes, "평가자산이 0 이하"], now)
    actual = {t: float(p.get("qty", 0)) * float(prices.get(t) or p.get("avg_price") or 0) / equity for t, p in held.items()}

    beliefs = []
    for i, s in enumerate(assets):
        row = entries.get(s) or {}
        er = row.get("expected_return_bps")
        if er is None or not row.get("ok", True):
            continue
        beliefs.append({"symbol": s, "expected_return_bps": float(er) / ANIP_HORIZON,
                        "return_std_bps": max(float(sigma[i]), 1e-4) * 1e4,
                        "epistemic_uncertainty": row.get("epistemic_uncertainty", row.get("jsd") or 0.0)})
    raw = _optimize(R, assets, beliefs, notes)
    w = dict(zip(assets, (float(x) for x in raw)))

    mode, pod = modes.get_mode(), modes.get_pod()
    mc = modes.MODES[mode]
    regime = market.get("regime", "BEAR_CRASH")
    eq_state = {**state, "last_prices": prices}
    budget = risk_policy.budget(eq_state, prices)
    frozen = []          # 신규 매수 금지 사유가 있으면 현재 비중을 넘지 않는다
    if rc.current_mdd(state, prices) >= mc["mdd_buy_block"]:
        frozen.append("MDD 차단")
    if budget["day_return"] <= -risk_policy.CIRCUIT_BREAKER:
        frozen.append("당일 손실 차단기")
    if frozen:
        notes.append(f"{', '.join(frozen)}: 늘리기 금지")
    earnings = {**modes.load_dynamic().get("earnings", {}), **(market.get("earnings") or {})}

    for s in assets:
        row = entries.get(s)
        risk = modes.is_risk_asset(s)
        cap = 1.0
        if risk:
            cap = mc["leveraged_weight"] if s in modes.LEVERAGED else mc["max_single_weight"]
            cap = min(cap, common.MAX_SINGLE_WEIGHT)
            vol_cap = engine_context.weight_cap(s, data)
            if vol_cap is not None and s not in modes.INDEX_ETFS:
                cap = min(cap, vol_cap)
        w[s] = min(w[s], cap)
        no_add = bool(frozen) or row is None or (pod == "shield" and risk) or rc.is_earnings_blackout(earnings.get(s), now.astimezone(safety.NY).date() if safety.NY else now.date())
        if row is not None:
            if str(row.get("direction", "")).upper() == "SHORT":
                w[s] = 0.0               # 현물은 롱 전용
            if float(row.get("kelly") or 0) <= 0:
                no_add = True
        if no_add:
            w[s] = min(w[s], actual.get(s, 0.0))

    def scale(keys, limit: float, label: str) -> None:
        total = sum(w[k] for k in keys)
        if total > limit + EPS:
            f = max(limit, 0.0) / total
            for k in keys:
                w[k] *= f
            notes.append(f"{label}: {total:.1%} → {max(limit, 0.0):.1%}")

    # 가격 자료가 없어 빠진 보유분도 한도는 차지한다
    other = {t: v for t, v in actual.items() if t not in w}
    risky = [s for s in assets if modes.is_risk_asset(s)]
    other_risk = sum(v for t, v in other.items() if modes.is_risk_asset(t))
    cap_regime = min(rc.regime_cap(regime), mc["regime_caps"].get(regime, min(mc["regime_caps"].values())))
    scale(risky, cap_regime - other_risk, f"국면 {regime} 주식 상한")

    pod_cap = sum(float(v) for v in weights.values()) if pod == "omni" else float(weights.get(pod, 0.0))
    scale(assets, min(pod_cap, 1.0, modes.alloc(mode)) - sum(other.values()), f"pod({pod}) 배분")

    def as_positions() -> dict:
        pos = {t: held[t] for t in other}
        for s in assets:
            if w[s] > EPS:
                pos[s] = {**held.get(s, {}), "qty": w[s] * equity / prices[s]}
        return pos

    # 당일 손실 예산(-2.8%): 이미 잃은 돈 + 손절까지의 위험
    room = budget["start"] * risk_policy.RISK_BUDGET - budget["lost"]
    fixed = risk_policy.open_risk({t: held[t] for t in other}, prices)
    var = risk_policy.open_risk(as_positions(), prices) - fixed
    if var > max(room - fixed, 0.0) + EPS:
        f = max(room - fixed, 0.0) / var
        for s in assets:
            w[s] *= f
        notes.append(f"손실 예산 -{risk_policy.RISK_BUDGET:.1%}: 비중 x{f:.2f}")

    # ANIP 은 맨 뒤에서 곱한다: 앞의 비례 축소가 감액분을 흡수해 사라지지 않게
    for s in assets:
        if entries.get(s) is not None:
            w[s] *= _unit(entries[s].get("size_multiplier")) * _unit(entries[s].get("stress_multiplier"))

    tail = loss_guard.portfolio_cvar({s: w[s] * equity for s in risky if w[s] > EPS}, data)
    if tail is not None and tail > equity * loss_guard.CVAR_LIMIT:
        f = equity * loss_guard.CVAR_LIMIT / tail
        for s in risky:
            w[s] *= f
        notes.append(f"CVaR {loss_guard.CVAR_LIMIT:.0%}: 위험자산 x{f:.2f}")

    # 낙폭 쿠션은 맨 마지막: 앞의 비례 축소가 여유를 다른 자산에 돌려주지 않게
    cushion = _drawdown_scale(state.get("peak_equity"), rc.equity(state, prices))
    if cushion["multiplier"] < 1.0:
        scale(risky, cap_regime * cushion["multiplier"] - other_risk, f"낙폭 {cushion['drawdown']:.1%} 쿠션")

    rows = []
    for i, s in enumerate(assets):
        target = math.floor(w[s] * 1e4) / 1e4        # 내림: 반올림으로 한도를 넘지 않게
        now_w = actual.get(s, 0.0)
        if target <= 0 and now_w <= 0:
            continue
        diff = target - now_w
        qty = int(abs(diff) * equity / prices[s]) * (1 if diff > 0 else -1)
        adv = float(frames[s]["volume"].tail(20).mean())
        adv = adv if math.isfinite(adv) and adv > 0 else 0.0
        impact = tca.impact_cost(qty, adv, float(sigma[i])) if adv else None
        rows.append({"symbol": s, "target_weight": target, "actual_weight": round(now_w, 4), "diff": round(diff, 4),
                     "slices": _slices(s, qty, prices[s], float(sigma[i]), adv, data),
                     "impact_bps": None if impact is None else round(impact, 2), "etf_proxy": proxies.get(s)})
    cash = 1.0 - sum(r["target_weight"] for r in rows) - sum(other.values())
    return {"ts": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "method": METHOD, "rows": rows,
            "cash_weight": round(min(max(cash, 0.0), 1.0), 4), "notes": notes,
            "diagnostics": {"drawdown_cushion": cushion, **_diagnostics(R, assets, w, data, now)}}


def main(argv=None) -> int:
    common.load_env()
    print(json.dumps(build(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
