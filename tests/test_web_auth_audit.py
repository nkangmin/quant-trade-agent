"""M7-R2 감사 회귀: 계정 변경 시 세션 무효, 잠금 키 공백, 손상 장부 정지."""
import json

import pytest

import common
import dashboard_auth
import web_control

PW = "pw-long-enough-1"


def test_session_dies_on_password_change_and_remove(tmp_path):
    p = tmp_path / "accounts_tmp.json"
    dashboard_auth.add_admin("alice", PW, p)
    s = dashboard_auth.Sessions(stamp=lambda u: dashboard_auth.stamp(u, p))
    tok = s.login_ok("ip", "alice")
    assert s.get(tok) == "alice"
    dashboard_auth.add_admin("alice", PW + "x", p, replace=True)
    assert s.get(tok) is None
    tok = s.login_ok("ip", "alice")
    dashboard_auth.remove_admin("alice", p)
    assert s.get(tok) is None


def test_lock_key_ignores_spaces():
    s = dashboard_auth.Sessions()
    for _ in range(dashboard_auth.FAIL_LIMIT):
        s.fail("ip", "alice")
    assert s.locked("ip", " Alice ") > 0


def test_halt_reports_corrupt_ledger_but_halts_others(tmp_path, monkeypatch):
    monkeypatch.setattr(web_control, "DATA", tmp_path)
    good, bad = web_control.STATE_FILES
    (tmp_path / good).write_text(json.dumps(common.default_state()), encoding="utf-8")
    (tmp_path / bad).write_text("{broken", encoding="utf-8")
    with pytest.raises(web_control.Refused):
        web_control.set_halt(True)
    assert common.load_state(tmp_path / good)["emergency_halt"] is True
