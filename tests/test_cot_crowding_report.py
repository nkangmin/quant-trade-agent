from datetime import date, timedelta

import numpy as np
import pandas as pd

import cot_crowding_report as r
import data_lake


def test_positioning_z_is_causal(tmp_path):
    days = [(date(2015, 1, 6) + timedelta(7 * i)).isoformat() for i in range(130)]
    rng = np.random.default_rng(0)
    for k, base in (("noncomm_long", 60), ("noncomm_short", 40), ("open_interest", 200)):
        rows = [(d, float(base + rng.integers(0, 20))) for d in days]
        data_lake.save_series(f"cot.ES.{k}", rows, data_lake.cot_available_at,
                              source="t", revision_bias=True, root=tmp_path)
    early = r.positioning_z("ES", days[100], root=tmp_path)
    full = r.positioning_z("ES", "2030-01-01", root=tmp_path)
    assert early.index.max() == pd.Timestamp(days[99])   # 100번째 보고는 당일엔 미공개
    np.testing.assert_allclose(early["z"].to_numpy(), full["z"].iloc[:len(early)].to_numpy())
    assert np.isfinite(full["z"].iloc[-1]) and (full["available_at"] > full.index).all()


def test_ic_helpers_find_planted_signal_and_reject_noise():
    rng = np.random.default_rng(0)
    z = rng.normal(size=400)
    ic, p = r.placebo_ic(z, -z + rng.normal(size=400))
    assert ic < -0.5 and p < 0.01
    assert r.placebo_ic(z, rng.normal(size=400))[1] > 0.05

    close = pd.Series(np.arange(1.0, 11.0), index=pd.bdate_range("2024-01-01", periods=10))
    fwd = r.forward_returns(close, ["2023-12-01", "2024-01-02", "2024-01-11"], horizon=2)
    # 1/2 공개 → 1/3 종가(3) 진입, 2일 뒤 5. 가격 시작 전·끝 부족은 NaN
    assert np.isnan(fwd[[0, 2]]).all() and fwd[1] == 5 / 3 - 1
