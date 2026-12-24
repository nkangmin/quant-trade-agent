"""거친 변동성(RFSV, Gatheral-Jaisson-Rosenbaum). 입력 x 는 일간 log 분산, 모든 예측은 인과적.

주의: 범위(고저) 기반 분산은 참 적분분산에 측정 잡음이 섞인 값이다. 이 잡음은 짧은 시차의
증분을 부풀려 H 추정치를 아래로 편향시킨다. 작은 H 를 그대로 '거칠다'는 증거로 읽지 말 것.
연구용이며 매매에 연결하지 않는다."""
from __future__ import annotations

import math

import numpy as np
from scipy.special import hyp2f1

from .jump_and_vol import har_rvj_walk_forward


def garman_klass_var(open_, high, low, close) -> np.ndarray:
    """장중 분산(야간 갭 제외). 0 이하·비정상 값은 직전 값으로 채운다(인과적, 선두는 NaN)."""
    o, h, l, c = (np.asarray(a, dtype=float) for a in (open_, high, low, close))
    with np.errstate(divide="ignore", invalid="ignore"):
        v = 0.5 * np.log(h / l) ** 2 - (2 * np.log(2) - 1) * np.log(c / o) ** 2
    ok = np.isfinite(v) & (v > 0)
    last = np.maximum.accumulate(np.where(ok, np.arange(len(v)), -1))
    return np.where(last >= 0, v[last], np.nan)


def estimate_hurst(x, qs=(0.5, 1.0, 1.5, 2.0, 3.0), lags=range(1, 31)) -> float:
    """m(q,D)=mean|x_{t+D}-x_t|^q ~ D^{zeta_q}, zeta_q = qH. log 분산·log 변동성 모두 같은 H."""
    x = np.asarray(x, dtype=float)
    lags, qs = np.asarray(list(lags)), np.asarray(qs, dtype=float)
    if len(x) <= lags.max() + 1 or not np.isfinite(x).all():
        raise ValueError("x 가 너무 짧거나 비정상 값이 있음")
    logm = np.log([[np.mean(np.abs(x[d:] - x[:-d]) ** q) for q in qs] for d in lags])
    zeta = np.polyfit(np.log(lags), logm, 1)[0]
    return float(qs @ zeta / (qs @ qs))


def rfsv_weights(H: float, h: int = 1, window: int = 500) -> np.ndarray:
    """커널 1/((u+h) u^{H+1/2}) 를 [j,j+1] 구간별로 정확히 적분(j=시차). 합 1 로 정규화."""
    if not 0 < H < 0.5 or h < 1:
        raise ValueError("0<H<0.5, h>=1 이어야 함")
    u = np.arange(window + 1, dtype=float)
    a = 0.5 - H
    cdf = u ** a / (a * h) * hyp2f1(1.0, a, a + 1.0, -u / h)
    w = np.diff(cdf)
    return w / w.sum()


def rfsv_forecast(x, H: float, h: int = 1, window: int = 500) -> np.ndarray:
    """out[t] = x[:t+1] 만으로 낸 E[x_{t+h}]. 이력이 window 보다 짧으면 있는 만큼 재정규화."""
    x = np.asarray(x, dtype=float)
    if not np.isfinite(x).all():
        raise ValueError("x 에 비정상 값이 있음")
    n = len(x)
    if n == 0:
        return x.copy()
    w = rfsv_weights(H, h, window)
    norm = np.cumsum(w)[np.minimum(np.arange(n), window - 1)]
    return np.convolve(x, w)[:n] / norm


def ewma_forecast(v, lam: float = 0.94) -> np.ndarray:
    """out[t] = v_{t+1} 의 EWMA 예측."""
    out = np.array(v, dtype=float)
    for t in range(1, len(out)):
        out[t] = lam * out[t - 1] + (1 - lam) * out[t]
    return out


def qlike(realized, forecast) -> np.ndarray:
    """관측별 QLIKE = v/f - log(v/f) - 1 (완전 예측이면 0)."""
    r = np.asarray(realized, dtype=float) / np.asarray(forecast, dtype=float)
    return r - np.log(r) - 1


def compare_qlike(v, start: int = 500, refit: int = 22, window: int = 500, burn: int = 250) -> dict:
    """1일 앞 OOS QLIKE: rough / EWMA / HAR(jump_and_vol, 점프항 0). v 는 양수 일간 분산.

    H 는 refit 마다 그때까지의 자료로 재추정. log 예측의 분산 환산은 exp(m + s2/2),
    s2 는 이미 실현된 과거 예측오차 제곱의 확장 평균."""
    v = np.asarray(v, dtype=float)
    n = len(v)
    if not (np.isfinite(v).all() and (v > 0).all()):
        raise ValueError("v 는 유한한 양수여야 함")
    if not 31 < burn < start < n - 1:
        raise ValueError("31 < burn < start < len(v)-1 이어야 함")
    x = np.log(v)
    m, hs = np.full(n, np.nan), []
    for s in range(burn, n, refit):
        H = float(np.clip(estimate_hurst(x[:s + 1]), 0.01, 0.49))
        hs.append(H)
        m[s:s + refit] = rfsv_forecast(x[:s + refit], H, 1, window)[s:]
    e2 = (x[burn + 1:] - m[burn:-1]) ** 2      # e2[i] 는 시점 burn+1+i 에 알려진다
    s2 = np.full(n, np.nan)
    s2[burn + 1:] = np.cumsum(e2) / np.arange(1, len(e2) + 1)
    ew = ewma_forecast(v)
    har = har_rvj_walk_forward(v, np.zeros(n))
    bad = ~(har > 0)                          # 수준 HAR 의 0 이하 예측은 EWMA 로 대체하고 센다
    fc = {"rough": np.exp(m + s2 / 2), "ewma": ew, "har": np.where(bad, ew, har)}
    loss = {k: qlike(v[start + 1:], f[start:-1]) for k, f in fc.items()}
    return {"n_oos": n - 1 - start, "H_mean": float(np.mean(hs)), "H_last": hs[-1],
            "har_fallbacks": int(bad[start:-1].sum()),
            "qlike": {k: float(l.mean()) for k, l in loss.items()}, "loss": loss}


def dm_test(loss_a, loss_b, lag: int = 5) -> dict:
    """Diebold-Mariano (NW 분산, 양측). t<0 이면 a 의 손실이 작다. 같은 손실이면 t=0, p=1."""
    d = np.asarray(loss_a, dtype=float) - np.asarray(loss_b, dtype=float)
    n = d.size
    if n <= lag + 1 or not np.isfinite(d).all():
        raise ValueError("손실 길이가 lag 보다 길고 유한해야 함")
    e = d - d.mean()
    s = e @ e / n
    for k in range(1, lag + 1):
        s += 2 * (1 - k / (lag + 1)) * (e[k:] @ e[:-k]) / n
    if s <= 0:
        return {"t": 0.0, "p": 1.0}
    t = float(d.mean() / np.sqrt(s / n))
    return {"t": t, "p": float(math.erfc(abs(t) / math.sqrt(2)))}
