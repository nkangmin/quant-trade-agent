import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import common  # noqa: E402
import institutional_report as ir  # noqa: E402
import letter  # noqa: E402

STATE = {"cash_usd": 800.0, "last_prices": {"AAA": 100.0},
         "positions": {"AAA": {"qty": 2, "avg_price": 100.0, "falsification_trigger": {"price_below": 90}}}}


def test_letter_vix_is_clean_number_and_no_raw_dict():
    text = letter.build(STATE, {"vix": {"close": 18.5, "avg20": 20.0}}, {}, [], paper=True)
    assert "VIX 18.50\n" in text and "{" not in text
    assert "손절 미설정 · 목표 미설정" in text and "무효화 조건: price_below 90" in text
    for bad in (None, "-", "n/a", {}):
        assert "VIX 미설정" in letter.build(STATE, {"vix": bad}, {}, [], paper=True)
    assert "VIX 20.38\n" in letter.build(STATE, {"vix": "20.38 (+1.2%)"}, {}, [], paper=True)


def test_today_header_follows_environment_loader(monkeypatch, tmp_path):
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.delenv("PAPER_TRADING", raising=False)
    monkeypatch.setattr(common, "load_env", lambda: monkeypatch.setenv("PAPER_TRADING", "False"))   # 가짜 설정 로더
    monkeypatch.setattr(letter.trade_journal, "load", lambda d: [])
    monkeypatch.setattr(letter.modes, "get_pod", lambda *a: None)
    monkeypatch.setattr(letter.telemetry, "v5_inputs", lambda *a: {"tca_rows": []})
    monkeypatch.setattr(letter, "_benchmarks", lambda: [])
    assert "실전 운용 · USD" in letter.today(STATE, {}, {})


def test_report_bodies_have_no_raw_json_and_red_team_labels():
    d = ir.build_daily("2026-12-23", STATE, [], telemetry={"jsd_by_symbol": {}, "vetoes_today": [{"symbol": "AAA"}]})
    md, html = ir.render_markdown(d), ir.render_html(d).split("</style>")[1]
    assert "{" not in md and "{" not in html
    assert "Gemini JSD" not in md and "price_below 90" in md
    assert "JSD 평균 | 미" in md and "종목별 레드팀 JSD | 미" in md
