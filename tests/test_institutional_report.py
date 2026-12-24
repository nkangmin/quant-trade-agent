import io
import math
import re
import socket
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import institutional_report as ir  # noqa: E402


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network call")
    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(socket, "create_connection", boom)


def make_nav(n, seed=1):
    rng = np.random.default_rng(seed)
    r = rng.normal(0.0008, 0.01, n)
    e = 1000 * np.cumprod(np.r_[1, 1 + r])
    return [{"date": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}", "equity": float(x)} for i, x in enumerate(e)], r


def inputs(n):
    nav, r = make_nav(n)
    state = {"cash_usd": 700.0, "last_prices": {"AAA": 110.0, "BBB": 50.0},
             "positions": {"AAA": {"qty": 2, "avg_price": 100.0, "stop_loss": 95.0, "target": 125.0, "model_family": "momentum",
                                   "falsification_trigger": "<script>alert(1)</script>"},
                           "BBB": {"qty": 1, "avg_price": 55.0}}}
    trades = [{"ticker": "AAA", "side": "SELL", "realized_pnl": 20.0, "fee": 0.1}, {"ticker": "BBB", "side": "SELL", "realized_pnl": -10.0, "fee": 0.1},
              {"ticker": "AAA", "side": "SELL", "realized_pnl": 5.0, "fee": 0.1}]
    bm = {"QQQ": list(r * 0.8 + 0.0001), "SPY": list(r * 0.5), "shadow": list(r * 0.9)}
    tel = {"regime_posterior": {"BULL": 0.7, "SIDEWAYS": 0.3}, "jsd_mean": 0.12, "jsd_by_symbol": {"AAA": 0.1},
           "rmt": {"absorption_ratio": 0.4, "effective_rank": 3.2}, "hypotheses": {"generated": 5, "rejected": 3, "passed": 1, "shadow": 1, "promoted": 0},
           "model_scores": {"hmm": {"brier": 0.2, "logloss": 0.6, "bss": 0.1, "n": 40}}, "vetoes_today": ["AAA: 손실 예산"], "vix": 18.5}
    anip = {"symbols": {"AAA": {"stress_multiplier": 0.5, "kelly": 0.1}, "BBB": {"stress_multiplier": 1.0, "kelly": 0.0}}}
    return nav, state, trades, bm, tel, anip


def build(n, **kw):
    nav, state, trades, bm, tel, anip = inputs(n)
    return ir.build_daily("2026-03-10", state, nav, trades, bm, tel, anip, **kw), nav


def test_sections_and_sample_warning():
    for n, warn in ((30, True), (90, False)):
        d, _ = build(n)
        md = ir.render_markdown(d)
        for i, t in enumerate(ir.SECTIONS, 1):
            assert f"## {i}. {t}" in md
        assert ("표본 경고" in md) is warn
        assert "미귀속" in md  # BBB has no model_family
        assert d["sample_warning"] is warn


def test_metrics_hand_calculated():
    navs = [100, 110, 99, 108.9, 98.01, 107.811]
    d = ir.build_daily("2026-03-10", {"cash_usd": 1, "positions": {}}, navs, [], {})
    r = [navs[i] / navs[i - 1] - 1 for i in range(1, 6)]
    mu = sum(r) / 5
    sd = math.sqrt(sum((x - mu) ** 2 for x in r) / 4)
    p = d["perf"]
    assert p["mdd"] == pytest.approx(98.01 / 110 - 1)
    assert p["sharpe"] == pytest.approx(mu / sd * math.sqrt(252))
    ann = (107.811 / 100) ** (252 / 5) - 1
    assert p["calmar"] == pytest.approx(ann / abs(98.01 / 110 - 1))
    assert p["day"] == pytest.approx(0.1)
    assert p["loss_budget_used"] == 0.0
    d2 = ir.build_daily("x", {}, [100, 98], [], {})
    assert d2["perf"]["loss_budget_used"] == pytest.approx(0.02 / 0.028)
    assert d2["perf"]["var95"] is None and d2["perf"]["evt"] is None
    assert "산출불가" in ir.render_markdown(d2)


def test_trade_stats_and_attribution():
    d, _ = build(90)
    t = d["trades"]
    assert t["win_rate"] == pytest.approx(2 / 3) and t["profit_factor"] == pytest.approx(2.5) and t["payoff"] == pytest.approx(12.5 / 10)
    assert d["attribution"]["market"]["benchmark"] == "QQQ"
    assert d["attribution"]["market"]["beta"] == pytest.approx(1 / 0.8, rel=1e-6)
    assert d["attribution"]["by_family"]["momentum"] == pytest.approx(45.0)
    assert d["attribution"]["by_family"]["미귀속"] == pytest.approx(-10 - 5)
    assert [r["shock"] for r in d["stress"]["rows"]] == [-0.05, -0.10, -0.20]
    assert sum(x["risk_contrib"] for x in d["positions"]) == pytest.approx(1.0)


def test_html_escape_xlsx_telegram_no_nan():
    d, _ = build(90)
    h = ir.render_html(d)
    assert "<script>" not in h and "&lt;script&gt;" in h
    assert "http://" not in h and "https://" not in h
    tg = ir.render_telegram(d)
    assert 10 <= len(tg.splitlines()) <= 14 and "주인님" in tg and "TCA" in tg and "평가일" in tg
    assert not re.search(r"\bnan\b|\binf\b", ir.render_markdown(d) + tg, re.I)


def test_write_all_xlsx_nine_sheets(tmp_path):
    d, _ = build(90)
    files = ir.write_all(d, tmp_path)
    assert files["md"].name == "2026-03-10_daily.md" and files["html"].exists()
    z = zipfile.ZipFile(io.BytesIO(files["xlsx"].read_bytes()))
    sheets = [n for n in z.namelist() if n.startswith("xl/worksheets/sheet")]
    assert len(sheets) == 11


def test_missing_inputs_graceful_and_period():
    d = ir.build_daily("2026-03-10", {}, [], None, None, mode="live")
    md = ir.render_markdown(d)
    assert "자료 없음" in md and "실전" in md and "표본 경고" in md
    nav, *_ = inputs(60)
    w = ir.build_weekly_memo("2026-03-10", nav, [{"date": "a", "regime_posterior": {"BULL": 0.6, "BEAR_CRASH": 0.4}},
                                               {"date": "b", "regime_posterior": {"BEAR_CRASH": 0.8, "BULL": 0.2}}], {"generated": 4, "passed": 1, "rejected": 3})
    md = ir.render_period_markdown(w)
    assert "전환" in md and "BEAR_CRASH 20%" in md
    assert "&lt;b&gt;" in ir.render_period_html(ir.build_monthly_letter("d<b>", nav))


def test_tear_sheet_masthead_kpis_timeline_and_brief_items():
    nav, state, trades, bm, tel, anip = inputs(30)
    rows = [{"date": "2026-02-01", "regime_posterior": {"BULL": 0.6, "SIDEWAYS": 0.4}}, {"date": "2026-02-02", "regime_posterior": {"BULL": 0.5, "SIDEWAYS": 0.5}}]
    d = ir.build_daily("2026-03-10", state, nav, trades, bm, tel, anip, extras={"pod": "micro", "regime_history": rows, "tca_rows": [{"total_tca_bps": 3.0}]})
    assert d["regime_rows"] == [["2026-02-01", "BULL", 0.6]]      # 균등 확률(모름)은 제외
    h, tg = ir.render_html(d), ir.render_telegram(d)
    assert "대외비 · 주인님 전용" in h and "평가일 2026-03-10" in h and h.count('<div class="kpi') - h.count('<div class="kpis') == 8
    assert "일별 국면 타임라인" in h and h.count("<svg") == 4 and "단타" in tg and "평균 3.0bps (1건 누적)" in tg
    empty = ir.render_html(ir.build_daily("2026-03-10", {}, [], None, None))
    assert empty.count("<svg") == 0 and ir.NA_PREOP in empty and ir.NA_MISSING in empty
    halted = ir.build_daily("2026-03-10", {"emergency_halt": True}, nav)
    assert len(ir.render_telegram(halted).splitlines()) == 11 and "비상 정지" in ir.render_telegram(halted)
