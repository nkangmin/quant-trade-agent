import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import cot_hedging_pressure_lab as lab  # noqa: E402

NAMES = list(lab.CONTRACTS)


def _data(n_weeks=90):
    rng = np.random.default_rng(1)
    asof = pd.date_range("2015-01-06", periods=n_weeks, freq="W-TUE")
    hp = pd.DataFrame(rng.uniform(-1, 1, (n_weeks, len(NAMES))), index=asof, columns=NAMES)
    dates = pd.bdate_range("2015-01-02", asof[-1] + pd.Timedelta(days=20))
    return dates, hp


def test_parse_sign_and_code_mapping():
    raw = pd.DataFrame({"CFTC Contract Market Code": [" 088691 ", "999999"],
                        "As of Date in Form YYYY-MM-DD": ["2020-01-07", "2020-01-07"],
                        "Commercial Positions-Long (All)": ["100", "1"],
                        "Commercial Positions-Short (All)": ["300", "1"]})
    out = lab.parse_cot([raw])
    assert out.loc["2020-01-07", "GLD"] == 0.5
    assert out.count().sum() == 1


def test_trade_is_next_monday_or_later():
    dates = pd.bdate_range("2024-01-01", "2024-03-01").drop(pd.Timestamp("2024-02-19"))
    hol = {pd.Timestamp("2024-02-19")}
    assert dates[lab.trade_index(pd.Timestamp("2024-01-23"), dates, hol)] == pd.Timestamp("2024-01-29")
    # 월요일 휴장이면 다음 거래일
    assert dates[lab.trade_index(pd.Timestamp("2024-02-13"), dates, hol)] == pd.Timestamp("2024-02-20")
    # 보고 주에 연방 휴일이 있으면 하루 더
    assert dates[lab.trade_index(pd.Timestamp("2024-02-20"), dates, {pd.Timestamp("2024-02-22")})] \
        == pd.Timestamp("2024-02-27")
    assert lab.trade_index(pd.Timestamp("2024-02-27"), dates, hol) is None


def test_delayed_reports_are_dropped():
    idx = pd.date_range("2017-01-03", "2019-06-25", freq="W-TUE")
    sig = lab.signal(pd.DataFrame(0.1, index=idx, columns=NAMES))
    assert not ((sig.index >= "2018-12-18") & (sig.index <= "2019-03-05")).any()


def test_weights_dollar_neutral_gross_one():
    w = lab.weights(np.arange(10.0))
    assert np.isclose(w.sum(), 0) and np.isclose(np.abs(w).sum(), 1)
    assert (w[-3:] > 0).all() and (w[:3] < 0).all() and (w[3:7] == 0).all()
    assert not lab.weights(np.array([1.0] * 5 + [np.nan] * 5)).any()


def test_prefix_invariance():
    dates, hp = _data()
    listed = np.ones((len(dates), len(NAMES)), bool)
    full = lab.targets(dates, hp, listed)
    assert any(np.abs(w).sum() > 0 for w in full.values())
    for t in (280, 330, 400):
        # 잘라낸 시점까지 공표된(금요일) 보고만 주어도 같다
        known = hp[hp.index + pd.Timedelta(days=3) <= dates[t - 1]]
        part = lab.targets(dates[:t], known, listed[:t])
        assert sorted(part) == [i for i in sorted(full) if i < t]
        assert all(np.array_equal(part[i], full[i]) for i in part)


def test_simulate_no_same_day_return_and_costs():
    ret = np.array([[0.10, -0.10], [0.02, -0.02]])
    w = np.array([0.5, -0.5])
    out = lab.simulate(ret, {0: w}, 1.0)["ret"]
    assert np.isclose(out[0], -lab.ONE_WAY)
    assert np.isclose(out[1], 0.02 - 0.5 * lab.BORROW / lab.ANN)
    assert np.isclose(lab.simulate(ret, {0: w}, 2.0)["ret"][0], -2 * lab.ONE_WAY)


def test_evaluate_reports_pbo_unavailable():
    dates, hp = _data(200)
    rng = np.random.default_rng(2)
    px = pd.DataFrame(100 * np.cumprod(1 + rng.normal(0, 0.01, (len(dates), len(NAMES))), axis=0),
                      index=dates, columns=NAMES)
    res = lab.evaluate(hp, px, prior=10)
    assert res["statistics"]["pbo"] is None and res["statistics"]["n_eff"] == 1
    assert res["verdict"] in ("RESEARCH_ONLY", "REJECTED")


def test_loss_beyond_evalue_bound_fails_gate():
    dates, hp = _data(200)
    px = pd.DataFrame(100.0, index=dates, columns=NAMES)
    listed = np.ones((len(dates), len(NAMES)), bool)
    tgt = lab.targets(dates, hp, listed)
    i = max(tgt)
    longs = np.array(NAMES)[tgt[i] > 0]
    px.loc[dates[i + 1]:, longs] = 60.0          # 매수 다리 -40% → 장부 -20%
    res = lab.evaluate(hp, px, prior=1)
    assert res["statistics"]["evalue"]["final"] is None and res["gates"]["evalue"] is False
