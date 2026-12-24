import math
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from quant_core import microstructure_daily as md  # noqa: E402

SPREAD = 0.01


def _bounce(days=3000, trades=390, spread=SPREAD, daily_vol=0.01, seed=7):
    """효율가격 랜덤워크 + 매수/매도 호가 튕김."""
    rng = np.random.default_rng(seed)
    mid = np.cumsum(rng.normal(0, daily_vol / math.sqrt(trades), days * trades)).reshape(days, trades)
    px = 100 * np.exp(mid + rng.choice([-0.5, 0.5], mid.shape) * spread)
    return px.max(1), px.min(1), px[:, -1], rng.uniform(1e5, 1e6, days)


def _calls(h, l, c, v):
    return {
        "cs": md.corwin_schultz(h, l, c),
        "ar": md.abdi_ranaldo(h, l, c),
        "arm": md.abdi_ranaldo(h, l, c, method="monthly"),
        "roll": md.roll_spread(c),
        "kyle": md.kyle_lambda(c, v),
        "ofi": md.order_flow_imbalance(h, l, c, v),
    }


def test_recovers_known_spread():
    h, l, c, _ = _bounce()
    n = len(c) - 2
    assert md.corwin_schultz(h, l, c, window=n).iloc[-1] == pytest.approx(SPREAD, rel=0.2)
    assert md.abdi_ranaldo(h, l, c, window=n, method="monthly").iloc[-1] == pytest.approx(SPREAD, rel=0.15)
    # Roll 은 일중 변동이 작아야 일별 종가에서 식별된다
    _, _, c2, _ = _bounce(days=20000, trades=20, daily_vol=0.003)
    assert md.roll_spread(c2, window=len(c2) - 2).iloc[-1] == pytest.approx(SPREAD, rel=0.1)


def _cs(h0, l0, h1, l1):
    k = 3 - 2 * math.sqrt(2)
    b = math.log(h0 / l0) ** 2 + math.log(h1 / l1) ** 2
    g = math.log(max(h0, h1) / min(l0, l1)) ** 2
    a = (math.sqrt(2 * b) - math.sqrt(b)) / k - math.sqrt(g / k)
    return max(2 * (math.exp(a) - 1) / (1 + math.exp(a)), 0.0)


def test_corwin_schultz_hand():
    f = lambda h, l, c: md.corwin_schultz(h, l, c, window=1).iloc[-1]
    assert f([102, 103], [100, 101], [101, 102]) == pytest.approx(_cs(102, 100, 103, 101))
    # 갭 상승: 저가 105 - 전일종가 101 = 4 만큼 내림. 갭 하락: 101 - 97 = 4 만큼 올림
    assert f([102, 107], [100, 105], [101, 106]) == pytest.approx(_cs(102, 100, 103, 101))
    assert f([102, 97], [100, 95], [101, 96]) == pytest.approx(_cs(102, 100, 101, 99))
    assert f([101, 102], [100, 101], [101, 102]) == 0.0  # 음수 → 0


def test_abdi_ranaldo_hand():
    h, l, c = [102, 101, 103], [100, 99, 100], [102, 100, 101]
    eta = [(math.log(a) + math.log(b)) / 2 for a, b in zip(h, l)]
    x = [4 * (math.log(c[i]) - eta[i]) * (math.log(c[i]) - eta[i + 1]) for i in range(2)]
    two = md.abdi_ranaldo(h, l, c, window=2)
    assert two.iloc[:2].isna().all()
    assert two.iloc[2] == pytest.approx(sum(math.sqrt(max(v, 0)) for v in x) / 2)
    mon = md.abdi_ranaldo(h, l, c, window=2, method="monthly").iloc[2]
    assert mon == pytest.approx(math.sqrt(max(sum(x) / 2, 0)))


def test_roll_hand():
    c = [100, 101, 100, 101, 100]
    r = np.diff(np.log(c))
    cov = np.cov(r[1:], r[:-1], ddof=1)[0, 1]
    assert md.roll_spread(c, window=3).iloc[-1] == pytest.approx(2 * math.sqrt(-cov))
    assert md.roll_spread([100, 101, 103, 106, 110], window=3).iloc[-1] == 0.0


def test_kyle_hand():
    c, v = np.array([100.0, 101, 100, 102]), np.array([10.0, 20, 30, 40])
    r = np.diff(np.log(c))
    q = np.sign(r) * c[1:] * v[1:]
    out = md.kyle_lambda(c, v, window=3)
    assert out.iloc[:3].isna().all()
    assert out.iloc[3] == pytest.approx(np.polyfit(q, r, 1)[0])
    assert np.isnan(md.kyle_lambda([100] * 5, [10] * 5, window=3)).all()


def test_ofi_hand():
    # 위치 +1(달러 1000), -0.5(달러 2000 = 100 * 20)
    out = md.order_flow_imbalance([100, 104], [90, 96], [100, 98], [10, 20], window=2)
    assert out.iloc[1] == pytest.approx((1 * 1000 - 0.5 * 1960) / 2960)
    assert md.order_flow_imbalance([5], [5], [5], [1], window=1).iloc[0] == 0.0


def _dirty():
    h, l, c, v = _bounce(days=200, trades=20)
    v[30:33] = 0
    c[60] = -1
    h[90] = np.inf
    l[120] = np.nan
    h[150] = l[150] * 0.5
    return h, l, c, v


def test_causal():
    data = _dirty()
    full = _calls(*data)
    for t in (0, 1, 2, 3, 21, 22, 23, 61, 137, 199):
        for name, part in _calls(*(a[:t] for a in data)).items():
            np.testing.assert_array_equal(part.to_numpy(), full[name].to_numpy()[:t], err_msg=f"{name} {t}")


def test_bad_data_and_warmup():
    for name, s in _calls(*_dirty()).items():
        a = s.to_numpy()
        assert np.isnan(a[:16]).all(), name
        assert not np.isinf(a).any(), name
        assert np.isfinite(a[-20:]).all(), name
    zero = np.zeros(40)
    for name, s in _calls(zero, zero, zero, zero).items():
        assert s.isna().all(), name
    ones = np.full(40, 10.0)
    assert md.order_flow_imbalance(ones, ones, ones, zero[:40]).isna().all()


def test_rejects_bad_args():
    with pytest.raises(ValueError):
        md.roll_spread([1, 2, 3], window=1)
    with pytest.raises(ValueError):
        md.corwin_schultz([1, 2], [1], [1, 2])
    with pytest.raises(ValueError):
        md.abdi_ranaldo([1], [1], [1], method="x")
