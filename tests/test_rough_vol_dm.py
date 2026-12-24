import numpy as np

from scripts.quant_core.rough_vol import dm_test


def test_dm():
    g = np.random.default_rng(0)
    a = g.random(2000)
    assert dm_test(a, a) == {"t": 0.0, "p": 1.0}
    better = dm_test(a - 0.05 + g.normal(0, 0.1, 2000), a)
    assert better["t"] < 0 and better["p"] < 1e-6
    assert dm_test(a, a + g.normal(0, 0.1, 2000))["p"] > 0.01


def test_dm_hac_widens_for_autocorrelated_differences():
    g = np.random.default_rng(1)
    d = np.zeros(3000)
    for i in range(1, 3000):
        d[i] = 0.8 * d[i - 1] + g.normal()
    d += 0.3
    zero = np.zeros(3000)
    assert abs(dm_test(d, zero, lag=20)["t"]) < 0.6 * abs(dm_test(d, zero, lag=0)["t"])
