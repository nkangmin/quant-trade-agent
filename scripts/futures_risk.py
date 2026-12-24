"""선물(모의 전용) 위험 검증. 크기 한도는 '손절 시 손실'로 걸고, 총 명목 레버리지 상한(3배)을 함께 건다.

주문 크기 = 남은 손실 예산 ÷ (진입-손절 거리 × 승수 × 갭 계수). 총 명목/자산이 MAX_FUTURES_LEVERAGE 를 넘으면 신규 VETO.
BEAR_CRASH 국면에서는 주식 위험노출 + 지수선물 순명목 + 신규 지수선물 매수 명목이 국면 주식 상한을 넘으면 VETO.
증거금은 가정값이다(브로커 실제 값 확인 필요). 판정은 코드가 하며 에이전트가 VETO 를 번복할 수 없다.
이 모듈은 주문을 내지 않는다. 실전 모드(PAPER_TRADING=False)에서는 모든 주문을 VETO 한다.
"""
from __future__ import annotations

import math

import calendar
from datetime import date, datetime, timedelta

QUARTERLY = (3, 6, 9, 12)          # H M U Z
BIMONTHLY = (2, 4, 6, 8, 10, 12)   # 금 활성 월물 G J M Q V Z
MONTHLY = tuple(range(1, 13))
CLASSES = ("equity_index", "metals", "energy", "rates")


def _c(cls, exchange, tick, mult, m_init, m_maint, etf, cycle, rule, micro):
    return {"class": cls, "exchange": exchange, "tick": tick, "mult": mult,
            "margin_init": m_init, "margin_maint": m_maint, "margin_is_estimate": True,
            "etf_proxy": etf, "cycle": cycle, "expiry_rule": rule, "micro": micro}


# 계약 사양: 거래소·호가단위·승수는 거래소 사양. margin_* 은 가정값(추정) — 실제 증거금은 브로커·변동성에 따라 다르다.
# MNQ·NQ 증거금 값은 기존 값 그대로 둔다(quant_alpha_lab_v2 가 MNQ 값을 쓴다).
CONTRACTS = {
    "ES": _c("equity_index", "CME", 0.25, 50.0, 27500.0, 25000.0, "SPY", QUARTERLY, "third_friday", False),
    "MES": _c("equity_index", "CME", 0.25, 5.0, 2750.0, 2500.0, "SPY", QUARTERLY, "third_friday", True),
    "NQ": _c("equity_index", "CME", 0.25, 20.0, 21000.0, 19000.0, "QQQ", QUARTERLY, "third_friday", False),
    "MNQ": _c("equity_index", "CME", 0.25, 2.0, 2100.0, 1900.0, "QQQ", QUARTERLY, "third_friday", True),
    "YM": _c("equity_index", "CBOT", 1.0, 5.0, 16500.0, 15000.0, "DIA", QUARTERLY, "third_friday", False),
    "MYM": _c("equity_index", "CBOT", 1.0, 0.5, 1650.0, 1500.0, "DIA", QUARTERLY, "third_friday", True),
    "RTY": _c("equity_index", "CME", 0.1, 50.0, 10000.0, 9000.0, "IWM", QUARTERLY, "third_friday", False),
    "M2K": _c("equity_index", "CME", 0.1, 5.0, 1000.0, 900.0, "IWM", QUARTERLY, "third_friday", True),
    "GC": _c("metals", "COMEX", 0.1, 100.0, 22000.0, 20000.0, "GLD", BIMONTHLY, "before_delivery", False),
    "MGC": _c("metals", "COMEX", 0.1, 10.0, 2200.0, 2000.0, "GLD", BIMONTHLY, "before_delivery", True),
    "CL": _c("energy", "NYMEX", 0.01, 1000.0, 6600.0, 6000.0, "USO", MONTHLY, "cl", False),
    "MCL": _c("energy", "NYMEX", 0.01, 100.0, 660.0, 600.0, "USO", MONTHLY, "mcl", True),
    "ZB": _c("rates", "CBOT", 1 / 32, 1000.0, 5000.0, 4500.0, "TLT", QUARTERLY, "before_delivery", False),
    "ZN": _c("rates", "CBOT", 1 / 64, 1000.0, 2400.0, 2200.0, "IEF", QUARTERLY, "before_delivery", False),
}
for _s, _spec in CONTRACTS.items():
    _spec["yahoo"] = f"{_s}=F"

