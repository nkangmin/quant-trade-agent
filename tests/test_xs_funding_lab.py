"""xs_funding_lab 오프라인 시험(합성 자료)."""
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import xs_funding_lab as xs  # noqa: E402

N, D = 12, 130


def make_panel(seed=0, flat=False, funding=None):
    rng = np.random.default_rng(seed)
    moves = np.zeros((D, N)) if flat else rng.normal(0, 0.03, (D, N))
    if flat:   # 가격 손익은 0 에 가깝게, 변동성은 0 이 아니게
        moves = np.where(np.arange(D)[:, None] % 2, 1e-9, -1e-9) * np.ones((D, N))
    close = 100 * np.cumprod(1 + moves, axis=0)
    qv = np.tile(np.arange(N, 0, -1) * 1e6, (D, 1))
    fund = np.tile(np.linspace(-0.001, 0.001, N), (D, 1)) if funding is None else funding
    dates = [(date(2021, 1, 1) + timedelta(i)).isoformat() for i in range(D)]
    return {"dates": dates, "symbols": [f"S{i:02d}USDT" for i in range(N)], "close": close, "qv": qv,
            "fund": np.array(fund, dtype=float)}


def test_causality():
    a, b = make_panel(), make_panel()
    cut = 100
    other = make_panel(seed=9)
    b["close"][cut + 1:] = other["close"][cut + 1:] * 3
    b["fund"][cut + 1:] = -b["fund"][cut + 1:]
    b["qv"][cut + 1:] = other["qv"][cut + 1:][:, ::-1]
    b["close"][cut + 5:, 0] = np.nan
    ra, rb = (xs.simulate(p, 7, 0.2) for p in (a, b))
    n = ra["dates"].index(a["dates"][cut]) + 1
    np.testing.assert_array_equal(ra["ret"][:n], rb["ret"][:n])
    assert not np.array_equal(ra["ret"][n:], rb["ret"][n:])


def test_weights_use_only_past():
    a, b = make_panel(), make_panel()
    t = 90
    b["close"][t:] *= 2.0
    b["fund"][t:] = 0.5
    valid = xs.valid_days(a)
    seen = np.cumsum(valid, axis=0)
    w = xs.target_weights(a, valid, seen, t, 7, 0.2)
    np.testing.assert_array_equal(w, xs.target_weights(b, valid, seen, t, 7, 0.2))
    assert w[w > 0].sum() == pytest.approx(0.2) and w[w < 0].sum() == pytest.approx(-0.2)   # 2종목 x 상한 0.1
    assert set(np.flatnonzero(w > 0)) == {0, 1} and set(np.flatnonzero(w < 0)) == {10, 11}


def test_funding_sign_long_low_short_high():
    r = xs.simulate(make_panel(flat=True), 7, 0.2)
    # 저펀딩(음) 롱은 받고 고펀딩(양) 숏도 받는다
    assert r["stats"]["ann_funding"] > 0
    assert r["ret"][3] > 0
    # 보유 중 펀딩 부호가 뒤집히면 낸다
    flip = make_panel(flat=True)
    start = xs.start_index(xs.valid_days(flip))
    flip["fund"][start + 1:start + 7] *= -1
    assert xs.simulate(flip, 7, 0.2)["ret"][1] < 0


def test_cost_on_turnover():
    p = make_panel(flat=True, funding=np.zeros((D, N)))
    one, two = xs.simulate(p, 7, 0.2), xs.simulate(p, 7, 0.2, cost_mult=2.0)
    # 첫 리밸런스: 총 명목 0.4 를 편도 10bp 로
    assert one["ret"][0] == pytest.approx(-0.4 * 0.001)
    assert two["ret"][0] == pytest.approx(-0.4 * 0.002)
    assert abs(one["ret"][1]) < 1e-8   # 리밸런스가 아닌 날에는 비용이 없다
    assert one["stats"]["ann_cost"] > 0


def test_delisted_exit():
    base = make_panel(flat=True, funding=np.tile(np.linspace(-0.001, 0.001, N), (D, 1)))
    start = xs.start_index(xs.valid_days(base))
    gone = make_panel(flat=True)
    gone["close"][start + 2:, 0] = np.nan   # 롱 종목 상장폐지
    a, b = xs.simulate(base, 7, 0.2), xs.simulate(gone, 7, 0.2)
    s = xs.simulate(gone, 7, 0.2, shock=0.2)
    assert b["stats"]["forced_exits"] == 1
    # 비용 0.1 * 10bp, 그날 S00 펀딩 수취(0.1 * 10bp)도 없다
    assert b["ret"][2] - a["ret"][2] == pytest.approx(-0.0002, rel=1e-2)
    assert s["ret"][2] - b["ret"][2] == pytest.approx(-0.02, rel=1e-2)


def test_capped_weights():
    w = xs.capped_weights(np.array([10.0, 1, 1, 1, 1, 1, 1]))
    assert w.max() == pytest.approx(0.1) and w.sum() == pytest.approx(0.5)


def test_settlement_day_and_exclusions():
    midnight = int(1609545600000) + 7   # 2021-01-02T00:00:00.007Z
    assert xs.settle_day(str(midnight)) == "2021-01-01"
    assert xs.settle_day(str(midnight + 8 * 3600_000)) == "2021-01-02"
    assert {"USDCUSDT", "XAUUSDT", "TSLAUSDT"} <= xs.EXCLUDE and "BTCUSDT" not in xs.EXCLUDE


def test_position_drifts_with_price_between_rebalances():
    for j, sign in ((0, 1.0), (2, -1.0)):   # 펀딩 0 → 동률은 거래대금 순: S00 롱, S02 숏
        p = make_panel(flat=True, funding=np.zeros((D, N)))
        start = xs.start_index(xs.valid_days(p))
        p["close"][start + 1:, j] *= 1.1
        p["close"][start + 2:, j] *= 1.1
        r = xs.simulate(p, 7, 0.2)["ret"]
        first = sign * 0.1 * 0.1
        eq0 = 1 - 0.4 * 0.001
        assert r[1] == pytest.approx(first / eq0, rel=1e-4)
        # 다음 날 명목액은 0.1 이 아니라 0.11 이다
        assert r[2] == pytest.approx(sign * 0.11 * 0.1 / (eq0 + first), rel=1e-4)
