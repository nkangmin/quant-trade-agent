"""VETO 감사 기록과 일일 보고 중복 방지 (오프라인)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import execute_order  # noqa: E402
import session  # noqa: E402
import trade_journal  # noqa: E402


def test_broker_veto_is_journaled(monkeypatch):
    monkeypatch.setattr(execute_order, "load_env", lambda: None)
    out = execute_order.run({"orders": [{"ticker": "ES=F", "side": "BUY", "qty": 1, "limit_price": 5000}]})
    rows = [json.loads(x) for x in trade_journal.log_path().read_text(encoding="utf-8").splitlines()]
    assert out["verdict"]["guard"] == "broker"
    assert [(r["status"], r["ticker"]) for r in rows] == [("VETO", "ES=F")]


def test_same_day_restart_after_close_does_not_resend_report(monkeypatch):
    sent = []
    monkeypatch.setattr(session, "_script", lambda *a, **k: None)
    monkeypatch.setattr(session, "notify", lambda *a, **k: None)
    monkeypatch.setattr(session.log_step, "stage", lambda *a, **k: None)
    monkeypatch.setattr(session, "_calibrate_step", lambda: None)
    monkeypatch.setattr(session, "_institutional_step", lambda send: sent.append(1) or ["report"])
    monkeypatch.setattr(session.common, "add_lesson", lambda *a, **k: [])
    session.write(active=True, start_equity=1000)
    session.finalize("정규장 마감")
    session.finalize("개장 전 종료")
    assert len(sent) == 1
