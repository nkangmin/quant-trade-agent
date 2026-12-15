"""체결 비용 분석(TCA)·분할 집행 순수 수학. 주문 판정은 하지 않는다."""
from __future__ import annotations

import math

import numpy as np


def almgren_chriss_trajectory(X, T, n, sigma, eta, gamma=0.0, lam=0.0):
    """이산 Almgren-Chriss 최적 궤적. 반환 dict: holdings(n+1, X->0), trades(n), expected_cost, variance, kappa.

    x_j = X sinh(kappa (T - t_j)) / sinh(kappa T), eta~ = eta - gamma*tau/2 > 0.
    E = gamma X^2/2 + (eta~/tau) sum n_k^2, V = sigma^2 tau sum x_k^2. lam=0 이면 TWAP.
    """
    tau = T / n
    et = eta - 0.5 * gamma * tau
    if et <= 0:
        raise ValueError("eta - gamma*tau/2 는 양수여야 한다")
    k2 = lam * sigma ** 2 / et
    t = np.arange(n + 1) * tau
    kappa = 0.0
    if k2 * tau ** 2 > 1e-14:
        kappa = math.acosh(1 + 0.5 * k2 * tau ** 2) / tau
    if kappa * T < 1e-7:
        x = X * (1 - t / T)
    else:
        x = X * np.sinh(kappa * (T - t)) / math.sinh(kappa * T)
    x[0], x[-1] = X, 0.0
    trades = x[:-1] - x[1:]
    cost = 0.5 * gamma * X ** 2 + et / tau * float((trades ** 2).sum())
    var = sigma ** 2 * tau * float((x[1:] ** 2).sum())
    return {"holdings": x, "trades": trades, "expected_cost": cost, "variance": var, "kappa": kappa}


def impact_cost(qty, adv, sigma, coef: float = 1.0):
    """제곱근 충격 모델: bps = coef * sigma(일간 수익률 표준편차) * sqrt(qty/adv) * 1e4."""
    if adv <= 0:
        raise ValueError("adv 는 양수")
    return float(coef * sigma * math.sqrt(abs(qty) / adv) * 1e4)


def slippage_bps(exec_px, ref_px, side="buy"):
    """기준가 대비 불리하면 양수(bps). side: buy/sell 또는 +1/-1."""
    s = _sign(side)
    return float(s * (exec_px - ref_px) / ref_px * 1e4)


def _sign(side):
    if isinstance(side, str):
        return 1.0 if side.lower() in ("buy", "b", "long") else -1.0
    return 1.0 if side >= 0 else -1.0


def implementation_shortfall(decision_px, arrival_px, fills, close_px, side="buy",
                             order_qty=None, half_spread=0.0):
    """IS 분해(bps, 결정가*주문수량 기준). fills: [(qty, price[, mid])]. half_spread: 가격 단위 반스프레드.

    total = filled*(avg_fill-decision) + unfilled*(close-decision) (부호 s 적용)
    delay=filled*(arrival-decision), timing=filled*(avg_mid-arrival)+unfilled*(close-decision),
    spread=filled*half_spread, impact=filled*(avg_fill-avg_mid)-spread. 합 == total.
    """
    s = _sign(side)
    q = np.array([f[0] for f in fills], float)
    px = np.array([f[1] for f in fills], float)
    mid = np.array([f[2] if len(f) > 2 else arrival_px for f in fills], float)
    filled = float(q.sum())
    oq = filled if order_qty is None else float(order_qty)
    unf = max(oq - filled, 0.0)
    avg_fill = float((q * px).sum() / filled) if filled > 0 else arrival_px
    avg_mid = float((q * mid).sum() / filled) if filled > 0 else arrival_px
    base = decision_px * oq
    delay = filled * (arrival_px - decision_px) * s
    timing = filled * (avg_mid - arrival_px) * s + unf * (close_px - decision_px) * s
    spread = filled * half_spread
    impact = filled * (avg_fill - avg_mid) * s - spread
    total = filled * (avg_fill - decision_px) * s + unf * (close_px - decision_px) * s
    f = 1e4 / base
    return {"delay": delay * f, "spread": spread * f, "impact": impact * f,
            "timing": timing * f, "total_bps": total * f}


def vwap_schedule(volume_profile, qty, max_participation=0.1):
    """거래량 프로파일 비례 분할, 구간별 참여율(<= max_participation*구간거래량) 상한. 합 == qty.

    불가능(qty > 상한 합)이면 ValueError.
    """
    v = np.asarray(volume_profile, float)
    cap = max_participation * v
    if qty > cap.sum() + 1e-9:
        raise ValueError("참여율 상한으로는 수량을 소화할 수 없다")
    out = np.zeros_like(v)
    free = v > 0
    rem = float(qty)
    for _ in range(len(v) + 1):
        if rem <= 1e-12:
            break
        w = np.where(free, v, 0.0)
        add = rem * w / w.sum()
        room = cap - out
        step = np.minimum(add, room)
        out += step
        rem -= float(step.sum())
        free = free & (cap - out > 1e-12)
        if not free.any():
            break
    out = np.minimum(out, cap)
    out[np.argmax(cap - out)] += 0.0
    diff = qty - out.sum()
    if abs(diff) > 0:
        j = int(np.argmax(cap - out))
        out[j] += diff
    return out
