"""실전(--live) 안전장치: 투입금 상한, 주문당 한도, 일일 주문 수, 일일 손실 한도, 미국 장 운영시간 검사, 알림."""
from __future__ import annotations

import hashlib
import math
import os
import sys
from dataclasses import dataclass
from datetime import datetime, date
from pathlib import Path

import risk_policy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA, equity, load_json, save_json  # noqa: E402

try:
    from zoneinfo import ZoneInfo
    NY = ZoneInfo("America/New_York")
except Exception:  # tzdata 없음 → 장 시간 판정 불가(차단 쪽으로 처리)
    NY = None

# NYSE 휴장일/조기마감 (연 1회 갱신 필요). 표에 없는 연도는 안전하게 '판정 불가 → 차단'.
NYSE_HOLIDAYS = {
    2026: {"2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
           "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25"},
    2027: {"2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
           "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"},
}
NYSE_EARLY_CLOSE = {2026: {"2026-11-27", "2026-12-24"},
                    2027: {"2027-11-26"}}  # 13:00 ET 마감 (nyse.com/markets/hours-calendars 2026-12-24 확인)


@dataclass
class LiveLimits:
    capital: float          # LIVE_MAX_CAPITAL_USD: 봇이 운용할 수 있는 최대 금액 (0 이면 실전 차단)
    max_order_usd: float    # LIVE_MAX_ORDER_USD: 주문 1건 최대 금액 (기본: 투입금의 25%)
    max_orders_per_day: int # LIVE_MAX_ORDERS_PER_DAY
    daily_loss_pct: float   # LIVE_DAILY_LOSS_LIMIT_PCT: 하루 손실이 이 % 를 넘으면 신규 매수 차단

    @classmethod
    def from_env(cls, mode: str | None = None) -> "LiveLimits":
        """.env 값은 '상한'이다. 모드 기본값은 .env 보다 느슨해질 수 없다 (min 적용). .env 에 값이 없으면 모드 기본값."""
        def f(name, default):
            try:
                v = float(os.getenv(name, default))
                return v if math.isfinite(v) else float(default)     # "nan"·"inf" 는 한도를 무력화한다
            except ValueError:
                return float(default)

        def env_set(name):
            return bool(os.getenv(name, "").strip())
        cap = f("LIVE_MAX_CAPITAL_USD", 0)
        orders, loss = 12, 3.0
        if mode:
            import modes
            mc = modes.MODES[mode]
            m_orders, m_loss = mc["max_orders_per_day"], mc["daily_loss_pct"]
            orders = int(min(f("LIVE_MAX_ORDERS_PER_DAY", m_orders), m_orders)) if env_set("LIVE_MAX_ORDERS_PER_DAY") else m_orders
            loss = min(f("LIVE_DAILY_LOSS_LIMIT_PCT", m_loss), m_loss) if env_set("LIVE_DAILY_LOSS_LIMIT_PCT") else m_loss
        else:
            orders, loss = int(f("LIVE_MAX_ORDERS_PER_DAY", 12)), f("LIVE_DAILY_LOSS_LIMIT_PCT", 3.0)
        return cls(capital=cap, max_order_usd=f("LIVE_MAX_ORDER_USD", cap * 0.25),
                   max_orders_per_day=orders, daily_loss_pct=loss)


# ---------------------------------------------------------------- 자동 집행(무장) 게이트
ARMED_FILE = DATA / "live_armed.json"


def live_autonomy_status(mode: str, now: datetime | None = None, path: Path | None = None) -> tuple[bool, str]:
    """`execute_order.py --live --auto` 를 허용하는 조건. 사람이 두 번 의도를 밝혀야 열린다:
    (1) .env 에 LIVE_AUTONOMOUS=True  (2) 오늘 `arm_live.py` 로 사용자가 승인(무장). 무장은 당일 장 마감 후 자동 만료."""
    if os.getenv("LIVE_AUTONOMOUS", "").strip().lower() not in ("true", "1", "yes"):
        return False, "LIVE_AUTONOMOUS 가 .env 에 True 로 설정되어 있지 않습니다 (자동 집행 꺼짐)"
    if NY is None:
        return False, "시간대 데이터(tzdata) 없음"
    now = (now or datetime.now(NY)).astimezone(NY)
    armed = load_json(path or ARMED_FILE, {}) or {}
    if not armed:
        return False, "오늘 무장(arm)되지 않았습니다. arm_live.py 승인이 필요합니다"
    if armed.get("date") != now.date().isoformat():
        return False, f"무장 날짜가 오늘이 아닙니다 ({armed.get('date')})"
    if armed.get("mode") != mode:
        return False, f"무장된 모드({armed.get('mode')})와 현재 모드({mode})가 다릅니다"
    try:
        if now > datetime.fromisoformat(armed["expires_at"]):
            return False, "무장이 만료되었습니다"
    except (KeyError, ValueError):
        return False, "무장 정보가 손상되었습니다"
    return True, "ok"


