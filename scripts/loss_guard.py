"""손실을 줄이는 추가 매수 차단 규칙 (결정론 코드). 매도는 막지 않는다.

1. 오늘 손실을 보고 판 종목은 오늘 다시 사지 않는다 (만회 매매 방지).
2. 오늘 손실 매도가 3번 이어지면 오늘은 새로 사지 않는다.
3. 최근 60거래일 수익률이 QQQ 보다 약한 개별 종목은 사지 않는다.
   (backtest_rules.py: 장기는 앞·뒤 기간 모두 개선, 스윙은 손실 폭 감소. 스윙은 그래도 평균이 마이너스였다.)
4. 이미 보유한 종목 2개 이상과 거의 같이 움직이는(상관 0.8 이상) 종목은 더 사지 않는다 (쏠림 방지, 백테스트 대상 아님).
자료가 없으면 3·4 는 판단하지 않는다.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import engine_context  # noqa: E402
import free_data  # noqa: E402
import modes  # noqa: E402
import risk_policy  # noqa: E402
import trade_journal  # noqa: E402
from common import load_json  # noqa: E402
from safety import NY  # noqa: E402

MAX_LOSS_STREAK = 3
LOOKBACK = 60
CORR_LIMIT, CORR_PEERS = 0.8, 2
RS_MODES = ("scalp",)          # 단일 규칙 (modes.MODE)


def today_rows(rows: list[dict] | None = None) -> list[dict]:
    rows = trade_journal.load(trade_journal.trade_date()) if rows is None else rows
    book = "모의" if common.is_paper() else "실전"
    return [r for r in rows if r.get("status", "체결") == "체결" and r.get("book", book) == book]


def lost_today(rows: list[dict]) -> set[str]:
    return {str(r.get("ticker")) for r in rows if r.get("side") == "SELL" and (r.get("realized_pnl") or 0) < 0}


def loss_streak(rows: list[dict]) -> int:
    n = 0
    for r in reversed([r for r in rows if r.get("side") == "SELL" and r.get("realized_pnl") is not None]):
        if r["realized_pnl"] >= 0:
            break
        n += 1
    return n


def closes(symbol: str, chart_dir: Path | None = None) -> dict:
    j = load_json((chart_dir or common.DATA / "charts") / f"{symbol}.json", {}) or {}
    return {r[0]: float(r[4]) for r in j.get("daily", [])[-(LOOKBACK + 1):] if len(r) > 4 and r[4]}


def ret(series: dict) -> float | None:
    v = [series[k] for k in sorted(series)]
    return v[-1] / v[0] - 1 if len(v) > LOOKBACK // 2 and v[0] > 0 else None


def correlation(a: dict, b: dict) -> float | None:
    days = sorted(set(a) & set(b))
    if len(days) <= LOOKBACK // 2:
        return None
    x, y = (np.diff(np.log([s[d] for d in days])) for s in (a, b))
    return float(np.corrcoef(x, y)[0, 1]) if x.std() and y.std() else None


def is_stock(t: str) -> bool:
    return modes.is_risk_asset(t) and t not in modes.INDEX_ETFS and t not in modes.LEVERAGED and t != "QQQ"


def size_violations(orders: list[dict], state: dict, data: Path | None = None) -> list[str]:
    """변동성이 큰 종목은 작게: 사고 난 뒤의 종목 비중이 5% ÷ 연변동성(Yang-Zhang) 을 넘으면 거부 (Moreira·Muir 의 변동성 관리)."""
    equity = risk_policy.equity_of(state.get("cash_usd", 0), state.get("positions") or {}, state.get("last_prices") or {})
    out = []
    for o in orders:
        if str(o.get("side", "")).upper() != "BUY" or equity <= 0:
            continue
        t = str(o.get("ticker", ""))
        if not modes.is_risk_asset(t) or t in modes.INDEX_ETFS:
            continue
        cap = engine_context.weight_cap(t, data)
        if cap is None:
            continue
        held = float((state.get("positions") or {}).get(t, {}).get("qty", 0))
        value = (held + float(o.get("qty") or 0)) * float(o.get("limit_price") or 0)
        if value > equity * cap * 1.001:
            out.append(f"{t}: 변동성이 커서 비중 {value / equity:.0%} > 상한 {cap:.0%} (연변동성 반비례), 수량을 줄이세요")
    return out


# ---------------------------------------------------------------- 계좌 전체의 꼬리 위험
CVAR_LEVEL, CVAR_LIMIT, CVAR_DAYS = 0.95, 0.03, 250


def portfolio_cvar(values: dict[str, float], data: Path | None = None, days: int = CVAR_DAYS) -> float | None:
    """보유 금액으로 본 과거 하루 손익에서 나쁜 5% 날의 평균 손실(달러). Rockafellar·Uryasev 의 CVaR(기대부족액)."""
    series = {}
    for t in values:
        d = engine_context.daily(t, data)
        if d is None or len(d) < 60:
            continue
        series[t] = dict(zip(d["t"].tail(days + 1), d["close"].tail(days + 1)))
    if not series:
        return None
    stamps = sorted(set.intersection(*(set(s) for s in series.values())))
    if len(stamps) < 60:
        return None
    pnl = sum(values[t] * (np.diff([series[t][x] for x in stamps]) / np.array([series[t][x] for x in stamps[:-1]])) for t in series)
    worst = np.sort(pnl)[: max(int(len(pnl) * (1 - CVAR_LEVEL)), 1)]
    return float(max(-worst.mean(), 0.0))


def tail_violations(orders: list[dict], state: dict, data: Path | None = None) -> list[str]:
    """사고 난 뒤 계좌의 나쁜 날 평균 손실이 자산의 3% 를 넘으면 매수 거부 (하루 손실 3% 목표)."""
    buys = [o for o in orders if str(o.get("side", "")).upper() == "BUY"]
    equity = risk_policy.equity_of(state.get("cash_usd", 0), state.get("positions") or {}, state.get("last_prices") or {})
    if not buys or equity <= 0:
        return []
    prices = state.get("last_prices") or {}
    values = {t: float(p.get("qty", 0)) * float(prices.get(t) or p.get("avg_price") or 0) for t, p in (state.get("positions") or {}).items()}
    for o in buys:
        t = str(o.get("ticker", ""))
        values[t] = values.get(t, 0.0) + float(o.get("qty") or 0) * float(o.get("limit_price") or 0)
    loss = portfolio_cvar({t: v for t, v in values.items() if modes.is_risk_asset(t)}, data)
    if loss is not None and loss > equity * CVAR_LIMIT:
        return [f"나쁜 날(하위 5%) 평균 손실이 자산의 {loss / equity:.1%} > {CVAR_LIMIT:.0%}: 수량을 줄이세요"]
    return []


def violations(orders: list[dict], state: dict, mode: str, rows: list[dict] | None = None, chart_dir: Path | None = None) -> list[str]:
    buys = [str(o.get("ticker", "")) for o in orders if str(o.get("side", "")).upper() == "BUY"]
    if not buys:
        return []
    done = today_rows(rows)
    data = chart_dir.parent if chart_dir else None
    out = size_violations(orders, state, data) + tail_violations(orders, state, data)
    out += [f"{t}: 거래정지 중인 종목입니다" for t in buys if free_data.halted(t)]
    streak = loss_streak(done)
    if streak >= MAX_LOSS_STREAK:
        out.append(f"손실 매도 {streak}번 연속: 오늘은 신규 매수 금지")
    lost = lost_today(done)
    bench = closes("QQQ", chart_dir)
    held = [h for h in (state.get("positions") or {}) if is_stock(h)]
    for t in buys:
        if t in lost:
            out.append(f"{t}: 오늘 손실을 보고 판 종목은 다시 사지 않습니다")
        if not is_stock(t):
            continue
        series = closes(t, chart_dir)
        mine, market = ret(series), ret(bench)
        if modes.normalize(mode) in RS_MODES and mine is not None and market is not None and mine < market:
            out.append(f"{t}: 최근 {LOOKBACK}일 {mine:+.1%} < QQQ {market:+.1%}, 시장보다 약한 종목은 사지 않습니다")
        peers = [h for h in held if h != t and (correlation(series, closes(h, chart_dir)) or 0) >= CORR_LIMIT]
        if len(peers) >= CORR_PEERS:
            out.append(f"{t}: 보유 종목 {', '.join(peers)} 와 거의 같이 움직여 쏠림이 커집니다")
    return out


# ---------------------------------------------------------------- 분봉 엔진(micro pod) 전용 문턱
# 분봉 검증에서 비용을 빼고 이익인 방식이 없었다. 그래서 신호로 사는 대신, 조건이 모두 맞을 때만 작게 허용한다.
DAY_WINDOW = ("09:35", "15:00")       # 뉴욕 시각
DAY_MAX_BUYS = 5                      # 하루 매수 횟수 (왕복 비용 0.3% 가 쌓이는 것을 막는다)
DAY_RISK_PER_TRADE = 0.005            # 한 번 손절될 때 잃는 돈이 자산의 0.5% 이하
DAY_STALE = 20 * 60
INVERSE = {"SQQQ", "SOXS", "SPXU"}


def day_trade_violations(orders: list[dict], state: dict, snap: dict | None = None, rows: list[dict] | None = None,
                         now: datetime | None = None) -> list[str]:
    buys = [o for o in orders if str(o.get("side", "")).upper() == "BUY"]
    if not buys:
        return []
    now = now or datetime.now(NY)
    snap = load_json(common.DATA / "intraday_state.json", {}) if snap is None else snap
    out = []
    if not DAY_WINDOW[0] <= now.strftime("%H:%M") <= DAY_WINDOW[1]:
        out.append(f"단타 매수는 뉴욕 {DAY_WINDOW[0]}~{DAY_WINDOW[1]} 에만 합니다")
    if sum(r.get("side") == "BUY" for r in today_rows(rows)) + len(buys) > DAY_MAX_BUYS:
        out.append(f"단타 하루 매수 {DAY_MAX_BUYS}번 한도 초과")
    if not snap or now.timestamp() - float(snap.get("ts", 0)) > DAY_STALE:
        return out + ["분봉 자료가 없거나 20분 넘게 지나 단타 매수를 하지 않습니다 (intraday.py scan)"]
    equity = risk_policy.equity_of(state.get("cash_usd", 0), state.get("positions") or {}, state.get("last_prices") or {})
    for o in buys:
        t = str(o.get("ticker", ""))
        index_ok = snap.get("index_up") is (False if t in INVERSE else True)
        if not index_ok:
            out.append(f"{t}: 지수(QQQ)가 당일 평균가(VWAP) {'위' if t in INVERSE else '아래'}라 사지 않습니다")
        if t not in modes.LEVERAGED:
            info = (snap.get("symbols") or {}).get(t) or {}
            if not info.get("in_play") or info.get("date") != now.date().isoformat():
                out.append(f"{t}: 오늘 거래가 몰린 종목이 아닙니다 (첫 5분 거래량 2배 이상 상위만)")
            elif not info.get("above_vwap"):
                out.append(f"{t}: 당일 평균가(VWAP) 아래라 사지 않습니다")
        px, stop = float(o.get("limit_price") or 0), float(o.get("stop_loss") or 0)
        risk = float(o.get("qty") or 0) * max(px - stop, 0)
        if equity and risk > equity * DAY_RISK_PER_TRADE + 1e-9:
            out.append(f"{t}: 한 번 위험 ${risk:,.2f} > 자산의 {DAY_RISK_PER_TRADE:.1%} (${equity * DAY_RISK_PER_TRADE:,.2f}), 수량을 줄이세요")
    return out


def status(mode: str, rows: list[dict] | None = None) -> dict:
    """화면 표시용 오늘의 차단 상태."""
    done = today_rows(rows)
    streak = loss_streak(done)
    return {"streak": streak, "blocked": streak >= MAX_LOSS_STREAK, "no_rebuy": sorted(lost_today(done)),
            "relative_strength": modes.normalize(mode) in RS_MODES}
