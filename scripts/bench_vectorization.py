"""이벤트 루프 백테스터 대비 벡터 기준선의 속도 배수(전량 보유·손절 없음). 주문 없음."""
from __future__ import annotations

import sys
import timeit
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import event_backtester as eb  # noqa: E402


def vectorized(open_: np.ndarray, close: np.ndarray) -> np.ndarray:
    """t=1 시가에 전량 매수 후 보유(비용 0)."""
    out = close / open_[1]
    out[0] = 1.0
    return out


def main(n: int = 5000) -> int:
    close = 100 * np.exp(np.cumsum(np.random.default_rng(0).normal(0, 0.01, n)))
    bars = pd.DataFrame({k: close for k in ("open", "high", "low", "close")},
                        index=pd.date_range("2000-01-01", periods=n))
    w = np.ones(n)
    np.testing.assert_allclose(eb.run(bars, w, one_way_bps=0)["equity"], vectorized(close, close), rtol=1e-9)
    slow = min(timeit.repeat(lambda: eb.run(bars, w, one_way_bps=0), number=1, repeat=5))
    fast = min(timeit.repeat(lambda: vectorized(close, close), number=100, repeat=5)) / 100
    print(f"bars={n} event={slow * 1e3:.1f}ms vector={fast * 1e3:.4f}ms ratio={slow / fast:.0f}x")
    return 0


if __name__ == "__main__":
    sys.exit(main())
