"""호가창 미시구조: 다단계 OFI, Avellaneda-Stoikov / GLT 호가, 합성 체결 시뮬레이터(주문·네트워크 없음).

시뮬레이터 결과는 전부 SYNTHETIC 이며 실제 알파의 근거가 아니다. 저장된 호가는 종목당 최신 스냅샷
1개뿐이라(시계열 없음) OFI 도 실데이터로 검증하지 않았다.
"""
from __future__ import annotations

from collections import deque

import math

import numpy as np

from quant_core.alpha_ml_core import fit_ridge

SYNTHETIC_LABEL = "SYNTHETIC (합성 데이터, 실제 알파 아님)"


# ---------------------------------------------------------------- OFI
def _book(bid_px, bid_sz, ask_px, ask_sz):
    a = [np.asarray(x, float) for x in (bid_px, bid_sz, ask_px, ask_sz)]
    if a[0].ndim != 2 or any(x.shape != a[0].shape or not np.isfinite(x).all() or (x < 0).any() for x in a):
        raise ValueError("호가 배열은 같은 (T, M) 모양의 유한한 0 이상 값이어야 함")
    return a


def level_ofi(bid_px, bid_sz, ask_px, ask_sz) -> np.ndarray:
    """단계별 주문흐름 불균형 (T, M). Cont, Kukanov, Stoikov (2014) 식을 단계마다 적용(Xu et al. 2018 MLOFI).

    e = 1{Pb>=Pb'} qb - 1{Pb<=Pb'} qb' - 1{Pa<=Pa'} qa + 1{Pa>=Pa'} qa'   (' = 직전 이벤트)
    양수 = 매수 압력. 첫 행은 NaN.
    """
    bp, bq, ap, aq = _book(bid_px, bid_sz, ask_px, ask_sz)
    e = np.full(bp.shape, np.nan)
    e[1:] = ((bp[1:] >= bp[:-1]) * bq[1:] - (bp[1:] <= bp[:-1]) * bq[:-1]
             - (ap[1:] <= ap[:-1]) * aq[1:] + (ap[1:] >= ap[:-1]) * aq[:-1])
    return e


def mlofi_features(bid_px, bid_sz, ask_px, ask_sz, windows=(1, 10, 50)) -> np.ndarray:
    """(T, M*len(windows)). 창 내 OFI 합 / 같은 창의 평균 깊이(전 단계, (qb+qa)/2). 과거만 사용.

    Kolm, Turiel, Westray (2023) 의 '단계별 OF 입력, 여러 예측 지평' 구성을 선형(ridge)으로 줄인 것이며
    원 논문의 신경망 재현이 아니다. 이력이 모자란 행은 NaN.
    """
    e = level_ofi(bid_px, bid_sz, ask_px, ask_sz)
    depth = ((np.asarray(bid_sz, float) + np.asarray(ask_sz, float)) / 2).mean(axis=1)
    T, M = e.shape
    out = np.full((T, M * len(windows)), np.nan)
    for j, w in enumerate(windows):
        for t in range(w, T):
            d = depth[t - w + 1:t + 1].mean()
            if d > 0:
                out[t, j * M:(j + 1) * M] = e[t - w + 1:t + 1].sum(axis=0) / d
    return out


def purged_walk_forward(X, mid, horizon: int, n_folds: int = 4, embargo: int = 0, l2: float = 1e-2) -> dict:
    """y[t]=mid[t+h]-mid[t] 의 ridge 표본외 예측. 학습은 과거만: s + h < 시험 시작 - embargo.

    표준화·계수는 학습 구간에서만 구한다. r2_oos 의 기준은 학습 평균 예측.
    """
    X, mid = np.asarray(X, float), np.asarray(mid, float)
    y = np.full(len(mid), np.nan)
    y[:-horizon] = mid[horizon:] - mid[:-horizon]
    idx = np.flatnonzero(np.isfinite(X).all(axis=1) & np.isfinite(y))
    pred, base = np.full(len(mid), np.nan), np.full(len(mid), np.nan)
    folds = []
    blocks = np.array_split(idx, n_folds + 1)
    for test in blocks[1:]:
        train = idx[idx + horizon < test[0] - embargo]
        if len(train) <= X.shape[1] + 1 or not len(test):
            continue
        mu, sd = X[train].mean(axis=0), X[train].std(axis=0)
        sd[sd == 0] = 1
        b = fit_ridge((X[train] - mu) / sd, y[train], np.ones(len(train)), l2)
        pred[test] = b[0] + (X[test] - mu) / sd @ b[1:]
        base[test] = y[train].mean()
        folds.append((int(train[-1]), int(test[0])))
    m = np.isfinite(pred)
    den = ((y[m] - base[m]) ** 2).sum()
    r2 = float(1 - ((y[m] - pred[m]) ** 2).sum() / den) if den > 0 else None
    return {"pred": pred, "r2_oos": r2, "n_oos": int(m.sum()), "folds": folds}


