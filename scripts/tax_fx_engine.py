"""해외주식 양도소득세·환차 '계획용 추정' (한국 거주자, 미국 주식). 신고용이 아니다.

순수 계산만 한다: 주문 없음, 장부 쓰기 없음. 금액은 Decimal.
- 귀속 연도와 lot 처리 순서는 결제일 기준(같은 날은 입력 순서).
- 환율은 호출자가 주는 결제일 환율(USD 1당 KRW)을 그대로 쓴다.
- 수수료는 취득원가·양도가액에서 뺀다. 환전 스프레드는 과세표준에 넣지 않고 따로 보여 준다.
- 손실 이월공제 없음: 연도마다 따로 계산한다.

거래 dict: symbol, side(BUY/SELL), qty, price(USD), fx, settle_date, fee_usd(선택; 없으면 fees.py 요율로 추정).
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_DOWN, Decimal

import fees

LABEL = "계획용 추정치(ESTIMATE) - 세무 신고용 아님"
TAX_RATE = Decimal("0.22")          # 지방소득세 포함
DEDUCTION_KRW = Decimal("2500000")  # 연간 기본공제
DIVIDEND_WITHHOLDING = Decimal("0.15")
METHODS = ("fifo", "average")
_USD = Decimal("0.00000001")
_KRW = Decimal("0.0001")
ZERO = Decimal(0)


def _dec(x, name: str, positive: bool = True) -> Decimal:
    d = Decimal(str(x))
    if not d.is_finite() or d < 0 or (positive and d == 0):
        raise ValueError(f"잘못된 {name}: {x}")
    return d


def _day(x) -> date:
    if isinstance(x, datetime):
        return x.date()
    return x if isinstance(x, date) else date.fromisoformat(x)


def _fee(side: str, qty: Decimal, price: Decimal, rates: dict | None) -> Decimal:
    if rates is not None and not {"commission_rate", "sec_fee_rate", "taf_per_share"} <= set(rates):
        raise ValueError(f"fee_rates 항목 누락: {rates}")
    return Decimal(str(fees.fee(side, float(qty), float(price), rates)))


def capital_gains_tax(net_gain_krw) -> Decimal:
    """연간 순실현손익(KRW)에 대한 세금 추정. 원 미만 버림."""
    taxable = max(ZERO, Decimal(str(net_gain_krw)) - DEDUCTION_KRW)
    return (taxable * TAX_RATE).to_integral_value(rounding=ROUND_DOWN)


def _take(lot: dict, qty: Decimal) -> tuple[Decimal, Decimal]:
    """lot 에서 qty 만큼의 원가를 떼어낸다. 전량이면 남은 원가 전부(잔돈 없음)."""
    if qty == lot["qty"]:
        usd, krw = lot["cost_usd"], lot["cost_krw"]
    else:
        usd = (lot["cost_usd"] * qty / lot["qty"]).quantize(_USD)
        krw = (lot["cost_krw"] * qty / lot["qty"]).quantize(_KRW)
    lot["qty"] -= qty
    lot["cost_usd"] -= usd
    lot["cost_krw"] -= krw
    return usd, krw


def process_trades(trades, method: str = "fifo", fee_rates: dict | None = None, fx_spread=0) -> dict:
    """거래 목록 -> 실현손익(가격효과+환율효과)과 남은 lot."""
    if method not in METHODS:
        raise ValueError(f"method 는 {METHODS} 중 하나: {method}")
    spread = _dec(fx_spread, "fx_spread", positive=False)
    rates = fee_rates if fee_rates is not None else fees.rates()
    lots: dict[str, list] = {}
    realized = []
    for t in sorted(trades, key=lambda t: _day(t["settle_date"])):
        sym, side, day = t["symbol"], t["side"].upper(), _day(t["settle_date"])
        if side not in ("BUY", "SELL"):
            raise ValueError(f"side 는 BUY/SELL: {side}")
        qty, price, fx = _dec(t["qty"], "qty"), _dec(t["price"], "price"), _dec(t["fx"], "fx")
        fee = (_dec(t["fee_usd"], "fee_usd", positive=False) if t.get("fee_usd") is not None
               else _fee(side, qty, price, rates))
        book = lots.setdefault(sym, [])
        if side == "BUY":
            usd = qty * price + fee
            lot = {"qty": qty, "cost_usd": usd, "cost_krw": usd * fx, "settle_date": day}
            if method == "average" and book:
                for k in ("qty", "cost_usd", "cost_krw"):
                    book[0][k] += lot[k]
                book[0]["settle_date"] = day  # 합산 lot 은 마지막 매수일
            else:
                book.append(lot)
            continue
        held = sum((l["qty"] for l in book), ZERO)
        if qty > held:
            raise ValueError(f"초과 매도: {sym} 보유 {held}, 매도 {qty} ({day})")
        left, cost_usd, cost_krw = qty, ZERO, ZERO
        while left > 0:
            q = min(left, book[0]["qty"])
            usd, krw = _take(book[0], q)
            cost_usd, cost_krw, left = cost_usd + usd, cost_krw + krw, left - q
            if book[0]["qty"] == 0:
                book.pop(0)
        proceeds_usd = qty * price - fee
        proceeds_krw = proceeds_usd * fx
        gain = proceeds_krw - cost_krw
        price_effect = (proceeds_usd - cost_usd) * fx
        realized.append({
            "symbol": sym, "qty": qty, "settle_date": day, "year": day.year,
            "proceeds_krw": proceeds_krw, "cost_krw": cost_krw, "gain_krw": gain,
            "price_effect_krw": price_effect, "fx_effect_krw": gain - price_effect,
            "fx_spread_cost_krw": (cost_krw + proceeds_krw) * spread,  # 매수·매도 환전 왕복
        })
    return {"label": LABEL, "method": method, "realized": realized,
            "open_lots": {s: b for s, b in lots.items() if b}}


def annual_summary(result: dict, year: int) -> dict:
    """결제일이 year 인 실현손익 합계와 세금 추정."""
    rows = [r for r in result["realized"] if r["year"] == year]
    total = {k: sum((r[k] for r in rows), ZERO)
             for k in ("gain_krw", "price_effect_krw", "fx_effect_krw", "fx_spread_cost_krw")}
    net = total["gain_krw"]
    return {"label": LABEL, "year": year, "method": result["method"], **total,
            "taxable_krw": max(ZERO, net - DEDUCTION_KRW), "tax_krw": capital_gains_tax(net)}


def dividend_estimate(dividends, year: int) -> dict:
    """배당(gross_usd, fx, settle_date)의 미국 원천징수 15% 추정. 양도손익과 합치지 않는다."""
    gross_usd = gross_krw = ZERO
    for d in dividends:
        if _day(d["settle_date"]).year != year:
            continue
        g, fx = _dec(d["gross_usd"], "gross_usd"), _dec(d["fx"], "fx")
        gross_usd, gross_krw = gross_usd + g, gross_krw + g * fx
    return {"label": LABEL, "year": year, "gross_usd": gross_usd, "gross_krw": gross_krw,
            "withholding_usd": gross_usd * DIVIDEND_WITHHOLDING,
            "withholding_krw": gross_krw * DIVIDEND_WITHHOLDING,
            "net_usd": gross_usd * (1 - DIVIDEND_WITHHOLDING),
            "net_krw": gross_krw * (1 - DIVIDEND_WITHHOLDING)}


def harvest_suggestions(result: dict, year: int, prices: dict, fx, fee_rates: dict | None = None) -> dict:
    """연말 손실 실현 후보. prices 는 현재가(USD), fx 는 예상 결제일 환율. 제안만 하고 주문하지 않는다.

    FIFO 는 앞 lot 부터 팔리므로 '앞에서부터 N개 lot' 중 손실이 가장 큰 묶음을 고른다.
    """
    fx = _dec(fx, "fx")
    rates = fee_rates if fee_rates is not None else fees.rates()
    candidates = []
    for sym, book in result["open_lots"].items():
        if sym not in prices:
            continue
        price = _dec(prices[sym], "price")
        cum, best, n, sold = ZERO, ZERO, 0, []
        for i, lot in enumerate(book, 1):
            pnl = (lot["qty"] * price - _fee("SELL", lot["qty"], price, rates)) * fx - lot["cost_krw"]
            cum += pnl
            sold.append({"settle_date": lot["settle_date"], "qty": lot["qty"], "pnl_krw": pnl})
            if cum < best:
                best, n = cum, i
        if n:
            candidates.append({"symbol": sym, "qty": sum((l["qty"] for l in sold[:n]), ZERO),
                               "lots": sold[:n], "loss_krw": best})
    net = annual_summary(result, year)["gain_krw"]
    before = capital_gains_tax(net)
    picks = []
    for c in sorted(candidates, key=lambda c: c["loss_krw"]):
        saving = capital_gains_tax(net) - capital_gains_tax(net + c["loss_krw"])
        if saving <= 0:
            continue
        net += c["loss_krw"]
        picks.append({**c, "saving_krw": saving})
    return {"label": LABEL, "year": year, "tax_before_krw": before,
            "tax_after_krw": capital_gains_tax(net), "suggestions": picks,
            "notes": "연내 결제되는 마지막 거래일을 확인할 것. 수수료·스프레드·재매수 가격 변동이 절세액보다 클 수 있다."}
