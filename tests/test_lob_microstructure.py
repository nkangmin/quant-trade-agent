import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from quant_core import lob_microstructure as lob  # noqa: E402


def _random_book(T=600, M=3, seed=0):
    g = np.random.default_rng(seed)
    mid = 100 + np.cumsum(g.integers(-1, 2, T))
    bp = mid[:, None] - 1 - np.arange(M)
    ap = mid[:, None] + 1 + np.arange(M)
    return bp, g.integers(1, 20, (T, M)), ap, g.integers(1, 20, (T, M))


def test_ofi_known_values_and_sign():
    e = lambda bp, bq, ap, aq: lob.level_ofi(*(np.array(x)[:, None] for x in (bp, bq, ap, aq)))[1, 0]
    assert e([10, 10], [5, 8], [11, 11], [4, 4]) == 3     # 매수 잔량 증가
    assert e([10, 10], [5, 5], [11, 11], [4, 9]) == -5    # 매도 잔량 증가
    assert e([10, 11], [5, 2], [12, 12], [4, 4]) == 2     # 매수호가 상승: 새 잔량 전체
    assert e([10, 9], [5, 2], [11, 11], [4, 4]) == -5     # 매수호가 하락: 이전 잔량 소멸
    assert e([10, 10], [5, 5], [11, 12], [4, 7]) == 4     # 매도호가 상승(소진)
    assert e([9, 9], [5, 5], [12, 11], [4, 7]) == -7      # 매도호가 하락
    f = lob.mlofi_features([[10], [10]], [[5], [8]], [[11], [11]], [[4], [4]], windows=(1,))
    assert f[1, 0] == pytest.approx(3 / 6)


def test_features_and_walk_forward_are_causal():
    book = _random_book()
    full = lob.mlofi_features(*book, windows=(1, 5))
    np.testing.assert_array_equal(lob.mlofi_features(*(x[:300] for x in book), windows=(1, 5)), full[:300])
    mid = (book[0][:, 0] + book[2][:, 0]) / 2
    a = lob.purged_walk_forward(full, mid, horizon=10, embargo=5)
    assert all(last_train + 10 < start - 5 for last_train, start in a["folds"])
    changed = mid.copy()
    start = a["folds"][1][1]
    changed[start + 10:] += np.arange(len(mid) - start - 10)   # 미래 교란
    b = lob.purged_walk_forward(full, changed, horizon=10, embargo=5)
    np.testing.assert_array_equal(a["pred"][:start + 10], b["pred"][:start + 10])


def test_ridge_oos_finds_planted_signal_only():
    book = _random_book(3000)
    X = lob.mlofi_features(*book, windows=(1,))
    g = np.random.default_rng(1)
    step = np.nan_to_num(X[:, 0]) * 0.5 + g.normal(0, 0.2, len(X))
    planted = np.concatenate([[0], np.cumsum(step)[:-1]])      # mid[t+1]-mid[t] = step[t]
    assert lob.purged_walk_forward(X, planted, 1)["r2_oos"] > 0.5
    noise = np.cumsum(g.normal(size=len(X)))
    assert lob.purged_walk_forward(X, noise, 1)["r2_oos"] < 0.02


def test_avellaneda_stoikov_known_values():
    r = lob.avellaneda_stoikov(s=100, q=2, tau=0.5, gamma=0.1, sigma=2, k=1.5)
    assert r["reservation"] == pytest.approx(99.6)
    assert r["spread"] == pytest.approx(0.2 + 20 * np.log(1 + 0.1 / 1.5))
    assert (r["bid"] + r["ask"]) / 2 == pytest.approx(r["reservation"])
    assert lob.avellaneda_stoikov(100, -2, 0.5, 0.1, 2, 1.5)["reservation"] > 100