# ---------------------------------------------------------------- 호가 모형
def _positive(**kw):
    for name, v in kw.items():
        if not (np.isfinite(v) and v > 0):
            raise ValueError(f"{name} 은 양수여야 함")


def avellaneda_stoikov(s: float, q: float, tau: float, gamma: float, sigma: float, k: float) -> dict:
    """Avellaneda & Stoikov (2008), Quant. Finance 8(3), 3.2절 근사해. tau = T - t, sigma 는 가격 단위.

    식(3.17) 유보가격 r = s - q*gamma*sigma^2*tau
    식(3.18) 총 스프레드 d_a + d_b = gamma*sigma^2*tau + (2/gamma)*ln(1 + gamma/k)
    bid = r - spread/2, ask = r + spread/2. 매수 재고(q>0)면 호가가 내려간다.
    """
    _positive(gamma=gamma, k=k)
    if tau < 0 or sigma < 0:
        raise ValueError("tau, sigma 는 0 이상")
    r = s - q * gamma * sigma ** 2 * tau
    spread = gamma * sigma ** 2 * tau + 2 / gamma * np.log1p(gamma / k)
    return {"reservation": float(r), "spread": float(spread),
            "bid": float(r - spread / 2), "ask": float(r + spread / 2)}


def glt_quotes(q: int, Q: int, gamma: float, sigma: float, A: float, k: float) -> tuple:
    """Gueant, Lehalle, Fernandez-Tapia (2013), Math. Financ. Econ. 7(4) 점근 근사 (drift 0, 주문 크기 1).

    체결 강도 A*exp(-k*delta). 중간가에서의 거리(delta_bid, delta_ask):
      d_b = ln(1+gamma/k)/gamma + (2q+1)/2 * C
      d_a = ln(1+gamma/k)/gamma - (2q-1)/2 * C
      C   = sqrt( sigma^2*gamma/(2kA) * (1+gamma/k)^(1+k/gamma) )
    재고 한도: q >= Q 면 d_b=None(매수 중단), q <= -Q 면 d_a=None.
    """
    _positive(gamma=gamma, A=A, k=k)
    if abs(q) > Q:
        raise ValueError("재고가 한도를 넘음")
    base = np.log1p(gamma / k) / gamma
    C = np.sqrt(sigma ** 2 * gamma / (2 * k * A) * (1 + gamma / k) ** (1 + k / gamma))
    return (None if q >= Q else float(base + (2 * q + 1) / 2 * C),
            None if q <= -Q else float(base - (2 * q - 1) / 2 * C))


# ---------------------------------------------------------------- 합성 이벤트 체결 시뮬레이터
def synthetic_tape(n: int, seed: int = 0, p_mo: float = 0.2, k: float = 1.0, adverse: float = 0.3,
                   p_noise: float = 0.1, queue_mean: float = 3.0, size_mean: float = 2.0) -> dict:
    """전략과 무관한 외생 이벤트. 가격은 정수 틱, 최우선호가는 mid-1 / mid+1.

    이벤트마다 시장가 매수/매도(각 p_mo), 도달 깊이 d>=1 (P(d>=n)=exp(-k(n-1))), 크기(로트).
    체결 뒤 확률 adverse 로 중간가가 시장가 방향으로 1틱(정보 거래), 확률 p_noise 로 무작위 1틱.
    """
    g = np.random.default_rng(seed)
    u = g.random(n)
    side = np.where(u < p_mo, 1, np.where(u < 2 * p_mo, -1, 0))
    jump = side * (g.random(n) < adverse) + (g.random(n) < p_noise) * g.choice([-1, 1], n)
    return {"side": side, "reach": g.geometric(1 - np.exp(-k), n), "size": g.geometric(1 / size_mean, n),
            "queue": g.poisson(queue_mean, (n, 2)), "mid": 10_000 + np.concatenate([[0], np.cumsum(jump)])}


