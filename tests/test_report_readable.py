"""보고서에 원시 JSON 이 새지 않는지, 기간 텔레그램·서한 장부 표기 회귀 테스트."""
import io
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import client_comms  # noqa: E402
import institutional_report as ir  # noqa: E402
import letter  # noqa: E402

TEL = {"transfer_entropy": {"links": [{"src": "NVDA", "dst": "QQQ", "te": 0.055}, {"src": "SPCX", "dst": "QQQ", "te": 0.073}], "vix_close": 18},
       "llm_usage": {"gemini": {"calls": 1, "ok": 0, "fail": 1, "timeouts": 1, "by_model": {"m": 1}}},
       "vetoes_today": [{"symbol": "AAA", "why": ["손절 없음"]}],
       "alpha_dsl_stats": {"total": 2, "shadow": 1, "failed": 1, "items": [
           {"id": "H2", "status": "rejected", "causal_ok": False, "formula": "rank(volume)", "ast": {"op": "rank"}},
           {"id": "H1", "status": "shadow", "causal_ok": True, "formula": "ts_mean(close, 5)", "ast": {"op": "ts_mean"}, "scores": {"ic": 0.1}}]}}


def _no_json(text):
    for bad in ('{"', "{'", '["', '"links"', "by_model", "&quot;"):
        assert bad not in text, bad


def test_daily_report_has_no_raw_json(tmp_path):
    d = ir.build_daily("2026-12-18", {}, [], telemetry=TEL)
    md, ht = ir.render_markdown(d), ir.render_html(d)
    x = ir.render_xlsx(d, tmp_path / "a.xlsx")
    with zipfile.ZipFile(io.BytesIO(x.read_bytes())) as z:
        xl = "".join(z.read(n).decode() for n in z.namelist() if n.startswith("xl/worksheets/"))
    _no_json(md), _no_json(ht)
    assert '{"' not in xl and "by_model" not in xl
    assert "SPCX → QQQ (0.073), NVDA → QQQ (0.055)" in md
    assert "Gemini: 호출 1 · 성공 0 · 실패 1 · 시간초과 1" in md
    assert "전체 2건 · 그림자 1건 · 기각 1건" in md
    assert "| H1 | 그림자 | 통과 | ts_mean(close, 5) |" in md and md.index("| H1 |") < md.index("| H2 |")


def test_missing_values_are_na():
    assert ir._te_text({"links": []}) == ir._te_text(None) == ir._usage_text({}) == ir.NA
    text = client_comms.render_period_telegram({"kind": "weekly", "title": "주간 메모 x", "metrics": {"n_days": 0}})
    for label in ("기간 수익률", "최대 낙폭(MDD)", "연율 변동성", "국면 전환"):
        assert f"{label} 자료 없음" in text


def test_period_telegram_numbers():
    text = client_comms.render_period_telegram({"title": "월간 서한", "metrics": {"n_days": 21, "cum": 0.012, "mdd": -0.034, "vol": 0.15},
                                                "regime_transitions": 2, "regime_rows": [["d", "BULL", 0.7]] * 3, "book": "모의"})
    for x in ("주인님", "모의 운용", "+1.20%", "-3.40%", "15.00%", "2회 (관측 3일)", "표본 경고", client_comms.DISCLAIMER):
        assert x in text


def test_main_weekly_sends_brief(monkeypatch):
    sent = []
    m = {"title": "주간 메모 x", "metrics": {"n_days": 0}}
    monkeypatch.setattr(ir, "_build_period_report", lambda *a: (m, []))
    monkeypatch.setattr(ir, "_send", lambda summary, *a: sent.append(summary))
    assert ir.main(["weekly", "--date", "2026-12-18"]) == 0
    assert "주인님" in sent[0] and "첨부를 확인해 주십시오." in sent[0] and "기간 수익률" in sent[0]


def test_letter_book_label(monkeypatch):
    def build(**kw):
        return letter.build({"cash_usd": 1.0, "positions": {}}, {}, {}, [], **kw)
    assert "모의 운용 · USD" in build(paper=True) and "실전 운용 · USD" in build(paper=False)
    assert "모의" not in build(paper=False)
    monkeypatch.setenv("PAPER_TRADING", "False")
    assert "실전 운용 · USD" in build()


def test_letter_failover_notice(monkeypatch):
    monkeypatch.setattr(letter.common, "load_json", lambda p, d=None: {"active": True} if Path(p).name == "handover.json" else d)
    text = letter.build({"cash_usd": 1.0, "positions": {}}, {}, {}, [])
    assert "Antigravity Pro 잔량 부족으로 Gemini API / Claude 대체 경로가 가동 중입니다." in text