def test_glt_matches_exact_asymptotic_solution():
    g, s, A, k, Q = 0.01, 0.3, 0.9, 0.3, 30
    q = np.arange(-Q, Q + 1)
    eta = A * (1 + g / k) ** -(1 + k / g)
    M = np.diag(k * g * s ** 2 / 2 * q ** 2.0) - eta * (np.eye(len(q), k=1) + np.eye(len(q), k=-1))
    f = np.abs(np.linalg.eigh(M)[1][:, 0])                      # GLT 정확 점근해
    for inv in (-3, 0, 4):
        i = inv + Q
        bid, ask = lob.glt_quotes(inv, Q, g, s, A, k)
        assert bid == pytest.approx(np.log1p(g / k) / g + np.log(f[i] / f[i + 1]) / k, rel=0.03)
        assert ask == pytest.approx(np.log1p(g / k) / g + np.log(f[i] / f[i - 1]) / k, rel=0.03)


def test_glt_skew_and_limits():
    args = (0.1, 0.5, 0.5, 1.0)
    b0, a0 = lob.glt_quotes(0, 3, *args)
    b2, a2 = lob.glt_quotes(2, 3, *args)
    assert b0 == pytest.approx(a0) and b2 > b0 and a2 < a0
    assert lob.glt_quotes(3, 3, *args)[0] is None and lob.glt_quotes(-3, 3, *args)[1] is None
    with pytest.raises(ValueError):
        lob.glt_quotes(4, 3, *args)


@pytest.mark.parametrize("latency", [0, 3])
def test_inventory_bound_even_if_quoter_ignores_it(latency):
    r = lob.simulate(lob.synthetic_tape(3000, 1, p_mo=0.45), lambda q: (1, 1), Q=2, latency=latency)
    assert r["max_abs_q"] <= 2 and r["fills"] > 0 and r["label"].startswith("SYNTHETIC")


def test_queue_position_and_fees():
    tape = {"side": np.array([-1, -1]), "reach": np.array([1, 1]), "size": np.array([2, 2]),
            "queue": np.array([[3, 3], [3, 3]]), "mid": np.array([100, 100, 100])}
    r = lob.simulate(tape, lambda q: (1, None), maker_fee=-0.002, taker_fee=0.003)
    assert r["fills"] == 1                                       # 2 <= 앞선 3, 다음 2 > 남은 1
    # 1틱 벌고, 리베이트 0.2, 청산 때 반스프레드 1.0 + taker 0.3
    assert r["pnl_usd"] == pytest.approx(1.0 + 0.2 - 1.0 - 0.3)
    one = {k: v[:1] if k != "mid" else v[:2] for k, v in tape.items()}
    assert lob.simulate(one, lambda q: (1, None))["fills"] == 0


def test_latency_and_adverse_selection_reduce_pnl():
    def mean(latency, adverse):
        rs = [lob.simulate(lob.synthetic_tape(3000, s, adverse=adverse), lambda q: (1, 1), latency=latency)
              for s in range(20)]
        return np.mean([r["pnl_usd"] for r in rs]), np.mean([r["markout_ticks"] for r in rs])

    base = mean(0, 0.2)
    slow, toxic = mean(5, 0.2), mean(0, 0.8)
    assert slow[0] < base[0] and toxic[0] < base[0]
    assert slow[1] < base[1] and toxic[1] < base[1]


def test_compare_is_labelled_synthetic():
    r = lob.compare_synthetic(seeds=range(3), n=1000)
    assert r["label"].startswith("SYNTHETIC") and r["glt"]["max_abs_q"] <= 5


@pytest.mark.parametrize("mid", [10000, 10001])
def test_half_tick_quotes_never_cross_at_mid(mid):
    tape = {"mid": np.full(3, mid), "side": np.array([1, -1]), "reach": np.array([0, 0]),
            "size": np.array([100, 100]), "queue": np.zeros((2, 2), dtype=int)}
    assert lob.simulate(tape, lambda q: (0.5, 0.5))["fills"] == 0
