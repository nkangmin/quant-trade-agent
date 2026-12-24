"""서로 독립인 AR(1) 두 계열에서 causal_stats 가 거짓 인과를 내는 비율.

판정 규칙(고정, 결과에 맞춰 바꾸지 말 것), 명목 5%:
- DML: |theta/se| > 1.96.
- CCM 곡선 규칙(참고): 최대 라이브러리 상관 > 0.1 이고 수렴 증가분 > 0.05 (양방향).
- 모듈 판정 규칙: 순환이동 대조 p <= 0.05 (DML 'p', CCM 'p_x_to_y'/'p_y_to_x').
허용 상한은 참 비율이 5% 일 때의 이항 99% 분위수다.
strict xfail 은 확인된 결함의 기록이다. 모듈이 고쳐져 통과하면 실패로 알려 준다.
"""
import numpy as np
import pytest
from scipy.stats import binom

from quant_core import causal_stats as cs

N = 500


def _ar(rng, n, phi, burn=200):
    e = rng.standard_normal(n + burn)
    x = np.zeros(n + burn)
    for t in range(1, n + burn):
        x[t] = phi * x[t - 1] + e[t]
    return x[burn:]


def _check(label, hits, trials):
    rate = hits / trials
    print(f"{label}: 거짓 양성률 {rate:.1%} ({hits}/{trials})")
    assert rate <= binom.ppf(0.99, trials, 0.05) / trials, f"{label}: {rate:.1%}"


def _known(reason):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)


@pytest.mark.parametrize("phi,controls", [
    (0.0, "noise"), (0.0, "lags"), (0.5, "noise"), (0.5, "lags"),
    (0.95, "noise"),  # 9.0% (18/200): 상한에 딱 걸쳐 통과, 명목 5% 보다 과대. 판정은 p 로 한다
    (0.95, "lags"),
])
def test_dml_false_positive_rate(phi, controls):
    hits = 0
    for seed in range(200):
        rng = np.random.default_rng(seed)
        x, y = _ar(rng, N + 1, phi), _ar(rng, N + 1, phi)
        noise = rng.standard_normal((N, 1))
        X = noise if controls == "noise" else np.column_stack([y[:-1], x[:-1]])
        res = cs.dml_partial_linear(y[1:], x[1:], X)
        hits += abs(res["theta"] / res["se"]) > 1.96
    _check(f"DML phi={phi} {controls}", int(hits), 200)


@pytest.mark.parametrize("phi", [
    0.0, 0.5, pytest.param(0.95, marks=_known("곡선 규칙은 거짓 양성 28% (28/100). 판정은 p 로 한다")),
])
def test_ccm_false_positive_rate(phi):
    hits = 0
    for seed in range(50):
        rng = np.random.default_rng(seed)
        res = cs.convergent_cross_mapping(_ar(rng, N, phi), _ar(rng, N, phi), E=3, n_samples=10)
        for key in ("x_to_y", "y_to_x"):
            hits += res[key][-1] > 0.1 and res[key][-1] - res[key][0] > 0.05
    _check(f"CCM phi={phi}", int(hits), 100)


@pytest.mark.parametrize("phi,controls", [(0.0, "noise"), (0.95, "noise"), (0.95, "lags")])
def test_dml_shift_p_false_positive_rate(phi, controls):
    hits = 0
    for seed in range(200):
        rng = np.random.default_rng(seed)
        x, y = _ar(rng, N + 1, phi), _ar(rng, N + 1, phi)
        noise = rng.standard_normal((N, 1))
        X = noise if controls == "noise" else np.column_stack([y[:-1], x[:-1]])
        hits += cs.dml_partial_linear(y[1:], x[1:], X)["p"] <= 0.05
    _check(f"DML p phi={phi} {controls}", int(hits), 200)


@pytest.mark.parametrize("phi", [0.0, 0.95])
def test_ccm_shift_p_false_positive_rate(phi):
    hits = 0
    for seed in range(50):
        rng = np.random.default_rng(seed)
        res = cs.convergent_cross_mapping(_ar(rng, N, phi), _ar(rng, N, phi), E=3, n_samples=1)
        hits += (res["p_x_to_y"] <= 0.05) + (res["p_y_to_x"] <= 0.05)
    _check(f"CCM p phi={phi}", int(hits), 100)


def test_ccm_shared_seasonality_needs_period():
    """공통 계절성만 있는 독립 두 계열: 기본 대조는 속고, period 를 주면 걸러진다."""
    from quant_core.causal_stats import convergent_cross_mapping as ccm
    naive = seasonal = 0
    for s in range(8):
        r = np.random.default_rng(s)
        season = np.sin(2 * np.pi * np.arange(200) / 21)
        x, y = (season + 0.5 * r.standard_normal(200) for _ in range(2))
        naive += ccm(x, y, n_samples=1, seed=s)["p_x_to_y"] < 0.05
        seasonal += ccm(x, y, n_samples=1, seed=s, period=21)["p_x_to_y"] < 0.05
    assert naive >= 6 and seasonal <= 2, (naive, seasonal)
