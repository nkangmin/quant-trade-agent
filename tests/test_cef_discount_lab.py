import numpy as np

import cef_discount_lab as lab


def _data(n=600, k=40, seed=1):
    rng = np.random.default_rng(seed)
    nav = 10 * np.cumprod(1 + rng.normal(0, 0.005, (n, k)), axis=0)
    close = nav * (1 + rng.normal(-0.05, 0.02, (n, k)))
    return close, nav


def test_signals_and_simulation_are_causal():
    close, nav = _data()
    ret, _ = lab.returns_from(close)
    for window in (252, 0):
        score, ok = lab.signals(close, nav, window)
        cut_score, cut_ok = lab.signals(close[:450], nav[:450], window)
        np.testing.assert_allclose(score[:450], cut_score, equal_nan=True)
        assert (ok[:450] == cut_ok).all()
        full = lab.simulate(score, ok, ret, 252)["book"]
        part = lab.simulate(cut_score, cut_ok, ret[:450], 252)["book"]
        np.testing.assert_allclose(full[:len(part)], part)


def test_signal_day_return_is_not_earned():
    k = 40
    score = np.tile(np.arange(k, dtype=float), (10, 1))
    ok = np.ones((10, k), bool)
    ret = np.zeros((10, k))
    ret[:3, 0] = 0.3                       # 신호일(1)·체결일(2)까지의 급등은 얻지 못한다
    out = lab.simulate(score, ok, ret, start=1)
    assert out["book"].max() <= 0.0
    assert out["book"][0] < 0.0            # 진입 비용


def test_bad_jump_is_zeroed_and_counted():
    ret, bad = lab.returns_from(np.array([[10.0], [np.nan], [11.0], [30.0]]))
    assert bad == 1 and ret[3, 0] == 0.0
    assert abs(ret[2, 0] - 0.1) < 1e-12
