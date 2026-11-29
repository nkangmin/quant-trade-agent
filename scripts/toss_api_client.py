"""토스증권 Open API REST 클라이언트.

- OAuth2 client_credentials (POST /oauth2/token, form-urlencoded), 24h 토큰을 data/.token_cache.json 에 캐시
  (클라이언트당 유효 토큰은 1개 — 재발급하면 이전 토큰이 무효화되므로 캐시가 중요)
- GET /api/v1/accounts 의 정수 accountSeq 를 X-Tossinvest-Account 헤더에 자동 주입
- 숫자는 문자열로 오므로 Decimal/float 로 안전 변환
- 호출 간 1.1초 쿨다운, 403(허용 IP 미등록) 시 안내 메시지
엔드포인트는 공식 OpenAPI 스펙(openapi.tossinvest.com) 기준이며, 응답은 `result` 래퍼 아래에 온다.
"""
from __future__ import annotations

import os
import sys
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA, load_env, load_json, save_json  # noqa: E402

TOKEN_CACHE = DATA / ".token_cache.json"
COOLDOWN = 1.1
TOKEN_SAFETY_MARGIN = 300  # 만료 5분 전 갱신


class TossApiError(RuntimeError):
    def __init__(self, status: int, message: str, body=None):
        super().__init__(f"[HTTP {status}] {message}")
        self.status = status
        self.body = body


def parse_decimal(v, default: Decimal = Decimal("0")) -> Decimal:
    """'142.50', '1,000', None -> Decimal."""
    if v is None or v == "":
        return default
    try:
        return Decimal(str(v).replace(",", ""))
    except InvalidOperation:
        return default


