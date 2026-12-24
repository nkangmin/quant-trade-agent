"""수시 점검이 허용되는 e-process (Ville 부등식). 연구 진단용이며 주문·한도에 연결하지 않는다.

H0: E[x_t | 과거] <= 0 (x = 전략 - 기준 수익률). |x| <= bound 를 사전에 정해야 보장이 성립한다.
"""
from __future__ import annotations

import numpy as np


def e_process(excess, bound: float = 0.2) -> np.ndarray:
    """E_t = prod(1 + lam_s x_s). lam_s 는 s-1 까지의 자료로만 정하고 [0, 0.5/bound] 로 자른다.

    bound 아래로 벗어난 값은 가설검정 가정 위반이라 거부한다. 위쪽은 잘라도 보수적이다.
    """
    x = np.asarray(excess, dtype=float)
    if x.ndim != 1 or not np.isfinite(x).all() or bound <= 0:
        raise ValueError("1차원 유한 수익률과 양수 bound 가 필요합니다")
    if (x < -bound).any():
        raise ValueError("bound 를 벗어난 손실: e-process 보장이 깨집니다")
    x = np.minimum(x, bound)
    s1 = np.concatenate(([0.0], np.cumsum(x)[:-1]))
    s2 = np.concatenate(([0.0], np.cumsum(x * x)[:-1]))
    lam = np.clip(s1 / (s2 + bound * bound), 0.0, 0.5 / bound)
    return np.cumprod(1.0 + lam * x)


def rejects(excess, alpha: float = 0.05, bound: float = 0.2) -> bool:
    """어느 시점이든 E_t >= 1/alpha 이면 H0 기각. 오류 확률 <= alpha."""
    e = e_process(excess, bound)
    return bool(e.size and e.max() >= 1.0 / alpha)