LOSS_BUDGET = 0.028        # 당일 손실 예산 (CLAUDE.md: 당일 -2.8%)
GAP_FACTOR = 1.5           # 손절가를 건너뛰는 갭 가정: 손절 거리의 1.5배를 손실로 본다
MARGIN_BLOCK = 0.60        # 증거금 사용률이 넘으면 신규 진입 금지
MARGIN_FLATTEN = 0.80      # 넘으면 전량 정리 대상
MIN_RR = 1.7
EXPIRY_BLOCK_DAYS = 5      # 만기 5거래일 이내 신규 진입 금지
MDD_BLOCK = 0.15
HOLIDAY_BUFFER_BDAYS = 1   # 휴장일 달력이 없으므로 계산한 만기를 1영업일 앞당겨 본다(보수적)
MAX_FUTURES_LEVERAGE = 3.0  # 선물 총 명목(보유+신규, 전 자산군, 방향 무관) ÷ 자산이 넘으면 신규 진입 VETO


def _bdays(target: date, today: date) -> int:
    if target <= today:
        return 0 if target == today else -1
    d, n = today, 0
    while d < target:
        d = date.fromordinal(d.toordinal() + 1)
        if d.weekday() < 5:
            n += 1
    return n


def _is_bday(d: date) -> bool:
    return d.weekday() < 5


def _sub_bdays(d: date, n: int) -> date:
    while n > 0:
        d -= timedelta(days=1)
        if _is_bday(d):
            n -= 1
    return d


def _last_bday(y: int, m: int) -> date:
    d = date(y, m, calendar.monthrange(y, m)[1])
    while not _is_bday(d):
        d -= timedelta(days=1)
    return d


def _prev_month(y: int, m: int) -> tuple[int, int]:
    return (y - 1, 12) if m == 1 else (y, m - 1)


def _next_month(y: int, m: int) -> tuple[int, int]:
    return (y + 1, 1) if m == 12 else (y, m + 1)


def _third_friday(y: int, m: int) -> date:
    first = date(y, m, 1)
    return date(y, m, 1 + (4 - first.weekday()) % 7 + 14)


def last_safe_day(symbol: str, year: int, month: int) -> date:
    """계약월(year, month)의 보수적 마지막 보유일. 휴장일은 모르므로 HOLIDAY_BUFFER_BDAYS 만큼 더 앞당긴다.
    - 주가지수: 계약월 셋째 금요일(현금 결제)
    - 금·국채(실물 인도): 최초 통지일(전월 마지막 영업일) 2영업일 전 — 인도 위험 전에 나온다
    - CL: 전월 25일의 3영업일 전(25일이 휴일이면 4영업일 전). MCL 은 그보다 1영업일 전"""
    rule = CONTRACTS[symbol]["expiry_rule"]
    if rule == "third_friday":
        d = _third_friday(year, month)
    elif rule == "before_delivery":
        d = _sub_bdays(_last_bday(*_prev_month(year, month)), 2)
    else:
        py, pm = _prev_month(year, month)
        d25 = date(py, pm, 25)
        d = _sub_bdays(d25, 3 if _is_bday(d25) else 4)
        if rule == "mcl":
            d = _sub_bdays(d, 1)
    return _sub_bdays(d, HOLIDAY_BUFFER_BDAYS)