def arm(mode: str, capital: float, now: datetime | None = None, path: Path | None = None) -> dict:
    """당일 17:00 ET 까지 유효한 무장 기록을 쓴다."""
    if NY is None:
        raise RuntimeError("tzdata 가 없어 무장할 수 없습니다")
    now = (now or datetime.now(NY)).astimezone(NY)
    rec = {"date": now.date().isoformat(), "mode": mode, "capital": capital,
           "armed_at": now.isoformat(timespec="seconds"),
           "expires_at": now.replace(hour=17, minute=0, second=0, microsecond=0).isoformat()}
    save_json(path or ARMED_FILE, rec)
    return rec


def disarm(path: Path | None = None) -> None:
    save_json(path or ARMED_FILE, {})


def apply_capital_cap(cash: float, positions_value: float, cap: float) -> float:
    """계좌 현금 중 봇이 쓸 수 있는 금액 = min(실제 현금, 투입금 상한 - 현재 보유 평가액)."""
    return max(0.0, min(cash, cap - positions_value))


def market_open_local(now: datetime | None = None) -> tuple[bool, str]:
    """미국 정규장(9:30~16:00 ET, 조기마감일 13:00) 여부. 휴장일 표에 없는 연도는 차단."""
    if NY is None:
        return False, "시간대 데이터(tzdata) 없음"
    now = (now or datetime.now(NY)).astimezone(NY)
    holidays = NYSE_HOLIDAYS.get(now.year)
    if holidays is None:
        return False, f"{now.year}년 휴장일 표가 없습니다(safety.py 갱신 필요)"
    d = now.date().isoformat()
    if now.weekday() >= 5 or d in holidays:
        return False, f"휴장일({d})"
    close_h = 13 if d in NYSE_EARLY_CLOSE.get(now.year, set()) else 16
    t = now.hour * 60 + now.minute
    if not (9 * 60 + 30 <= t < close_h * 60):
        return False, f"정규장 시간 아님(뉴욕 {now:%H:%M})"
    return True, "정규장"


def market_open_toss(client, now: datetime | None = None):
    """토스 /market-calendar/US 로 확인. 응답 해석에 실패하면 None (→ 로컬 표로 대체)."""
    try:
        r = client.request("GET", "/api/v1/market-calendar/US")
        reg = (r.get("today") or {}).get("regularMarket")
        if reg is None:
            return False, "토스 캘린더: 오늘은 휴장"
        start = datetime.fromisoformat(reg["startTime"])
        end = datetime.fromisoformat(reg["endTime"])
        cur = (now or datetime.now(start.tzinfo)).astimezone(start.tzinfo)
        return (start <= cur < end), f"토스 캘린더 정규장 {start:%H:%M}~{end:%H:%M} (KST)"
    except Exception:
        return None


def market_open(client=None, now: datetime | None = None) -> tuple[bool, str]:
    """두 방법이 모두 '열림'이라고 할 때만 열림으로 본다(보수적)."""
    local = market_open_local(now)
    toss = market_open_toss(client, now) if client is not None and hasattr(client, "request") else None
    if toss is not None and not toss[0]:
        return toss
    return local


def check_live_guard(orders: list[dict], state: dict, limits: LiveLimits) -> list[str]:
    v: list[str] = []
    for o in orders:
        notional = float(o.get("qty", 0)) * float(o.get("limit_price") or 0)
        if limits.max_order_usd and notional > limits.max_order_usd + 1e-9:
            v.append(f"{o.get('ticker')}: 주문금액 ${notional:,.2f} > 주문당 한도 ${limits.max_order_usd:,.2f}")
    done = int(state.get("live_orders_today", 0))
    if done + len(orders) > limits.max_orders_per_day:
        v.append(f"일일 주문 수 한도 초과 ({done}+{len(orders)} > {limits.max_orders_per_day})")
    if any(o.get("side", "").upper() == "BUY" for o in orders):
        start = float(state.get("prev_equity") or 0)
        eq = equity(state)
        cap = min(limits.daily_loss_pct, risk_policy.CIRCUIT_BREAKER * 100)      # 차단기 선(-2.5%)부터는 실전도 신규 매수 금지
        if not (0 < start < float("inf") and 0 <= eq < float("inf")):
            v.append("일일 손실을 계산할 수 없음(전일 자산·평가액 이상): 신규 매수 차단")
        elif eq <= start * (1 - cap / 100):
            v.append(f"일일 손실 {((eq / start) - 1) * 100:.2f}% — 한도 -{cap:g}% 초과, 신규 매수 차단")
    return v


def make_client_order_id(order: dict, today: date | None = None) -> str:
    """같은 날 같은 주문의 중복 전송을 서버가 막도록 하는 멱등 키 (36자 이하)."""
    today = today or datetime.now(NY).date()      # 미국 거래일 기준: 한국 자정에 키가 바뀌지 않는다
    raw = f"{order['ticker']}|{order['side']}|{order['qty']}|{order.get('limit_price')}|{today}"
    return f"{today:%Y%m%d}-{order['ticker']}-{order['side'][0].upper()}-{hashlib.sha1(raw.encode()).hexdigest()[:10]}"


def notify(text: str) -> None:
    """텔레그램 알림. 실패해도 매매 로직을 막지 않는다."""
    try:
        from send_telegram import send_telegram
        send_telegram(text)
    except Exception as e:
        print(f"[notify 실패] {e}", file=sys.stderr)