class TossClient:
    def __init__(self, client_id=None, client_secret=None, base_url=None,
                 session=None, cache_path: Path = TOKEN_CACHE, sleep=time.sleep, clock=time.time, cooldown: float = COOLDOWN):
        load_env()
        self.client_id = client_id or os.getenv("TOSS_CLIENT_ID", "")
        self.client_secret = client_secret or os.getenv("TOSS_CLIENT_SECRET", "")
        self.base_url = (base_url or os.getenv("TOSS_API_BASE_URL") or "https://openapi.tossinvest.com").rstrip("/")
        self.session = session or requests.Session()
        self.cache_path = Path(cache_path)
        self._sleep = sleep
        self.cooldown = cooldown
        self._clock = clock
        self._last_call = 0.0
        self._token: str | None = None
        self.account_seq: int | None = None

    # ---------- 내부 ----------
    def _throttle(self):
        wait = self.cooldown - (self._clock() - self._last_call)
        if wait > 0:
            self._sleep(wait)
        self._last_call = self._clock()

    def _raise_for(self, resp):
        if resp.status_code < 400:
            return
        try:
            body = resp.json()
        except Exception:
            body = resp.text
        if resp.status_code == 403:
            raise TossApiError(403, "접근 거부: 토스증권 WTS(설정 > Open API)에 이 PC의 공인 IP를 '허용 IP'로 등록했는지 확인하세요.", body)
        if resp.status_code == 429:
            raise TossApiError(429, "호출 한도 초과(Rate Limit). 잠시 후 재시도하세요.", body)
        if resp.status_code == 401:
            raise TossApiError(401, "인증 실패: client_id/client_secret 또는 토큰을 확인하세요.", body)
        raise TossApiError(resp.status_code, "요청 실패", body)

    # ---------- 인증 ----------
    def _read_cache(self):
        c = load_json(self.cache_path, {})
        if c.get("access_token") and c.get("client_id") == self.client_id \
                and c.get("expires_at", 0) - TOKEN_SAFETY_MARGIN > self._clock():
            return c["access_token"]
        return None

    def get_token(self, force: bool = False) -> str:
        if not force:
            if self._token:
                return self._token
            cached = self._read_cache()
            if cached:
                self._token = cached
                return cached
        if not self.client_id or not self.client_secret:
            raise TossApiError(401, "TOSS_CLIENT_ID / TOSS_CLIENT_SECRET 이 .env 에 없습니다.")
        self._throttle()
        resp = self.session.post(
            f"{self.base_url}/oauth2/token",
            data={"grant_type": "client_credentials", "client_id": self.client_id, "client_secret": self.client_secret},
            timeout=15,
        )
        self._raise_for(resp)
        j = resp.json()
        token = j["access_token"]
        expires_in = int(j.get("expires_in", 86400))
        save_json(self.cache_path, {"access_token": token, "client_id": self.client_id,
                                    "expires_at": self._clock() + expires_in})
        try:
            os.chmod(self.cache_path, 0o600)
        except OSError:
            pass
        self._token = token
        return token

    # ---------- 공통 요청 ----------
    def request(self, method: str, path: str, *, params=None, json_body=None, account: bool = False):
        headers = {"Authorization": f"Bearer {self.get_token()}"}
        if account:
            headers["X-Tossinvest-Account"] = str(self.ensure_account_seq())
        self._throttle()
        resp = self.session.request(method, f"{self.base_url}{path}", params=params,
                                    json=json_body, headers=headers, timeout=15)
        if resp.status_code == 401 and not getattr(self, "_retrying", False):
            self._retrying = True
            try:
                self.get_token(force=True)
                return self.request(method, path, params=params, json_body=json_body, account=account)
            finally:
                self._retrying = False
        self._raise_for(resp)
        j = resp.json() if resp.content else {}
        return j.get("result", j) if isinstance(j, dict) else j

    # ---------- 계좌 ----------
    def ensure_account_seq(self) -> int:
        if self.account_seq is None:
            accounts = self.request("GET", "/api/v1/accounts", account=False)
            brokerage = [a for a in accounts if a.get("accountType", "BROKERAGE") == "BROKERAGE"]
            if not brokerage:
                raise TossApiError(404, "종합매매(BROKERAGE) 계좌가 없습니다.")
            self.account_seq = int(brokerage[0]["accountSeq"])
        return self.account_seq

    def get_usd_buying_power(self) -> Decimal:
        r = self.request("GET", "/api/v1/buying-power", params={"currency": "USD"}, account=True)
        return parse_decimal(r.get("cashBuyingPower"))

    def get_holdings(self) -> list[dict]:
        r = self.request("GET", "/api/v1/holdings", account=True)
        items = r.get("items", []) if isinstance(r, dict) else r
        out = []
        for it in items:
            if it.get("marketCountry", "US") != "US":
                continue
            pl = it.get("profitLoss") or {}
            mv = it.get("marketValue") or {}
            out.append({
                "symbol": it.get("symbol"),
                "name": it.get("name"),
                "quantity": parse_decimal(it.get("quantity")),
                "avg_price": parse_decimal(it.get("averagePurchasePrice")),
                "last_price": parse_decimal(it.get("lastPrice")),
                "market_value": parse_decimal(mv.get("amount")),
                "pnl": parse_decimal(pl.get("amount")),
                "pnl_rate": parse_decimal(pl.get("rate")),  # 소수비율 (0.1077 = 10.77%)
            })
        return out

    # ---------- 시세 ----------
    def get_prices(self, symbols: list[str]) -> dict[str, Decimal]:
        r = self.request("GET", "/api/v1/prices", params={"symbols": ",".join(symbols)})
        return {x["symbol"]: parse_decimal(x.get("lastPrice")) for x in r}

    def get_best_quotes(self, symbol: str) -> tuple[Decimal, Decimal]:
        """(최우선 매수호가, 최우선 매도호가)"""
        r = self.request("GET", "/api/v1/orderbook", params={"symbol": symbol})
        bid = parse_decimal(r["bids"][0]["price"]) if r.get("bids") else Decimal("0")
        ask = parse_decimal(r["asks"][0]["price"]) if r.get("asks") else Decimal("0")
        return bid, ask

    # ---------- 주문 ----------
    def place_order(self, symbol: str, side: str, quantity, order_type: str = "LIMIT",
                    price=None, client_order_id: str | None = None) -> dict:
        body = {"symbol": symbol, "side": side.upper(), "orderType": order_type.upper(),
                "timeInForce": "DAY", "quantity": str(quantity)}
        if order_type.upper() == "LIMIT":
            if price is None:
                raise ValueError("LIMIT 주문에는 price 가 필요합니다.")
            body["price"] = str(price)
        if client_order_id:
            body["clientOrderId"] = client_order_id[:36]
        return self.request("POST", "/api/v1/orders", json_body=body, account=True)

    def get_order(self, order_id: str) -> dict:
        return self.request("GET", f"/api/v1/orders/{order_id}", account=True)

    def cancel_order(self, order_id: str) -> dict:
        return self.request("POST", f"/api/v1/orders/{order_id}/cancel", json_body={}, account=True)

    def modify_order(self, order_id: str, price) -> dict:
        # 미국주식 정정은 quantity 전달 불가, orderType 필수
        return self.request("POST", f"/api/v1/orders/{order_id}/modify",
                            json_body={"orderType": "LIMIT", "price": str(price)}, account=True)


if __name__ == "__main__":
    c = TossClient()
    print("accountSeq:", c.ensure_account_seq())
    print("USD buying power:", c.get_usd_buying_power())
