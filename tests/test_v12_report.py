"""M6.2: 보고서의 '포워드·프론티어리스크' 절. 오프라인, tmp_path 자료만."""
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import forward_tracker as ft  # noqa: E402
import institutional_report as ir  # noqa: E402

TITLE = "포워드·프론티어리스크"


def _ledger(data, dates):
    path = data / "research" / "forward_ledger.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    prev, rows = ft.GENESIS, []
    for day in dates:
        rec = {"date": day, "prev": prev, "missed_days": 0, "tbill": 0.0001, "spy": 0.0, "qqq": 0.0, "proxy": {"net": 0.0},
               "flags": {}, "h0014": {"net": 0.001, "daily": [0.001], "margin_estimate": 0.1, "loss_estimate": 0.01}}
        rec["hash"] = prev = ft._hash(rec)
        rows.append(rec)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    path.with_suffix(".head").write_text(f"{len(rows)} {prev}")
    return path


def _inputs(data):
    (data / "portfolio_opt.json").write_text(json.dumps({"ts": "2026-12-23T00:00:00Z", "diagnostics": {
        "drawdown_cushion": {"available": True, "multiplier": 0.8, "drawdown": 0.03},
        "tail_dependence": {"AAA": {"student_t": {"lambda_L": 0.31, "with": "BBB"}}},
        "jump_ratio": {"AAA": 0.12, "BBB": None}, "conformal_width": {"AAA": 0.045}}}), encoding="utf-8")
    (data / "research").mkdir(exist_ok=True)
    (data / "research" / "alpha_lab_v5_result.json").write_text(json.dumps({"ts": "2026-12-23T23:57:16", "holdout_reused": True, "hypotheses": {
        "S1": {"label": "S1", "name": "가설", "skipped": False, "primary_stats": {"net_1x": {"sharpe": 0.57, "mdd": -0.15}},
               "gauntlet": {"passed": False, "checks": {"dsr": {"value": 0.0046}}}}}}), encoding="utf-8")


def test_values_appear_in_every_format(tmp_path):
    _inputs(tmp_path)
    _ledger(tmp_path, ["2026-12-21", "2026-12-22", "2026-12-28"])
    x = ir.frontier_inputs("2026-12-23", tmp_path)
    d = ir.build_daily("2026-12-23", {}, [], extras={"frontier": x})
    md, html, tg = ir.render_markdown(d), ir.render_html(d), ir.render_telegram(d)
    assert x["forward"]["day"] == 2                      # 평가일 뒤 기록은 뺀다
    for text in (md, html):
        assert TITLE in text and "Day 2/60 · 표본부족" in text
        assert "0.31 (BBB)" in text and "12.0%" in text and "4.5%" in text and "0.80" in text
        assert "DSR" in text and "PSR" not in text and "lambda_L" not in text
    assert "포워드 Day 2/60 · 표본부족 / GZ 배수 0.80" in tg and "주인님" in tg and len(tg.splitlines()) <= 14
    z = zipfile.ZipFile(ir.render_xlsx(d, tmp_path / "r.xlsx"))
    assert TITLE in z.read("xl/workbook.xml").decode()
    assert "Day 2/60" in z.read(f"xl/worksheets/sheet{len(ir.SHEETS)}.xml").decode()


def test_missing_data_says_so(tmp_path):
    x = ir.frontier_inputs("2026-12-23", tmp_path)
    assert x["forward"] is None and x["diagnostics"] is None and x["lab"] is None
    blocks = ir._frontier_blocks(x)
    assert [b["rows"][0][1] for b in blocks] == [ir.NA_MISSING] * 3
    assert f"포워드 {ir.NA_MISSING} / GZ 배수 {ir.NA_MISSING}" == ir._frontier_line(x)


def test_unavailable_cushion_is_not_reported_as_one():
    fr = {"diagnostics": {"drawdown_cushion": {"available": False, "multiplier": 1.0}}}
    assert ir._frontier_line(fr).endswith(f"GZ 배수 {ir.NA_MISSING}")


def test_broken_ledger_keeps_report(tmp_path):
    path = _ledger(tmp_path, ["2026-12-21", "2026-12-22"])
    path.write_text(path.read_text().replace('"spy": 0.0', '"spy": 0.5', 1))
    x = ir.frontier_inputs("2026-12-23", tmp_path)
    d = ir.build_daily("2026-12-23", {}, [], extras={"frontier": x})
    assert "장부 오류" in ir.render_markdown(d) and "장부 오류" in ir.render_telegram(d)


def test_period_report_and_brief(tmp_path, monkeypatch):
    monkeypatch.setattr(ir, "DATA", tmp_path)
    _ledger(tmp_path, ["2026-12-21"])
    sent = []
    ir.deliver("2026-12-24", send=True, send_fn=lambda s, *a, **k: sent.append(s), doc_fn=lambda *a, **k: None,
               outdir=tmp_path / "out")
    weekly = (tmp_path / "out" / "2026-12-24_weekly.md").read_text(encoding="utf-8")
    assert TITLE in weekly and "Day 1/60" in weekly
    assert any("Day 1/60" in s for s in sent)
