"""일봉 이벤트 기반 백테스터 (단일 종목, 롱 전용, 비중 0~1). 주문 없음.

순서(룩어헤드 없음):
- target[t] 는 t 종가에 정해지고 t+1 시가에 체결된다.
- t 봉 시가: 보유 중이고 open <= 손절가면(갭) 시가에 전량 청산. 아니면 목표비중으로 맞춘다(매 봉).
- t 봉 장중: low <= 손절가면 손절가에 전량 청산.
- 손절가 = 진입(무포지션 -> 보유) 체결 시가 * (1 - stop_pct). 청산될 때까지 고정.
- 손절 후에는 목표가 0 이 되기 전까지 재진입하지 않는다.
- 비용: 체결 금액 * one_way_bps (편도). 현금 이자 0. 마지막 봉의 잔여 보유분은 종가 청산 비용을 자본에서 뺀다. 갭 외의 슬리피지·시장충격은 없다.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from quant_core.cost_models import HARSH_ONE_WAY_BPS  # noqa: E402


def run(bars: pd.DataFrame, target, stop_pct: float | None = None,
        one_way_bps: float = HARSH_ONE_WAY_BPS) -> dict:
    """반환: equity(시작 자본 1), returns, weights(종가 기준), trades."""
    px = bars[["open", "high", "low", "close"]].to_numpy(dtype=float)
    if isinstance(target, pd.Series) and not target.index.equals(bars.index):
        raise ValueError("target 인덱스가 bars 와 다름")
    w = np.asarray(target, dtype=float)
    if w.shape != (len(bars),):
        raise ValueError("target 길이가 bars 와 다름")
    if not (np.isfinite(px).all() and (px > 0).all()):
        raise ValueError("가격은 유한한 양수여야 함")
    if not (np.isfinite(w).all() and (w >= 0).all() and (w <= 1).all()):
        raise ValueError("target 은 0~1")
    if not bars.index.is_monotonic_increasing or not bars.index.is_unique:
        raise ValueError("bars 인덱스는 중복 없는 오름차순이어야 함")
    if stop_pct is not None and not 0 < stop_pct < 1:
        raise ValueError("stop_pct 는 0~1 사이")
    if not (np.isfinite(one_way_bps) and one_way_bps >= 0):
        raise ValueError("one_way_bps 는 0 이상")

    rate = one_way_bps / 1e4
    cash, shares, stop, locked = 1.0, 0.0, None, False
    equity, weights, trades = np.empty(len(bars)), np.empty(len(bars)), []

    def fill(i: int, qty: float, price: float, reason: str) -> None:
        nonlocal cash, shares
        cash -= qty * price + abs(qty) * price * rate
        shares += qty
        trades.append({"date": bars.index[i], "qty": float(qty), "price": float(price), "reason": reason})

    for i, (o, _, low, c) in enumerate(px):
        want = w[i - 1] if i else 0.0
        if want == 0:
            locked = False
        if shares > 0 and stop is not None and o <= stop:
            fill(i, -shares, o, "stop_gap")
            stop, locked = None, bool(want > 0)
        elif not locked:
            eq_open = cash + shares * o
            qty = min(want * eq_open / o - shares, max(cash, 0.0) / (o * (1 + rate)))  # 빌려서 사지 않는다
            if abs(qty) * o <= 1e-12 * eq_open:
                qty = 0.0
            if want == 0:
                qty = -shares
            if qty != 0:
                opening = shares == 0
                fill(i, qty, o, "target")
                if want == 0:
                    shares, stop = 0.0, None
                elif opening and stop_pct is not None:
                    stop = o * (1 - stop_pct)
        if shares > 0 and stop is not None and low <= stop:
            fill(i, -shares, stop, "stop")
            stop, locked = None, True
        equity[i] = cash + shares * c
        weights[i] = shares * c / equity[i]

    if shares > 0:  # 끝까지 든 물량도 청산 비용을 낸다(종가 평가, trades·weights 는 그대로)
        equity[-1] -= shares * px[-1, 3] * rate
    eq = pd.Series(equity, index=bars.index)
    rets = pd.Series(equity / np.concatenate(([1.0], equity[:-1])) - 1.0, index=bars.index)
    return {"equity": eq, "returns": rets, "weights": pd.Series(weights, index=bars.index), "trades": trades}