def simulate(tape: dict, quoter, Q: int = 5, latency: int = 0, maker_fee: float = -0.002,
             taker_fee: float = 0.003, tick: float = 0.01, lot: int = 100, markout: int = 10) -> dict:
    """quoter(q) -> (delta_bid, delta_ask) 틱 거리(None = 호가 없음). 수수료는 주당 USD 가정값(음수=리베이트).

    순서(이벤트 t): mid[t] 와 q 로 결정 -> t+latency 에 도착(post-only, 교차하면 거부) -> 시장가 체결
    -> 중간가 이동 -> 넘어선 잔존 호가는 체결(역선택). 같은 가격 유지 시에만 대기순번 유지.
    체결되면 그쪽의 미도착 정정도 거부된다(체결 통보 지연은 모형에 없음). 종료 재고는 taker 로 청산.
    """
    mid, n = tape["mid"], len(tape["side"])
    q, cash, peak, fills = 0, 0.0, 0, []
    rest = [None, None]                      # 0=매수, 1=매도: [가격, 앞선 대기 로트]
    flight = [deque(), deque()]              # (도착 시각, 가격)

    def fill(i, t):
        nonlocal q, cash, peak
        s, px = (1, -1)[i], rest[i][0]
        q += s
        cash -= s * px * tick * lot + maker_fee * lot
        peak = max(peak, abs(q))
        fills.append((t, s, px))
        rest[i] = None
        flight[i].clear()

    for t in range(n):
        m = int(mid[t])
        for i, (s, d) in enumerate(zip((1, -1), quoter(q))):
            if (s == 1 and q >= Q) or (s == -1 and q <= -Q):
                d = None                     # 재고 한도는 quoter 와 무관하게 강제
            # 요청한 거리보다 유리하게 호가하지 않는다(매수 내림, 매도 올림)
            px = None if d is None else (math.floor(m - d) if s == 1 else math.ceil(m + d))
            flight[i].append((t + latency, px))
        for i, s in enumerate((1, -1)):
            while flight[i] and flight[i][0][0] <= t:
                px = flight[i].popleft()[1]
                if px is None or s * (px - m) > 0:       # 취소, 또는 상대 최우선호가를 교차
                    rest[i] = None
                elif rest[i] is None or rest[i][0] != px:
                    rest[i] = [px, int(tape["queue"][t, i]) if s * (m - px) >= 1 else 0]
        hit = int(tape["side"][t])
        if hit:
            i, s = (1, -1) if hit == 1 else (0, 1)
            if rest[i]:
                beyond = s * (rest[i][0] - (m - s * int(tape["reach"][t])))
                if beyond > 0 or (beyond == 0 and tape["size"][t] > rest[i][1]):
                    fill(i, t)
                elif beyond == 0:
                    rest[i][1] -= int(tape["size"][t])
        for i, s in enumerate((1, -1)):
            if rest[i] and s * (rest[i][0] - int(mid[t + 1])) >= 1:
                fill(i, t)
    pnl = cash + q * int(mid[n]) * tick * lot - abs(q) * lot * (tick + taker_fee)
    mo = [s * (int(mid[min(t + markout, n)]) - px) for t, s, px in fills]
    return {"label": SYNTHETIC_LABEL, "pnl_usd": float(pnl), "fills": len(fills), "final_q": q,
            "max_abs_q": peak, "markout_ticks": float(np.mean(mo)) if mo else None}


def compare_synthetic(seeds=range(20), n: int = 5000, gamma: float = 0.1, Q: int = 5, latency: int = 1,
                      **tape_kw) -> dict:
    """같은 테이프에서 GLT 시장조성 vs 대칭 고정폭(GLT q=0 평균 거리, 같은 재고 한도).

    sigma, A 는 생성기의 참값을 쓰는 오라클 설정이다(실데이터라면 과거 구간에서 추정해야 함).
    """
    p = {"p_mo": 0.2, "k": 1.0, "adverse": 0.3, "p_noise": 0.1, **tape_kw}
    sigma = float(np.sqrt(p["p_noise"] + 2 * p["p_mo"] * p["adverse"]))
    A = p["p_mo"] * float(np.exp(p["k"]))
    half = sum(glt_quotes(0, Q, gamma, sigma, A, p["k"])) / 2
    quoters = {"glt": lambda q: glt_quotes(q, Q, gamma, sigma, A, p["k"]), "symmetric": lambda q: (half, half)}
    out = {"label": SYNTHETIC_LABEL}
    for name, f in quoters.items():
        rs = [simulate(synthetic_tape(n, seed, **p), f, Q=Q, latency=latency) for seed in seeds]
        pnl = np.array([r["pnl_usd"] for r in rs])
        out[name] = {"mean_pnl_usd": float(pnl.mean()), "std_pnl_usd": float(pnl.std()),
                     "mean_fills": float(np.mean([r["fills"] for r in rs])),
                     "mean_markout_ticks": float(np.mean([r["markout_ticks"] for r in rs if r["fills"]])),
                     "max_abs_q": max(r["max_abs_q"] for r in rs)}
    return out