def expiry_check(symbol: str, expiry, contract_month=None) -> tuple[date | None, list[str]]:
    """(실효 만기일, 위반 목록). 실효 만기 = 주문에 적힌 만기와 상품 규칙으로 계산한 날 중 이른 날.
    contract_month('YYYY-MM')가 없으면 만기일의 월을 계약월로 본다. 원유(최종거래일이 전월)는
    만기월·다음월 두 해석 중 더 이른 날을 쓴다(보수적)."""
    try:
        exp_d = datetime.strptime(str(expiry)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None, ["만기일을 알 수 없어 거부"]
    spec = CONTRACTS.get(str(symbol).upper())
    if not spec:
        return exp_d, []
    if contract_month:
        try:
            cy, cm = int(str(contract_month)[:4]), int(str(contract_month)[5:7])
            if not 1 <= cm <= 12:
                raise ValueError
        except (TypeError, ValueError):
            return None, ["계약월 형식 오류(YYYY-MM)"]
        cands = [(cy, cm)]
    elif spec["expiry_rule"] in ("cl", "mcl"):
        cands = [(exp_d.year, exp_d.month), _next_month(exp_d.year, exp_d.month)]
    else:
        cands = [(exp_d.year, exp_d.month)]
    v = [f"{symbol} {y}-{m:02d}: 상장 월물 주기 밖(허용 월 {list(spec['cycle'])})" for y, m in cands if m not in spec["cycle"]]
    if v:
        return None, v
    eff = min([exp_d] + [last_safe_day(str(symbol).upper(), y, m) for y, m in cands])
    return eff, []


def open_risk_usd(futures: list[dict]) -> float:
    """이미 열린 선물이 손절될 때(갭 가정 포함) 잃는 돈."""
    total = 0.0
    for f in futures or []:
        spec = CONTRACTS.get(f["symbol"])
        if spec and f.get("stop"):
            total += f["qty"] * abs(f["entry"] - f["stop"]) * spec["mult"] * GAP_FACTOR
    return total


def margin_used_usd(futures: list[dict]) -> float:
    return sum(f["qty"] * CONTRACTS[f["symbol"]]["margin_init"] for f in futures or [] if f["symbol"] in CONTRACTS)


def max_contracts(equity: float, entry: float, stop: float, symbol: str, used_risk: float = 0.0,
                  loss_used_usd: float = 0.0) -> int:
    """남은 손실 예산 안에서 살 수 있는 최대 계약 수(정수, 내림)."""
    spec = CONTRACTS.get(symbol)
    if not spec or equity <= 0 or entry <= 0 or stop <= 0 or entry == stop:
        return 0
    budget = equity * LOSS_BUDGET - loss_used_usd - used_risk
    per = abs(entry - stop) * spec["mult"] * GAP_FACTOR
    return max(int(budget // per), 0) if budget > 0 else 0


def _is_paper() -> bool:
    try:
        import common
        return common.is_paper()
    except Exception:        # 확인할 수 없으면 실전으로 보고 거부한다
        return False


def _is_shield() -> bool:
    try:
        import modes
        return modes.get_pod() == "shield"
    except Exception:        # 확인할 수 없으면 방어로 보고 더 엄격하게
        return True


INVERSE_ETFS = {"SQQQ", "SOXS", "SPXU"}


def _shield_allows(order: dict, state: dict) -> bool:
    """방어 pod 의 신규 진입 허용분: 금 매수, 또는 보유 주식·지수선물 롱 명목을 넘지 않는 지수선물 매도(헤지).
    청산에는 적용하지 않는다."""
    sym, side = str(order.get("symbol", "")).upper(), order.get("side")
    spec = CONTRACTS.get(sym)
    if not spec:
        return False
    if sym in ("GC", "MGC"):
        return side == "BUY"
    if spec["class"] != "equity_index" or side != "SELL":
        return False
    try:
        import modes
        last = state.get("last_prices") or {}
        long_usd = sum(float(p.get("qty", 0)) * float(last.get(t) or p.get("avg_price") or 0)
                       for t, p in (state.get("positions") or {}).items()
                       if modes.is_risk_asset(t) and t not in INVERSE_ETFS)
        short_usd = float(order["qty"]) * float(order["limit_price"]) * spec["mult"]
        for f in state.get("futures") or []:
            s = CONTRACTS.get(f["symbol"])
            if s and s["class"] == "equity_index":
                n = f["qty"] * float((state.get("futures_prices") or {}).get(f["symbol"]) or f["entry"]) * s["mult"]
                if f["side"] == "BUY":
                    long_usd += n
                else:
                    short_usd += n
    except (TypeError, ValueError, KeyError):
        return False
    return 0 < short_usd <= long_usd


def _mark(f: dict, state: dict) -> float:
    return float((state.get("futures_prices") or {}).get(f["symbol"]) or f["entry"])


def gross_notional_usd(state: dict) -> float:
    """보유 선물 총 명목(전 자산군, 방향 무관 절대값). 시세가 없으면 진입가."""
    return sum(abs(f["qty"] * _mark(f, state) * CONTRACTS[f["symbol"]]["mult"])
               for f in state.get("futures") or [] if f.get("symbol") in CONTRACTS)


def _regime(state: dict, market: dict | None) -> str | None:
    """국면. market 이 주어지면(실제 호출 경로) 그 값을 쓰고, 읽을 수 없거나 모르는 값이면 BEAR_CRASH.
    market 이 없으면 state["regime"] — 키가 없는 단위 상태는 None(국면 검사 생략), 있는데 모르는 값이면 BEAR_CRASH."""
    import common
    if market is not None:
        r = str((market.get("regime") if isinstance(market, dict) else "") or "").upper()
        return r if r in common.REGIME_CAPS else "BEAR_CRASH"
    if "regime" not in state:
        return None
    r = str(state.get("regime") or "").upper()
    return r if r in common.REGIME_CAPS else "BEAR_CRASH"


def _stock_risk_usd(state: dict, market: dict | None) -> float:
    """주식 위험자산 노출($). 안전자산(SGOV·GLD 등)은 빼고, 인버스 ETF 도 노출로 센다(보수적)."""
    prices = {**(state.get("last_prices") or {}), **((market or {}).get("prices") or {})}
    try:
        import modes
        is_risk = modes.is_risk_asset
    except Exception:          # 판별할 수 없으면 모두 위험자산으로 본다(보수적)
        is_risk = lambda t: True  # noqa: E731
    return sum(float(p.get("qty", 0)) * float(prices.get(t) or p.get("avg_price") or 0)
               for t, p in (state.get("positions") or {}).items() if is_risk(t))


def _net_index_notional_usd(state: dict) -> float:
    """보유 주가지수 선물 순명목(롱 +, 숏 -)."""
    total = 0.0
    for f in state.get("futures") or []:
        s = CONTRACTS.get(f.get("symbol"))
        if s and s["class"] == "equity_index":
            total += (-1 if f.get("side") == "SELL" else 1) * f["qty"] * _mark(f, state) * s["mult"]
    return total


def validate_futures(order: dict, state: dict, equity: float, today: date | None = None,
                     market: dict | None = None) -> dict:
    """order: {symbol, side BUY|SELL, qty(정수 계약), limit_price, stop_loss, target, expiry 'YYYY-MM-DD',
    contract_month 'YYYY-MM'(선택)}
    state: {emergency_halt, futures:[{symbol, side, qty, entry, stop}], prev_equity, peak_equity, regime(선택)}
    market: 주식 커널과 같은 market_meta({regime, prices}). 실제 경로는 이것을 넘긴다(국면을 모르면 BEAR_CRASH).
    신규 진입 전용이다. 청산(futures_book.close_position)은 이 검증을 거치지 않으므로 막히지 않는다."""
    v: list[str] = []
    today = today or date.today()
    sym = str(order.get("symbol", "")).upper()
    bad = [k for k in ("limit_price", "stop_loss", "target") if not math.isfinite(float(order.get(k) or 0))]
    if bad:
        v.append(f"비정상 값(NaN/Inf): {', '.join(bad)}")
        order = {**order, **{k: 0 for k in bad}}
    spec = CONTRACTS.get(sym)
    qty, px = order.get("qty"), float(order.get("limit_price") or 0)
    stop, target = float(order.get("stop_loss") or 0), float(order.get("target") or 0)
    side = order.get("side")
    futures = state.get("futures") or []

    if not _is_paper():
        v.append("실전 모드(PAPER_TRADING=False): 선물은 모의 전용이라 모든 주문 거부")
    if state.get("emergency_halt"):
        v.append("EMERGENCY_HALT 활성: 모든 주문 거부")
    if _is_shield() and not _shield_allows(order, state):
        v.append("방어(shield) pod: 금 매수와 보유 롱 범위 안의 지수선물 매도 헤지 외 신규 선물 진입 차단")
    if not spec:
        v.append(f"{sym or '?'}: 지원하지 않는 선물(지원: {', '.join(CONTRACTS)})")
    if side not in ("BUY", "SELL"):
        v.append("매수·매도 구분이 없음")
    if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1:
        v.append("계약 수는 1 이상의 정수여야 함")
    if px <= 0:
        v.append("지정가가 없음")
    if not stop:
        v.append("손절 없는 선물 주문은 거부")
    elif px > 0 and ((side == "BUY" and stop >= px) or (side == "SELL" and stop <= px)):
        v.append("손절가가 진입 방향과 맞지 않음")
    if px > 0 and stop and target:
        risk, reward = abs(px - stop), abs(target - px)
        if (side == "BUY" and target <= px) or (side == "SELL" and target >= px):
            v.append("목표가가 진입 방향과 맞지 않음")
        elif risk and reward / risk < MIN_RR:
            v.append(f"손익비 {reward / risk:.2f} < 최소 {MIN_RR}")
    elif not target:
        v.append("목표가 없음(손익비 확인 불가)")

    held = next((f for f in futures if f.get("symbol") == sym), None)
    if held and stop:
        # 추가 진입은 새 손절이 보유분 전체에 적용된다: 손절을 넓히거나 다른 만기를 섞지 않는다
        old = float(held.get("stop") or 0)
        if old and ((side == "BUY" and stop < old) or (side == "SELL" and stop > old)):
            v.append(f"추가 진입의 손절({stop})이 보유 손절({old})보다 넓음")
        for k, n in (("expiry", 10), ("contract_month", 7)):
            if held.get(k) and order.get(k) and str(held[k])[:n] != str(order[k])[:n]:
                v.append(f"보유분과 다른 만기의 추가 진입({k}): 먼저 청산하세요")

    eff, ev = expiry_check(sym, order.get("expiry"), order.get("contract_month"))
    v += ev
    if eff is not None and _bdays(eff, today) <= EXPIRY_BLOCK_DAYS:
        v.append(f"만기(보수적 실효일 {eff}) 까지 {EXPIRY_BLOCK_DAYS}거래일 이내: 신규 진입 금지")

    peak = float(state.get("peak_equity") or equity or 0)
    mdd = (peak - equity) / peak if peak > 0 else 0.0
    if mdd >= MDD_BLOCK:
        v.append(f"MDD {mdd:.1%} ≥ {MDD_BLOCK:.0%}: 신규 진입 차단")

    prev = float(state.get("prev_equity") or equity or 0)
    loss_used = max(prev - equity, 0.0)                    # 오늘 이미 잃은 돈(미실현 포함 근사)
    used_risk = open_risk_usd(futures)
    sugg = max_contracts(equity, px, stop, sym, used_risk, loss_used) if spec and px and stop else 0
    new_loss = 0.0
    margin_after_pct = None
    leverage = None
    if spec and isinstance(qty, int) and qty >= 1 and px > 0 and stop:
        new_loss = qty * abs(px - stop) * spec["mult"] * GAP_FACTOR
        if qty > sugg:
            v.append(f"손절 시 손실 ${new_loss:,.0f}(갭 {GAP_FACTOR}배 가정)가 남은 손실 예산을 넘음: 최대 {sugg}계약")
        margin_after = margin_used_usd(futures) + qty * spec["margin_init"]
        margin_after_pct = margin_after / equity if equity > 0 else 9.99
        if margin_after_pct > MARGIN_BLOCK:
            v.append(f"증거금 사용률 {margin_after_pct:.0%} > {MARGIN_BLOCK:.0%}: 신규 진입 금지")
        new_notional = qty * px * spec["mult"]
        notional = gross_notional_usd(state) + new_notional
        leverage = round(notional / equity, 2) if equity > 0 else None
        if equity > 0 and notional > MAX_FUTURES_LEVERAGE * equity:
            v.append(f"선물 총 명목 레버리지 {notional / equity:.2f}배 > 최대 {MAX_FUTURES_LEVERAGE:g}배: 신규 진입 금지")
        regime = _regime(state, market)
        if regime == "BEAR_CRASH" and spec["class"] == "equity_index" and side == "BUY":
            import common
            cap = common.REGIME_CAPS["BEAR_CRASH"]
            exposure = _stock_risk_usd(state, market) + _net_index_notional_usd(state) + new_notional
            if exposure > cap * equity:
                v.append(f"BEAR_CRASH: 주식 위험노출+지수선물 순명목 ${exposure:,.0f} > 상한 {cap:.0%}"
                         f"(${cap * max(equity, 0):,.0f}): 지수선물 매수 금지")

    return {"verdict": "VETO" if v else "APPROVED", "violations": v, "suggested_max_qty": sugg,
            "stop_loss_usd": round(new_loss, 2), "loss_budget_pct": LOSS_BUDGET,
            "margin_used_after_pct": None if margin_after_pct is None else round(margin_after_pct, 4),
            "leverage_after": leverage, "effective_expiry": None if eff is None else eff.isoformat(),
            "assumptions": "증거금은 가정값, 갭 계수 1.5, 만기는 휴장일 미반영(1영업일 앞당김), 시세는 지연될 수 있음"}


def flatten_needed(futures: list[dict], equity: float) -> bool:
    """증거금 사용률이 80% 를 넘으면 전량 정리 대상."""
    return equity > 0 and margin_used_usd(futures) / equity > MARGIN_FLATTEN
