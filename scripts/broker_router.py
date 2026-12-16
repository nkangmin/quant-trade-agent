"""브로커 라우터: 자산군별로 어느 브로커 어댑터가 맡을지 정한다. 이 모듈은 직접 주문을 보내지 않는다.

- 주식·ETF → 토스(EquityBrokerAdapter). 실제 전송은 기존 경로(18 risk_calculator validate → 19 execute_order.py)만 한다.
- CME 선물 → FuturesBrokerAdapter. 토스는 선물을 지원하지 않으므로 선물이 토스에 닿으면 BrokerUnsupportedAssetError.
  backend "paper" 는 futures_book 가상 체결(validate_futures 승인 뒤에만). "kis"·"ibkr" 는 거부만 하는 스텁이다.
- translate_future_to_toss_etf_proxy 는 선물 주문을 ETF 대체 '제안'으로 바꿀 뿐 보내지 않는다(검증은 risk_calculator).
"""
from __future__ import annotations

import math
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import futures_risk as fr  # noqa: E402

ASSET_EQUITY = "US_EQUITY"
ASSET_ETF = "US_ETF"
ASSET_FUTURE = "CME_FUTURE"
_EQUITY_ALIASES = {"US_EQUITY": ASSET_EQUITY, "EQUITY": ASSET_EQUITY, "STOCK": ASSET_EQUITY,
                   "US_ETF": ASSET_ETF, "ETF": ASSET_ETF}
_FUTURE_ALIASES = {"CME_FUTURE", "FUTURE", "FUTURES", "FUT"}
_FUTURE_FIELDS = ("expiry", "contract_month", "multiplier")
# 월물 코드 형식: 상품 + 월 문자 + 연도 1~2자리 (예: MNQH27, ESZ6)
_CODE = re.compile(r"^([A-Z0-9]{1,4}?)([FGHJKMNQUVXZ])(\d{1,2})$")
FUTURES_BACKENDS = ("paper", "kis", "ibkr")


class BrokerUnsupportedAssetError(ValueError):
    """이 브로커(또는 어떤 브로커도)가 다룰 수 없는 자산 주문."""


def future_root(symbol: str) -> str | None:
    """'MNQ', 'MNQ=F', 'MNQH27' → 'MNQ'. 선물이 아니면 None."""
    s = str(symbol or "").upper().strip()
    if s.endswith("=F"):
        s = s[:-2]
    if s in fr.CONTRACTS:
        return s
    m = _CODE.match(s)
    if m and m.group(1) in fr.CONTRACTS:
        return m.group(1)
    return None


def asset_class_of(order: dict) -> str:
    """주문의 자산군. 명시값이 우선이지만, 주식으로 적고 선물 필드(만기·계약월·승수)가 있으면 모호하므로 거부한다.
    자산군이 없고 기호가 선물 상품(ES, CL 등)이면 선물로 본다 — 같은 기호의 주식(예: CL 콜게이트)은
    asset_class="US_EQUITY" 를 적어야 한다(보수적)."""
    raw = str(order.get("asset_class") or "").upper().strip()
    sym = order.get("symbol") or order.get("ticker")
    has_fut_fields = any(order.get(k) for k in _FUTURE_FIELDS)
    if raw in _FUTURE_ALIASES:
        return ASSET_FUTURE
    if raw in _EQUITY_ALIASES:
        s = str(sym or "").upper().strip()
        if has_fut_fields or "=" in s or future_root(s) not in (None, s):   # 'ES=F'·'MNQH27' 는 주식 표시가 있어도 거부
            raise BrokerUnsupportedAssetError(f"{sym}: 주식으로 표시됐지만 선물 필드가 있음(모호한 주문 거부)")
        return _EQUITY_ALIASES[raw]
    if raw:
        raise BrokerUnsupportedAssetError(f"{sym}: 지원하지 않는 자산군 {raw}")
    if future_root(sym) or has_fut_fields or str(sym or "").upper().endswith("=F"):
        return ASSET_FUTURE
    return ASSET_EQUITY


def _is_paper() -> bool:
    try:
        import common
        return common.is_paper()
    except Exception:        # 확인할 수 없으면 실전으로 보고 거부한다
        return False


class EquityBrokerAdapter:
    """토스(주식·ETF). 주문을 보내지 않고, 토스로 가도 되는 주문인지 확인만 한다."""
    name = "toss"
    supports = (ASSET_EQUITY, ASSET_ETF)

    def accept(self, order: dict) -> dict:
        """토스로 가도 되면 라우팅 정보를 돌려주고, 선물·기타 자산이면 BrokerUnsupportedAssetError."""
        ac = asset_class_of(order)
        sym = order.get("ticker") or order.get("symbol")
        if ac == ASSET_FUTURE:
            raise BrokerUnsupportedAssetError(f"{sym}: CME 선물은 토스에서 거래할 수 없음(토스 클라이언트로 보내지 않음)")
        if ac not in self.supports:
            raise BrokerUnsupportedAssetError(f"{sym}: 토스 미지원 자산 {ac}")
        return {"broker": self.name, "asset_class": ac, "ticker": sym, "sent": False,
                "path": "18 risk_calculator validate → APPROVED 일 때만 19 execute_order.py"}

    def status(self) -> dict:
        return {"broker": self.name, "asset_classes": list(self.supports), "paper": _is_paper(),
                "futures_supported": False}


