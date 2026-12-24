"""결정론적 리스크 계산/검증기. 에이전트의 판단보다 이 코드의 VETO 가 우선한다.

CLI:
  python scripts/risk_calculator.py validate data/proposal.json 
  python scripts/risk_calculator.py size --equity 10000 --price 180 --stop-pct 0.07
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (ATTACK, DATA, MAX_SINGLE_WEIGHT, MDD_BUY_BLOCK, REGIME_CAPS,  # noqa: E402
                    RISK_ASSETS, equity, load_json, load_state)
import modes
from safety import NYSE_HOLIDAYS  # noqa: E402
import risk_policy  # noqa: E402
from safety import NY  # noqa: E402

EARNINGS_BLACKOUT_DAYS = 2  # D-2 ~ D-Day
ANIP_MAX_AGE_H = 6          # 이보다 오래된 ANIP 버스 항목은 무시한다(영향 없음)


def _anip_entry(ticker: str, now: datetime | None = None, path=None):
    """ANIP 버스에서 신선한(6시간 이내) 종목 항목을 돌려준다. 없거나 낡았거나 깨졌으면 None."""
    try:
        import anip_bus
        doc = anip_bus.latest(path)
        ent = (doc.get("symbols") or {}).get(str(ticker).upper())
        if not isinstance(ent, dict):
            return None
        ts = (ent.get("fused") or {}).get("ts_utc") or doc.get("ts")
        t = datetime.strptime(str(ts)[:19], "%Y-%m-%dT%H:%M:%S")
        age = ((now or datetime.now(timezone.utc).replace(tzinfo=None)) - t).total_seconds() / 3600
        if age < -0.1 or age > ANIP_MAX_AGE_H:
            return None
        return ent
    except Exception:       # noqa: BLE001  버스는 부가 정보: 읽기 실패는 기존 한도만 적용한다
        return None


def anip_violations(orders: list, val: dict, total: float, base_cap, now: datetime | None = None, path=None) -> list[str]:
    """신선한 ANIP 항목이 있는 BUY 종목에 대해서만 '줄이는 방향' 검사를 더한다(기존 한도는 그대로 둔다).
    kelly<=0 또는 stress_multiplier==0 이면 VETO, 사후 비중이 size_multiplier*stress_multiplier*기존 상한(base_cap(ticker))을 넘으면 VETO."""
    out: list[str] = []
    for t in sorted({o.get("ticker") for o in orders if str(o.get("side", "")).upper() == "BUY" and o.get("ticker")}):
        ent = _anip_entry(t, now, path)
        if ent is None:
            continue
        try:
            kelly = float(ent.get("kelly", 0.0))
            stm = min(max(float(ent.get("stress_multiplier", 1.0)), 0.0), 1.0)
            sm = min(max(float((ent.get("fused") or {}).get("size_multiplier", 1.0)), 0.0), 1.0)   # 1 초과는 완화라 잘라낸다
        except (TypeError, ValueError):
            continue
        if kelly <= 0:
            out.append(f"{t}: ANIP 켈리 {kelly:.3f} <= 0 (우위 없음): 신규 매수 차단")
            continue
        if stm <= 0:
            out.append(f"{t}: ANIP 스트레스 배수 0: 신규 매수 차단")
            continue
        cap = sm * stm * float(base_cap(t))
        w = val.get(t, 0.0) / total if total > 0 else 0.0
        if w > cap + 1e-9:
            out.append(f"{t}: 종목 비중 {w:.1%} > ANIP 유효 상한 {cap:.1%} (size {sm:.2f} x stress {stm:.2f} x 기존 {float(base_cap(t)):.0%}): 수량 축소 필요")
    return out


def business_days_until(target: date, today: date) -> int:
    """today -> target 까지 거래일 수 (오늘=0, 주말·NYSE 휴장일 제외). 과거면 음수."""
    if target == today:
        return 0
    step = 1 if target > today else -1
    d, n = today, 0
    while d != target:
        d += timedelta(days=step)
        if d.weekday() < 5 and d.isoformat() not in NYSE_HOLIDAYS.get(d.year, ()):
            n += step
    return n


def is_earnings_blackout(earnings_date, today: date | None = None) -> bool:
    if not earnings_date:
        return False
    today = today or date.today()
    if isinstance(earnings_date, str):
        earnings_date = datetime.strptime(earnings_date[:10], "%Y-%m-%d").date()
    return 0 <= business_days_until(earnings_date, today) <= EARNINGS_BLACKOUT_DAYS


def regime_cap(regime: str) -> float:
    return REGIME_CAPS.get(regime, REGIME_CAPS["BEAR_CRASH"])  # 모르면 가장 보수적


def position_size(equity_usd: float, price: float, stop_pct: float,
                  risk_per_trade: float = 0.01, max_weight: float = MAX_SINGLE_WEIGHT) -> int:
    """1회 손실이 자산의 risk_per_trade 를 넘지 않고, 단일 비중이 max_weight 를 넘지 않는 정수 수량."""
    if price <= 0 or stop_pct <= 0 or equity_usd <= 0:
        return 0
    by_risk = (equity_usd * risk_per_trade) / (price * stop_pct)
    by_weight = (equity_usd * max_weight) / price
    return max(int(min(by_risk, by_weight)), 0)


def _finite(v) -> bool:
    try:
        return math.isfinite(float(v))
    except (TypeError, ValueError):
        return False


def current_mdd(state: dict, prices: dict | None = None) -> float:
    eq = equity(state, prices)
    peak = max(float(state.get("peak_equity", eq)), eq)
    return 0.0 if peak <= 0 else max(0.0, (peak - eq) / peak)


def _weights(cash: float, positions: dict, prices: dict):
    qty_val = {t: p["qty"] * float(prices.get(t, p["avg_price"])) for t, p in positions.items()}
    total = cash + sum(qty_val.values())
    return qty_val, total


def validate_orders(proposal: dict, state: dict, market: dict, today: date | None = None,
                    mode: str | None = None) -> dict:
    """mode 를 주면 해당 모드의 한도(국면 상한, 종목 상한, 손절폭, 손익비, 모드 자금 배분, 유니버스)가 추가로 적용된다.
    mode 가 None 이면 기존(장기 12종목) 규칙 그대로다.
    proposal: {"orders":[{ticker, side, qty, limit_price, stop_loss, target}]}
    market: {"regime": str, "prices": {T: px}, "earnings": {T: 'YYYY-MM-DD'}}"""
    violations: list[str] = []
    today = today or (datetime.now(NY).date() if NY is not None else date.today())
    regime = market.get("regime", "BEAR_CRASH")
    prices = {**state.get("last_prices", {}), **market.get("prices", {})}
    earnings = dict(market.get("earnings", {}))
    orders = proposal.get("orders", [])

    mode = modes.MODE if mode else None          # 옛 모드 이름은 모두 단일 규칙
    mc = modes.MODES[mode] if mode else None
    statarb_only: set[str] = set()      # statarb pod 라서 추가로 허용한 종목
    if mc:
        earnings.update({k: v for k, v in modes.load_dynamic()["earnings"].items() if k not in earnings})
        universe = set(modes.universe_for(mode))
        caps = mc["regime_caps"]
        cap_of = lambda r: caps.get(r, min(caps.values()))  # noqa: E731  모르는 국면이면 가장 보수적인 값
        single_cap, mdd_block = mc["max_single_weight"], mc["mdd_buy_block"]
        is_risk = modes.is_risk_asset
        if modes.get_pod() == "statarb":
            statarb_only = set(modes.STATARB_SYMBOLS) - set(modes.UNIVERSE)   # 핵심 12종목 밖 페어는 실적일 확인 필수
            universe |= statarb_only
    else:
        universe, cap_of = None, regime_cap
        single_cap, mdd_block = MAX_SINGLE_WEIGHT, MDD_BUY_BLOCK
        is_risk = lambda t: t in RISK_ASSETS  # noqa: E731

    if state.get("emergency_halt"):
        violations.append("EMERGENCY_HALT 활성: 모든 주문 거부")

    if modes.get_pod() == "shield":           # V4 방어 pod: 안전자산 외 신규 매수 VETO (더 엄격해지기만 한다)
        violations += [f"{o.get('ticker')}: 방어(shield) pod 는 안전자산 외 신규 매수 차단" for o in orders
                       if str(o.get("side", "")).upper() == "BUY" and o.get("ticker") not in modes.SAFE_ASSETS]

    cash = float(state["cash_usd"])
    positions = {t: dict(p) for t, p in state["positions"].items()}
    # NaN 은 모든 비교를 거짓으로 만들어 한도를 통과시킨다: 매수가 있으면 계좌·보유 시세 값이 정상인지 먼저 본다
    if any(str(o.get("side", "")).upper() == "BUY" for o in orders):
        held_px = [prices.get(t, p.get("avg_price")) for t, p in positions.items()]
        nums = [cash, *(state[k] for k in ("peak_equity", "prev_equity") if state.get(k) is not None),
                *(p.get("qty") for p in positions.values())]
        if not (all(_finite(n) for n in nums) and all(_finite(x) and float(x) > 0 for x in held_px)):
            violations.append("계좌·보유 시세에 비정상 값(NaN/Inf/0 이하): 신규 매수 차단")
        unpriced = sorted(t for t in positions if t not in prices)     # 매입가로 평가하면 손실이 가려진다
        if unpriced:
            violations.append(f"보유 종목 시세 없음({', '.join(unpriced)}): 신규 매수 차단")
        # 시각 기록이 없는 옛 장부는 통과. 4일 = 주말 + 휴장 하루
        seen = state.get("last_prices_at") or {}
        asof = market.get("price_asof") or market.get("date")
        seen = {**seen, **dict.fromkeys(market.get("prices", {}), asof)}

        def old(d) -> bool:
            try:
                return not -1 <= (today - date.fromisoformat(str(d)[:10])).days <= 4   # 미래 날짜도 거부(KST 수집은 하루 앞섬)
            except ValueError:                                    # 깨진 날짜는 오래된 것으로 본다
                return True
        stale = sorted(t for t in positions if seen.get(t) is not None and old(seen[t]))
        if stale:
            violations.append(f"보유 종목 시세 오래됨({', '.join(stale)}): 신규 매수 차단")
        if asof is not None and old(asof):     # 보유가 없어도 낡은 자료로는 사지 않는다
            violations.append(f"시장 자료 오래됨({asof}): 신규 매수 차단")
        dated = str(market.get("date") or "")[:10]     # price_asof 가 정상이어도 date 가 미래면 거부
        if dated > (today + timedelta(days=1)).isoformat():
            violations.append(f"시장 자료 날짜가 미래({dated}): 신규 매수 차단")
    mdd = current_mdd(state, prices)
    buys_present = any(o.get("side", "").upper() == "BUY" for o in orders)

    if buys_present and mdd >= mdd_block:
        violations.append(f"MDD {mdd:.1%} >= {mdd_block:.0%}: 신규 매수 차단")

    # 매도 먼저, 매수 나중 순서로 사후 포트폴리오 시뮬레이션
    for o in sorted(orders, key=lambda x: 0 if x.get("side", "").upper() == "SELL" else 1):
        t, side = o.get("ticker"), o.get("side", "").upper()
        qty = float(o.get("qty", 0))
        lim = o.get("limit_price")
        px = float(prices.get(t, 0) if lim is None or lim == "" else lim)      # 0 은 시세로 대체하지 않고 오류
        if not (_finite(qty) and _finite(px)) or qty <= 0 or px <= 0:
            violations.append(f"{t}: 수량/가격 오류")
            continue
        if universe is not None and side == "BUY" and t not in universe:
            violations.append(f"{t}: {mc['ko']} 유니버스 밖 종목")
            continue
        if side == "SELL":
            held = positions.get(t, {}).get("qty", 0)
            if qty > held:
                violations.append(f"{t}: 보유({held}) 초과 매도")
                continue
            positions[t]["qty"] -= qty
            cash += qty * px
            if positions[t]["qty"] == 0:
                del positions[t]
        elif side == "BUY":
            if t in statarb_only and not earnings.get(t):
                violations.append(f"{t}: 실적일 확인 불가 — 신규 매수 차단")
            if (t in ATTACK or (mc and t in earnings)) and is_earnings_blackout(earnings.get(t), today):
                violations.append(f"{t}: 실적 발표 D-2 블랙아웃 — 신규 매수 차단 ({earnings.get(t)})")
                continue
            sl = o.get("stop_loss")
            now_px = market.get("prices", {}).get(t)
            if now_px is not None and not (_finite(now_px) and float(now_px) > 0):
                violations.append(f"{t}: 현재가 비정상({now_px}): 신규 매수 차단")
            elif now_px is not None and sl and _finite(sl) and float(now_px) <= float(sl):
                violations.append(f"{t}: 현재가 ${float(now_px):,.2f} 가 이미 손절가 이하(갭 하락): 신규 매수 차단")
            if o.get("target") and not _finite(o.get("target")):
                violations.append(f"{t}: 목표가 비정상")
            if not sl or not _finite(sl) or float(sl) <= 0 or float(sl) >= px:
                violations.append(f"{t}: 손절가 누락/비정상 (stop_loss < 진입가 필수)")
            elif mc:
                dist = (px - float(sl)) / px
                if dist > mc["max_stop_pct"] + 1e-9:
                    violations.append(f"{t}: 손절폭 {dist:.1%} > {mc['ko']} 한도 {mc['max_stop_pct']:.0%}")
                if dist < mc["min_stop_pct"] - 1e-9:
                    violations.append(f"{t}: 손절폭 {dist:.2%}가 너무 좁음 (최소 {mc['min_stop_pct']:.1%}, 잡음에 털림)")
                tg = o.get("target")
                if tg and float(tg) > px:
                    rr = (float(tg) - px) / (px - float(sl))
                    if rr < mc["min_rr"] - 1e-9:
                        violations.append(f"{t}: 손익비 {rr:.2f} < 최소 {mc['min_rr']}")
                else:
                    violations.append(f"{t}: {mc['ko']}는 목표가(target) 필수")
            if mc and t in modes.LEVERAGED and side == "BUY":
                violations.append(f"{t}: 레버리지 ETF 매수 금지")
            cost = qty * px
            if cost > cash + 1e-9:
                violations.append(f"{t}: 현금 부족 (필요 ${cost:,.2f} / 가용 ${cash:,.2f})")
                continue
            cash -= cost
            cur = positions.get(t)
            if cur:
                tot = cur["qty"] + qty
                cur["avg_price"] = (cur["qty"] * cur["avg_price"] + cost) / tot
                cur["qty"] = tot
            else:
                positions[t] = {"qty": qty, "avg_price": px, **({"mode": mode} if mode else {})}
            if sl and 0 < float(sl) < px:
                positions[t]["stop_loss"] = float(sl)
        else:
            violations.append(f"{t}: side 오류 ({side})")

    val, total = _weights(cash, positions, prices)
    if total > 0:
        eq_weight = sum(v for t, v in val.items() if is_risk(t)) / total
        cap = cap_of(regime)
        # 매수가 포함된 제안이 사후에 상한을 넘으면 VETO. (매도만으로 상한을 향해 줄이는 제안은 허용)
        pre_val, pre_total = _weights(float(state["cash_usd"]), state["positions"], prices)
        pre_w = sum(v for t, v in pre_val.items() if is_risk(t)) / pre_total if pre_total else 0
        if eq_weight > cap + 1e-9 and (buys_present or eq_weight > pre_w + 1e-9):
            violations.append(f"국면 {regime}: 주식 비중 {eq_weight:.1%} > 상한 {cap:.0%}")
        for t, v in val.items():
            if mc:
                limit = mc["leveraged_weight"] if t in modes.LEVERAGED else (None if t in modes.INDEX_ETFS or not is_risk(t) else single_cap)
                if buys_present and limit is not None and v / total > limit + 1e-9:    # 매도만 하는 제안은 막지 않는다
                    violations.append(f"{t}: 종목 비중 {v/total:.1%} > {mc['ko']} 한도 {limit:.0%}")
            elif t in RISK_ASSETS and t != "QQQ" and v / total > single_cap + 1e-9:
                violations.append(f"{t}: 단일 종목 비중 {v/total:.1%} > {single_cap:.0%}")
        if buys_present:
            def _base(t):
                lim = mc["leveraged_weight"] if (mc and t in modes.LEVERAGED) else None
                return lim if lim is not None else single_cap
            violations += anip_violations(orders, val, total, _base)
        if mc and buys_present:
            over = risk_policy.violation(state, positions, prices)
            if over:
                violations.append(over)
            sv = modes.sleeve_value(positions, prices, mode)
            sleeve_cap = modes.alloc(mode) * total
            if sv > sleeve_cap + 1e-9:
                violations.append(f"{mc['ko']} 자금 {sv / total:.1%} > 배분 한도 {modes.alloc(mode):.0%}")
            n_pos = sum(1 for p in positions.values() if modes.position_mode(p) == mode)
            if n_pos > mc["max_positions"]:
                violations.append(f"{mc['ko']} 동시 보유 {n_pos}개 > 한도 {mc['max_positions']}개")
    else:
        eq_weight = 0.0

    return {
        "verdict": "VETO" if violations else "APPROVED",
        "violations": violations,
        "regime": regime,
        "post_equity_weight": round(eq_weight, 4),
        "regime_cap": cap_of(regime),
        "mdd": round(mdd, 4),
        **({"mode": mode} if mode else {}),
    }


def deleverage_plan(state: dict, market: dict) -> list[dict]:
    """현재 주식 비중이 국면 상한을 넘으면 줄여야 할 매도 목록(비중 큰 종목부터)을 산출."""
    prices = {**state.get("last_prices", {}), **market.get("prices", {})}
    val, total = _weights(float(state["cash_usd"]), state["positions"], prices)
    cap = regime_cap(market.get("regime", "BEAR_CRASH"))
    excess = sum(v for t, v in val.items() if t in RISK_ASSETS) - cap * total
    plan = []
    for t, v in sorted(((t, v) for t, v in val.items() if t in RISK_ASSETS), key=lambda x: -x[1]):
        if excess <= 0:
            break
        sell_val = min(v, excess)
        qty = int(sell_val // float(prices[t])) + (1 if sell_val % float(prices[t]) else 0)
        qty = min(qty, int(state["positions"][t]["qty"]))
        if qty > 0:
            plan.append({"ticker": t, "side": "SELL", "qty": qty, "limit_price": float(prices[t])})
            excess -= qty * float(prices[t])
    return plan


def load_market_meta() -> dict:
    return load_json(DATA / "market_meta.json", {"regime": "BEAR_CRASH", "prices": {}, "earnings": {}})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate")
    v.add_argument("proposal")
    v.add_argument("--mode", default=None, help=argparse.SUPPRESS)
    v.add_argument("--no-log", action="store_true", help="VETO 감사 기록을 매매일지에 남기지 않는다")
    s = sub.add_parser("size")
    s.add_argument("--equity", type=float, required=True)
    s.add_argument("--price", type=float, required=True)
    s.add_argument("--stop-pct", type=float, required=True)
    a = ap.parse_args(argv)
    if a.cmd == "size":
        print(position_size(a.equity, a.price, a.stop_pct))
        return 0
    proposal = json.loads(Path(a.proposal).read_text(encoding="utf-8"))
    mode = modes.get_mode()
    state = load_state()
    res = validate_orders(proposal, state, load_market_meta(), mode=mode)
    import loss_guard
    extra = loss_guard.violations(proposal.get("orders", []), state, mode)
    if modes.get_pod() == "micro":      # 분봉 엔진 pod: 당일 거래 문턱 추가
        extra += loss_guard.day_trade_violations(proposal.get("orders", []), state)
    import engine
    extra += engine.violations(proposal.get("orders", []), mode)
    if extra:
        res = {**res, "verdict": "VETO", "violations": [*res["violations"], *extra]}
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if res["verdict"] == "VETO" and not a.no_log:
        try:       # 감사 기록 실패가 판정을 바꾸지 않는다 (telemetry._vetoes_today 가 집계)
            import trade_journal
            trade_journal.record({"status": "VETO", "kind": "risk_veto", "mode": mode,
                                  "symbol": ",".join(sorted({str(o.get("ticker") or o.get("symbol")) for o in proposal.get("orders", []) if o.get("ticker") or o.get("symbol")}))[:60],
                                  "reason": "; ".join(str(x) for x in res.get("violations", []))[:300]})
        except Exception:       # noqa: BLE001
            pass
    return 0 if res["verdict"] == "APPROVED" else 3


if __name__ == "__main__":
    sys.exit(main())
