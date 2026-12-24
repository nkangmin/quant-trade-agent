"""거래소 간 펀딩 스프레드 실험실: 인과성, 다리 부호·펀딩 손익, 비용. 네트워크 없음."""
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import xvenue_funding_lab as lab  # noqa: E402

N = 90


def panel(b_fund, y_fund, noise: float = 0.0, syms: int = 6) -> dict:
    rng = np.random.default_rng(1)
    dates = [(date(2022, 1, 1) + timedelta(i)).isoformat() for i in range(N)]
    out = {"dates": dates, "symbols": [f"S{j}USDT" for j in range(syms)]}
    for tag, f in (("b", b_fund), ("y", y_fund)):
        out[f"{tag}_close"] = 100 * np.cumprod(1 + noise * rng.standard_normal((N, syms)), axis=0)
        out[f"{tag}_qv"] = np.full((N, syms), 1e6)
        out[f"{tag}_fund"] = np.broadcast_to(np.asarray(f, float), (N, syms)).copy()
    return out


def test_leg_signs_and_funding_received():
    p = panel(0.001, 0.0)   # Binance 가 높다 -> Binance 숏, Bybit 롱
    ok = np.ones((N, 6), dtype=bool)
    w = lab.target_weights(p, ok, 70, 7, 10, np.zeros(6))
    assert (w < 0).all() and w.sum() == pytest.approx(-lab.LEG)
    assert (lab.target_weights(panel(0.0, 0.001), ok, 70, 7, 10, np.zeros(6)) > 0).all()
    res = lab.simulate(p, 7, 10)
    # 가격 고정: 둘째 날 수익 = 0.5 명목 x 0.001 (명목 0.5, 자본은 첫날 비용·펀딩 뒤 0.9995)
    assert res["ret"][1] == pytest.approx(0.0005 / (1 - 0.001 + 0.0005), rel=1e-6)
    assert res["stats"]["ann_price"] == 0


def test_price_pnl_uses_venue_difference():
    p = panel(0.001, 0.0)
    t = lab.start_index(p) + 2
    p["y_close"][t:] *= 1.02   # 롱 다리(Bybit)만 오른다
    base = lab.simulate(panel(0.001, 0.0), 7, 10)["ret"]
    diff = lab.simulate(p, 7, 10)["ret"] - base
    assert diff[1] == pytest.approx(0.5 * 0.02, rel=0.01)


def test_cost_charged_on_both_legs():
    res = lab.simulate(panel(0.001, 0.0), 7, 10)
    double = lab.simulate(panel(0.001, 0.0), 7, 10, cost_mult=2.0)
    # 진입: 다리 합 1.0 x 10bp. 첫 수익 = 펀딩 0.0005 - 0.001 (비용 뒤 자본 기준 명목)
    assert res["ret"][0] == pytest.approx(0.0005 - 0.001, abs=1e-6)
    assert double["ret"][0] == pytest.approx(0.0005 - 0.002, abs=2e-6)


def test_entry_and_keep_thresholds():
    p = panel(0.07 / 365, 0.0)
    ok = np.ones((N, 6), dtype=bool)
    assert not lab.target_weights(p, ok, 70, 7, 10, np.zeros(6)).any()
    assert (lab.target_weights(p, ok, 70, 7, 10, -np.ones(6)) < 0).all()
    assert not lab.target_weights(p, ok, 70, 7, 10, np.ones(6)).any()   # 부호 반대는 유지하지 않는다
    assert (lab.target_weights(panel(0.001, 0.0), ok, 70, 7, 2, np.zeros(6)) != 0).sum() == 2


def test_forced_exit_and_shock():
    p = panel(0.001, 0.0)
    t = lab.start_index(p) + 3
    p["y_qv"][t:, 0] = 0
    res = lab.simulate(p, 7, 10)
    shocked = lab.simulate(p, 7, 10, shock=0.2)
    assert res["stats"]["forced_exits"] == 1
    assert shocked["ret"][2] < res["ret"][2] - 0.01


def test_causality_truncated_panel():
    rng = np.random.default_rng(3)
    p = panel(rng.normal(0, 0.001, (N, 6)), rng.normal(0, 0.001, (N, 6)), noise=0.02)
    p["y_qv"][80:, 1] = 0
    full = lab.simulate(p, 3, 10)["ret"]
    cut = {k: (v if k == "symbols" else v[:75]) for k, v in p.items()}
    short = lab.simulate(cut, 3, 10)["ret"]
    assert np.array_equal(short, full[:len(short)])


def test_delisted_coverage_gate():
    days = {f"2022-01-{d:02d}": (1.0, 1.0, 0.0, 3) for d in range(1, 21)}
    assert lab.delisted_coverage({"A": ["2022-01-01", "2022-01-20"]}, {"A": days})["survivorship_free"]
    assert not lab.delisted_coverage({"A": ["2022-01-01", "2022-03-01"]}, {"A": days})["survivorship_free"]
    assert not lab.delisted_coverage({"A": ["2022-01-01", "2022-01-20"]}, {})["survivorship_free"]
    assert not lab.delisted_coverage({}, {})["survivorship_free"]


def test_klines_walk_past_empty_windows(monkeypatch):
    day = 86_400_000
    bars = [[str(i * day)] for i in range(10, 30)]   # 일찍 끝난 심볼
    monkeypatch.setattr(lab, "api", lambda e, start, end, **k: {
        "list": [b for b in bars if start <= int(b[0]) <= end]})
    assert lab.klines("X", 0, 2000 * day) == bars


def test_fetch_symbol_books_midnight_settlement_to_prior_day_once(monkeypatch, tmp_path):
    """00:00 정산은 전날에 붙고, 같은 타임스탬프는 한 번만 센다."""
    import xvenue_funding_lab as x
    day = 86_400_000
    t0 = 1_700_006_400_000  # 2023-11-15 00:00 UTC
    bars = [[str(t0 + i * day), "1", "1", "1", "100", "1", "5"] for i in range(2)]
    stamps = [t0 + day, t0 + day, t0 + day + day // 3]
    rows = [{"fundingRateTimestamp": str(s), "fundingRate": "0.001"} for s in stamps]
    monkeypatch.setattr(x, "CACHE", tmp_path)
    monkeypatch.setattr(x, "klines", lambda *a: bars)
    monkeypatch.setattr(x, "paged", lambda *a: rows)
    days = x.fetch_symbol("AAAUSDT", t0, t0 + 2 * day)["days"]
    assert days["2023-11-15"][2:] == [0.001, 1]
    assert days["2023-11-16"][2:] == [0.001, 1]
