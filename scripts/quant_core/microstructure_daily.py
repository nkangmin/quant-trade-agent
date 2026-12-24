"""일봉만으로 추정하는 미시구조 지표(스프레드·가격충격·주문흐름). 네트워크·주문 없음.

호가창 지표는 scripts/microstructure.py, 거래비용 가정은 quant_core/cost_models.py 에 있다.

모든 함수는 인과적이다: f(x[:t]) == f(x)[:t]. 입력은 배열 또는 Series, 출력은 같은 길이의 Series.
스프레드는 비율(0.01 = 100bp, 전체 스프레드)이다. cost_models 의 반스프레드 bps 로 쓰려면 * 5000.
창이 다 차기 전은 NaN, 그 뒤에는 유효 관측이 min_periods(기본: 창의 80%) 미만이면 NaN.
잘못된 값(0 이하·비유한 가격, 고가<저가, 종가가 고저 밖, 거래량 0 이하)은 결측으로 본다.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

_K = 3.0 - 2.0 * math.sqrt(2.0)
_TOL = 1e-9  # 종가가 고저를 벗어나는 반올림 오차 허용


def _inputs(*xs) -> tuple[pd.Index, list[np.ndarray]]:
    """같은 길이의 1차원 입력을 검사하고, 양의 유한값이 아니면 NaN 으로 바꾼다."""
    index = next((x.index for x in xs if isinstance(x, pd.Series)), None)
    if any(isinstance(x, pd.Series) and not x.index.equals(index) for x in xs):
        raise ValueError("Series 입력의 index 가 서로 다름")
    out = []
    for x in xs:
        a = np.asarray(x, dtype=float)
        if a.ndim != 1 or (out and len(a) != len(out[0])):
            raise ValueError("입력은 같은 길이의 1차원이어야 함")
        out.append(np.where(np.isfinite(a) & (a > 0), a, np.nan))
    return (index if index is not None else pd.RangeIndex(len(out[0]))), out


def _clean_bar(high, low, close):
    bad = (high < low) | (close > high * (1 + _TOL)) | (close < low * (1 - _TOL))
    return tuple(np.where(bad, np.nan, a) for a in (high, low, close))


def _prev(a: np.ndarray) -> np.ndarray:
    return np.concatenate(([np.nan], a[:-1]))[:len(a)]


def _need(window: int, min_periods: int | None, floor: int) -> int:
    need = max(floor, math.ceil(0.8 * window)) if min_periods is None else min_periods
    if window < floor or not floor <= need <= window:
        raise ValueError(f"window/min_periods 는 {floor} <= min_periods <= window 여야 함")
    return need


def _windows(x: np.ndarray, y: np.ndarray, window: int, warmup: int, need: int):
    """끝이 t 인 창(t >= warmup + window - 1)의 (끝 위치, 유효수, x 합, y 합, x 창, y 창). 결측은 쌍으로 제거."""
    if len(x) < warmup + window:
        return None
    ok = np.isfinite(x) & np.isfinite(y)
    wx = sliding_window_view(np.where(ok, x, 0.0)[warmup:], window)
    wy = sliding_window_view(np.where(ok, y, 0.0)[warmup:], window)
    wok = sliding_window_view(ok[warmup:], window)
    n = wok.sum(axis=1)
    keep = n >= need
    end = np.arange(warmup + window - 1, len(x))[keep]
    n, wx, wy, wok = n[keep], wx[keep], wy[keep], wok[keep]
    return end, n, wx.sum(axis=1), wy.sum(axis=1), wx, wy, wok


def _mean(x: np.ndarray, window: int, warmup: int, need: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    w = _windows(x, x, window, warmup, need)
    if w is not None:
        end, n, sx = w[:3]
        out[end] = sx / n
    return out


def _cov(x: np.ndarray, y: np.ndarray, window: int, warmup: int, need: int):
    """표본 공분산(ddof=1)과 x 의 분산. x 가 상수면 분산 0."""
    cov, var = np.full(len(x), np.nan), np.full(len(x), np.nan)
    w = _windows(x, y, window, warmup, need)
    if w is not None:
        end, n, sx, sy, wx, wy, wok = w
        dx = np.where(wok, wx - (sx / n)[:, None], 0.0)
        dy = np.where(wok, wy - (sy / n)[:, None], 0.0)
        cov[end] = (dx * dy).sum(axis=1) / (n - 1)
        flat = np.where(wok, wx, -np.inf).max(axis=1) == np.where(wok, wx, np.inf).min(axis=1)
        var[end] = np.where(flat, 0.0, (dx * dx).sum(axis=1) / (n - 1))
    return cov, var


def corwin_schultz(high, low, close, window: int = 21, min_periods: int | None = None) -> pd.Series:
    """Corwin-Schultz(2012): 이틀 고저 추정치(야간 갭 보정, 음수는 0)의 창 평균."""
    need = _need(window, min_periods, 1)
    index, (h, l, c) = _inputs(high, low, close)
    h, l, c = _clean_bar(h, l, c)
    pc, ph, pl = _prev(c), _prev(h), _prev(l)
    # 갭 상승이면 당일 고저를 내리고, 갭 하락이면 올린다. 전일 종가 결측이면 쌍 전체가 결측.
    shift = np.maximum(l - pc, 0.0) - np.maximum(pc - h, 0.0)
    ah, al = h - shift, l - shift
    beta = np.log(ph / pl) ** 2 + np.log(ah / al) ** 2
    gamma = np.log(np.maximum(ph, ah) / np.minimum(pl, al)) ** 2
    alpha = (np.sqrt(2 * beta) - np.sqrt(beta)) / _K - np.sqrt(gamma / _K)
    daily = np.maximum(2 * np.tanh(alpha / 2), 0.0)  # = 2(e^a-1)/(1+e^a)
    return pd.Series(_mean(daily, window, 1, need), index=index, name="cs_spread")


def abdi_ranaldo(high, low, close, window: int = 21, min_periods: int | None = None,
                 method: str = "two_day") -> pd.Series:
    """Abdi-Ranaldo(2017) CHL. x = 4(c[t-1]-eta[t-1])(c[t-1]-eta[t]), eta = 로그 고저 중간값.

    two_day: mean(sqrt(max(x, 0))), monthly: sqrt(max(mean(x), 0)).
    """
    if method not in ("two_day", "monthly"):
        raise ValueError("method 는 two_day 또는 monthly")
    need = _need(window, min_periods, 1)
    index, (h, l, c) = _inputs(high, low, close)
    h, l, c = _clean_bar(h, l, c)
    eta, lc = (np.log(h) + np.log(l)) / 2, np.log(c)
    x = 4 * (_prev(lc) - _prev(eta)) * (_prev(lc) - eta)
    if method == "two_day":
        out = _mean(np.sqrt(np.maximum(x, 0.0)), window, 1, need)
    else:
        out = np.sqrt(np.maximum(_mean(x, window, 1, need), 0.0))
    return pd.Series(out, index=index, name="ar_spread")


def roll_spread(close, window: int = 21, min_periods: int | None = None) -> pd.Series:
    """Roll(1984): 2*sqrt(-cov(dp[t], dp[t-1])), dp = 로그수익률. 공분산이 0 이상이면 0."""
    need = _need(window, min_periods, 2)
    index, (c,) = _inputs(close)
    r = np.log(c / _prev(c))
    cov, _ = _cov(r, _prev(r), window, 2, need)
    return pd.Series(2 * np.sqrt(np.maximum(-cov, 0.0)), index=index, name="roll_spread")


def kyle_lambda(close, volume, window: int = 21, min_periods: int | None = None) -> pd.Series:
    """창 회귀 r[t] = a + lambda * q[t] 의 기울기. q = sign(r) * 종가 * 거래량(부호 있는 달러 거래대금).

    단위는 1달러당 로그수익률. q 가 상수면 NaN. 부호가 수익률에서 나오므로 값은 위로 치우친다.
    """
    need = _need(window, min_periods, 3)
    index, (c, v) = _inputs(close, volume)
    r = np.log(c / _prev(c))
    q = np.sign(r) * c * v
    cov, var = _cov(q, r, window, 1, need)
    with np.errstate(invalid="ignore", divide="ignore"):
        lam = np.where(var > 0, cov / var, np.nan)
    return pd.Series(lam, index=index, name="kyle_lambda")


def order_flow_imbalance(high, low, close, volume, window: int = 21,
                         min_periods: int | None = None) -> pd.Series:
    """주문흐름 불균형 대용치 [-1, 1]: 종가 위치 ((C-L)-(H-C))/(H-L) 의 달러 거래대금 가중평균.

    고가=저가인 날은 0(중립). 실제 체결 방향 자료가 아니다.
    """
    need = _need(window, min_periods, 1)
    index, (h, l, c, v) = _inputs(high, low, close, volume)
    h, l, c = _clean_bar(h, l, c)
    with np.errstate(invalid="ignore", divide="ignore"):
        loc = np.where(h == l, 0.0, np.clip((2 * c - h - l) / (h - l), -1.0, 1.0))
    dollar = c * v
    loc = np.where(np.isfinite(h + l + dollar), loc, np.nan)
    dollar = np.where(np.isfinite(loc), dollar, np.nan)
    num = _mean(loc * dollar, window, 0, need)
    den = _mean(dollar, window, 0, need)
    return pd.Series(np.clip(num / den, -1.0, 1.0), index=index, name="ofi")