class FuturesBrokerAdapter:
    """CME 선물. paper 는 futures_book 가상 체결(검증 승인 뒤에만). kis·ibkr 는 아직 거부만 하는 스텁."""
    supports = (ASSET_FUTURE,)

    def __init__(self, backend: str = "paper"):
        if backend not in FUTURES_BACKENDS:
            raise BrokerUnsupportedAssetError(f"선물 브로커 {backend} 없음(가능: {', '.join(FUTURES_BACKENDS)})")
        self.backend = backend
        self.name = backend

    def accept(self, order: dict) -> dict:
        ac = asset_class_of(order)
        sym = order.get("symbol") or order.get("ticker")
        root = future_root(sym)
        if ac != ASSET_FUTURE:
            raise BrokerUnsupportedAssetError(f"{sym}: 선물 어댑터는 {ac} 를 다루지 않음")
        if not root:
            raise BrokerUnsupportedAssetError(f"{sym}: 지원하지 않는 선물(지원: {', '.join(fr.CONTRACTS)})")
        return {"broker": self.name, "asset_class": ac, "symbol": root, "sent": False}

    def submit(self, state: dict, order: dict, today: date | None = None, market: dict | None = None) -> dict:
        """모의 장부에만 체결한다. 실전 모드·스텁 브로커는 아무것도 부르지 않고 거부한다.
        market(market_meta)을 넘기면 국면 검사(BEAR_CRASH)에 쓴다 — futures_book.load_market() 참고."""
        info = self.accept(order)
        if not _is_paper():
            return {"status": "REJECTED", "verdict": "VETO", "log": ["실전 모드에서는 선물 주문을 내지 않음(모의 전용)"]}
        if self.backend != "paper":
            return {"status": "REJECTED", "verdict": "VETO",
                    "log": [f"{self.backend} 선물 어댑터는 스텁: 주문 거부(설계 docs/FUTURES_BROKER_ADAPTER.md, 미구현)"]}
        import futures_book
        return futures_book.open_position(state, {**order, "symbol": info["symbol"]}, today, market)

    def status(self) -> dict:
        return {"broker": self.name, "asset_classes": list(self.supports), "paper_only": True,
                "can_send": self.backend == "paper" and _is_paper(), "stub": self.backend != "paper",
                "contracts": list(fr.CONTRACTS)}


def route(order: dict, futures_backend: str = "paper"):
    """주문에 맞는 어댑터를 돌려준다(보내지 않음). 선물은 절대 토스 어댑터로 가지 않는다."""
    ac = asset_class_of(order)
    want = str(order.get("broker") or "").lower()
    if ac == ASSET_FUTURE:
        if want == "toss":
            raise BrokerUnsupportedAssetError(f"{order.get('symbol') or order.get('ticker')}: CME 선물은 토스로 보낼 수 없음")
        ad = FuturesBrokerAdapter(want or futures_backend)       # 모르는 브로커면 생성자에서 거부
    else:
        if want and want != "toss":
            raise BrokerUnsupportedAssetError(f"{ac} 는 토스만 지원(요청 브로커 {want})")
        ad = EquityBrokerAdapter()
    ad.accept(order)
    return ad


def translate_future_to_toss_etf_proxy(order: dict, etf_price: float) -> dict:
    """선물 매수 주문을 같은 명목 금액의 ETF 매수 '제안'으로 바꾼다. 보내지 않으며 파일도 쓰지 않는다.
    반환값은 risk_calculator validate 형식({"orders":[...]})이고 반드시 18 검증을 거쳐야 한다.
    손절·목표는 선물 가격 대비 비율을 ETF 가격에 그대로 옮긴다(추적 오차·듀레이션 차이는 근사)."""
    sym = order.get("symbol") or order.get("ticker")
    root = future_root(sym)
    if asset_class_of(order) != ASSET_FUTURE or not root:
        raise BrokerUnsupportedAssetError(f"{sym}: ETF 대체는 지원 선물만 가능")
    if str(order.get("side", "")).upper() != "BUY":
        raise BrokerUnsupportedAssetError(f"{sym}: ETF 대체는 매수만 가능(토스 공매도 없음)")
    qty = order.get("qty")
    px = float(order.get("limit_price") or 0)
    stop = float(order.get("stop_loss") or 0)
    target = float(order.get("target") or 0)
    etf_price = float(etf_price or 0)
    if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1:
        raise ValueError("계약 수는 1 이상의 정수여야 함")
    if px <= 0 or etf_price <= 0:
        raise ValueError("선물 지정가와 ETF 가격이 필요함")
    if not 0 < stop < px:
        raise ValueError("매수 손절가는 0 보다 크고 진입가보다 낮아야 함")
    spec = fr.CONTRACTS[root]
    notional = qty * px * spec["mult"]
    shares = math.floor(notional / etf_price)
    if shares < 1:
        raise ValueError(f"명목 ${notional:,.0f} 로는 {spec['etf_proxy']} 1주도 살 수 없음")
    o = {"ticker": spec["etf_proxy"], "side": "BUY", "qty": shares, "limit_price": round(etf_price, 2),
         "stop_loss": round(etf_price * stop / px, 2), "asset_class": ASSET_ETF, "proxy_of": root,
         "rationale": f"{root} {qty}계약 명목 ${notional:,.0f} 의 ETF 대체(근사)"[:150]}
    if target > px:
        o["target"] = round(etf_price * target / px, 2)
    return {"orders": [o], "requires_validation": True, "validated": False, "sent": False,
            "source_future": {"symbol": root, "qty": qty, "limit_price": px, "notional_usd": round(notional, 2)}}


def status(futures_backend: str = "paper") -> dict:
    return {"equities": EquityBrokerAdapter().status(), "futures": FuturesBrokerAdapter(futures_backend).status()}
