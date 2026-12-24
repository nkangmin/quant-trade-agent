import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import stress_monte_carlo as smc  # noqa: E402

W = [0.6, 0.4]
SIM = dict(paths=2000, horizon=120, seed=7)


def _returns(scale=0.02):
    return np.random.default_rng(1).standard_t(4, size=(400, 2)) * scale


def test_deterministic():
    r = _returns()
    assert smc.stress(W, r, **SIM) == smc.stress(W, r, **SIM)
    assert not np.array_equal(smc.simulate(W, r, **SIM), smc.simulate(W, r, **{**SIM, "seed": 8}))


def test_zero_vol_gives_zero_probability():
    out = smc.stress(W, np.full((100, 2), 0.001), **SIM)
    assert out["p_mdd_ge_15"] == out["p_daily_loss_le_2_5"] == out["p_any_daily_loss_in_path"] == 0.0
    assert out["median_time_under_water_days"] == 0.0
    assert out["safe_leverage"] == 1.0


def test_higher_leverage_not_safer():
    port = smc.simulate(W, _returns(), **SIM)
    res = [smc.metrics(port, lev) for lev in (0.25, 0.5, 1.0, 2.0)]
    for key in ("p_mdd_ge_15", "p_daily_loss_le_2_5", "p_any_daily_loss_in_path"):
        vals = [x[key] for x in res]
        assert vals == sorted(vals) and vals[-1] > vals[0]


def test_safe_leverage_meets_limits_and_cap():
    port = smc.simulate(W, _returns(), **SIM)
    lev = smc.safe_leverage(port, 0.05, 0.01)
    assert 0 < lev < 1
    at, above = smc.metrics(port, lev), smc.metrics(port, lev + 0.01)
    assert at["p_mdd_ge_15"] <= 0.05 and at["p_daily_loss_le_2_5"] <= 0.01
    assert above["p_mdd_ge_15"] > 0.05 or above["p_daily_loss_le_2_5"] > 0.01
    assert smc.safe_leverage(port, 1.0, 1.0) == 1.0


def test_crash_correlation_floor_is_psd():
    c = smc.crash_correlation(np.array([[1.0, -0.3], [-0.3, 1.0]]))
    assert np.isclose(c[0, 1], 0.9) and np.linalg.eigvalsh(c).min() >= 0


def test_cli_csv_with_date_column(tmp_path, capsys):
    path = tmp_path / "r.csv"
    rows = [f"d{i},{a},{b}" for i, (a, b) in enumerate(_returns())]
    path.write_text("date,AAA,BBB\n" + "\n".join(rows), encoding="utf-8")
    assert smc.main([str(path), "--weights", "BBB=0.4,AAA=0.6", "--paths", "200", "--horizon", "20"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["report_only"] and out["paths"] == 200


def test_split_nu_default_is_identical():
    r = _returns()
    nu = smc.calibrate(r)["nu"]
    base = smc.simulate(W, r, **SIM)
    for kw in ({"copula_nu": None, "marginal_nu": None}, {"copula_nu": nu},
               {"marginal_nu": nu}, {"copula_nu": nu, "marginal_nu": nu}):
        assert np.array_equal(base, smc.simulate(W, r, **SIM, **kw))


def test_split_nu_transform_continuous_and_separate():
    r = _returns()
    nu = smc.calibrate(r)["nu"]
    base = smc.simulate(W, r, **SIM)
    # 변환 경로가 항등에 수렴해야 한다(같은 난수)
    np.testing.assert_allclose(smc.simulate(W, r, **SIM, marginal_nu=nu + 1e-9), base, rtol=1e-6, atol=1e-10)
    # 코퓰라만 바꾸면 단일 자산 분포는 유지, 주변분포만 바꾸면 달라진다
    kw = dict(paths=20000, horizon=1, seed=3)
    one = [np.quantile(smc.simulate([1, 0], r, **kw, copula_nu=c, marginal_nu=5), 0.01) for c in (3, 50)]
    assert one[0] == pytest.approx(one[1], rel=0.1)
    tail = [np.quantile(smc.simulate([1, 0], r, **kw, copula_nu=5, marginal_nu=m), 0.001) for m in (3, 50)]
    assert tail[0] < tail[1]


@pytest.mark.parametrize("name", ["copula_nu", "marginal_nu"])
@pytest.mark.parametrize("bad", [2.0, float("nan"), float("inf")])
def test_split_nu_rejects_invalid(name, bad):
    with pytest.raises(ValueError):
        smc.simulate(W, _returns(), **SIM, **{name: bad})
