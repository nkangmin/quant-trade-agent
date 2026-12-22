import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_view  # noqa: E402


def test_empty_is_hold(tmp_path):
    r = research_view.build(tmp_path)
    assert r["verdict"] == "HOLD" and all(not d["exists"] for d in r["docs"])
    assert all(g["status"] == "UNVERIFIED" for g in r["gates"])


def test_ready_needs_all_docs(tmp_path):
    q = tmp_path / "docs" / "quant_research"
    q.mkdir(parents=True)
    (q / "verdict.json").write_text(json.dumps({"verdict": "READY_FOR_PAPER_RESEARCH", "gates": {"lineage": "PASS", "x": "bad"}}))
    assert research_view.build(tmp_path)["verdict"] == "HOLD"   # 문서 미작성이면 READY 불인정
    for key, *_ in research_view.DOCS:
        (q / f"{key}_2026-12-12.md").write_text("x")
    r = research_view.build(tmp_path)
    assert r["verdict"] == "READY_FOR_PAPER_RESEARCH" and r["gates"][0]["status"] == "PASS"


def test_bad_values_sanitized(tmp_path):
    (tmp_path / "data" / "research").mkdir(parents=True)
    (tmp_path / "data" / "research" / "hypotheses.json").write_text(json.dumps([{"id": "H1", "status": "WIN"}, "junk"]))
    (tmp_path / "data" / "experiments.jsonl").write_text('{"tried": 5, "passed": ["a"]}\nnot json\n')
    r = research_view.build(tmp_path)
    assert r["hypotheses"][0]["status"] == "HOLD" and len(r["hypotheses"]) == 1
    assert r["trials"] == {"runs": 1, "tried": 5, "passed": 1}


def test_status_any_case():
    f = research_view._status
    assert [f(x) for x in ("rejected", "Rejected", "REJECTED", "pass", "PROMOTED_PAPER", "??", None)] == [
        "REJECTED", "REJECTED", "REJECTED", "PASS", "PASS", "HOLD", "HOLD"]
