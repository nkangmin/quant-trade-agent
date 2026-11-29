import os
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import dashboard_auth as da  # noqa: E402


def test_add_verify_limits(tmp_path):
    p = tmp_path / "a.json"
    da.add_admin("Alice", "correct-horse-battery", p)
    da.add_admin("bob", "another-long-passphrase", p)
    with pytest.raises(ValueError):
        da.add_admin("carol", "third-admin-password!", p)
    with pytest.raises(ValueError):
        da.add_admin("alice", "correct-horse-battery", p)
    assert da.verify("alice", "correct-horse-battery", p)
    assert da.verify("ALICE", "correct-horse-battery", p)
    assert not da.verify("alice", "wrong-password-here", p)
    assert not da.verify("nobody", "correct-horse-battery", p)
    assert "correct-horse" not in p.read_text()
    if os.name == "posix":
        assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert da.remove_admin("bob", p) and not da.remove_admin("bob", p)


@pytest.mark.parametrize("u,pw", [("ab", "long-enough-password"), ("good_user", "short"), ("good_user", "aaaaaaaaaaaaaaaa"), ("bad user", "long-enough-password")])
def test_rejects_weak(tmp_path, u, pw):
    with pytest.raises(ValueError):
        da.add_admin(u, pw, tmp_path / "a.json")


def test_sessions_expiry_and_lockout():
    t = [1000.0]
    s = da.Sessions(clock=lambda: t[0])
    tok = s.login_ok("1.1.1.1", "alice")
    assert s.get(tok) == "alice" and s.get("bogus") is None and s.get(None) is None
    t[0] += da.SESSION_IDLE + 1
    assert s.get(tok) is None
    tok = s.login_ok("1.1.1.1", "alice")
    for _ in range(da.SESSION_ABS // 3600 + 1):
        t[0] += 3600 * 11
        s.get(tok)
    assert s.get(tok) is None
    for _ in range(da.FAIL_LIMIT):
        s.fail("2.2.2.2", "alice")
    assert s.locked("2.2.2.2", "alice") > 0
    assert s.locked("3.3.3.3", "alice") == 0
    t[0] += da.LOCK_SECONDS + 1
    assert s.locked("2.2.2.2", "alice") == 0
    tok = s.login_ok("1.1.1.1", "bob")
    s.revoke_user("bob")
    assert s.get(tok) is None
