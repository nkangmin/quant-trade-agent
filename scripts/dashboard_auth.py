"""대시보드 관리자 계정(최대 2명) · 세션 · 로그인 시도 제한.

계정 관리 (터미널에서 한 번만):
  python scripts/dashboard_auth.py add 아이디        비밀번호는 숨김 입력(8자 이상)
  python scripts/dashboard_auth.py list | passwd 아이디 | remove 아이디

저장: data/admins.json (scrypt 해시+솔트만 저장, 파일 권한 600). 비밀번호 원문은 어디에도 남지 않는다.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA, load_json  # noqa: E402

ADMINS_FILE = DATA / "admins.json"
MAX_ADMINS = 2
MIN_PW = 8
USER_RE = re.compile(r"^[a-z0-9_.-]{3,24}$")
SCRYPT = dict(n=2 ** 14, r=8, p=1, dklen=32)
SESSION_IDLE, SESSION_ABS = 12 * 3600, 24 * 3600
FAIL_LIMIT, LOCK_SECONDS = 5, 15 * 60


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, maxmem=64 * 1024 * 1024, **SCRYPT)


def _write(path: Path, obj: dict) -> None:
    import json
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def load_admins(path: Path | None = None) -> dict:
    d = load_json(path or ADMINS_FILE, {}) or {}
    return d if isinstance(d, dict) else {}


def add_admin(user: str, password: str, path: Path | None = None, replace: bool = False) -> None:
    user = user.strip().lower()
    if not USER_RE.match(user):
        raise ValueError("아이디는 영문 소문자·숫자·_.- 3~24자")
    if len(password) < MIN_PW:
        raise ValueError(f"비밀번호는 {MIN_PW}자 이상")
    if password.lower() == user or len(set(password)) < 5:
        raise ValueError("너무 단순한 비밀번호입니다")
    a = load_admins(path)
    if user in a and not replace:
        raise ValueError("이미 있는 아이디입니다 (비밀번호 변경은 passwd)")
    if user not in a and len(a) >= MAX_ADMINS:
        raise ValueError(f"관리자는 최대 {MAX_ADMINS}명입니다")
    salt = secrets.token_bytes(16)
    a[user] = {"salt": salt.hex(), "hash": _hash(password, salt).hex(), "created": time.strftime("%Y-%m-%d")}
    _write(path or ADMINS_FILE, a)


def remove_admin(user: str, path: Path | None = None) -> bool:
    a = load_admins(path)
    if a.pop(user.strip().lower(), None) is None:
        return False
    _write(path or ADMINS_FILE, a)
    return True


_DUMMY_SALT = b"\x00" * 16
_DUMMY_HASH = None


def verify(user: str, password: str, path: Path | None = None) -> bool:
    """존재하지 않는 아이디도 같은 시간만큼 해시를 계산한다(계정 존재 여부 노출 방지)."""
    global _DUMMY_HASH
    rec = load_admins(path).get((user or "").strip().lower())
    if rec is None:
        _DUMMY_HASH = _DUMMY_HASH or _hash("dummy-password", _DUMMY_SALT)
        _hash(password or "", _DUMMY_SALT)
        return False
    try:
        want = bytes.fromhex(rec["hash"])
        got = _hash(password or "", bytes.fromhex(rec["salt"]))
    except (KeyError, ValueError):
        return False
    return hmac.compare_digest(want, got)


def stamp(user: str, path: Path | None = None) -> str | None:
    """계정의 현재 지문. 계정이 없으면 None, 비밀번호를 바꾸면 값이 바뀐다."""
    rec = load_admins(path).get((user or "").strip().lower())
    return str(rec.get("hash", "")) if rec else None


class Sessions:
    def __init__(self, clock=time.time, stamp=None):
        self.stamp = stamp                     # 주면 계정 삭제·비밀번호 변경 시 기존 세션 무효
        self._s: dict[str, dict] = {}
        self._fails: dict[str, list] = {}
        self._lock = threading.Lock()
        self.clock = clock

    # ---- 시도 제한: (ip|user) 와 ip 단위 모두 센다
    def _keys(self, ip: str, user: str) -> list[str]:
        return [f"{ip}|{(user or '').strip().lower()}", f"ip:{ip}"]

    def locked(self, ip: str, user: str) -> int:
        now = self.clock()
        with self._lock:
            wait = 0
            for k in self._keys(ip, user):
                f = [t for t in self._fails.get(k, []) if now - t < LOCK_SECONDS]
                self._fails[k] = f
                limit = FAIL_LIMIT * (3 if k.startswith("ip:") else 1)
                if len(f) >= limit:
                    wait = max(wait, int(LOCK_SECONDS - (now - f[0])))
            return wait

    def fail(self, ip: str, user: str) -> None:
        now = self.clock()
        with self._lock:
            for k in self._keys(ip, user):
                self._fails.setdefault(k, []).append(now)

    def login_ok(self, ip: str, user: str) -> str:
        now = self.clock()
        tok = secrets.token_urlsafe(32)
        mark = self.stamp(user) if self.stamp else None
        with self._lock:
            for k in self._keys(ip, user):
                self._fails.pop(k, None)
            self._s[tok] = {"user": user.strip().lower(), "start": now, "last": now, "mark": mark}
        return tok

    def get(self, tok: str | None) -> str | None:
        if not tok:
            return None
        now = self.clock()
        with self._lock:
            s = self._s.get(tok)
            if not s:
                return None
            if now - s["last"] > SESSION_IDLE or now - s["start"] > SESSION_ABS:
                self._s.pop(tok, None)
                return None
            if not self.current(s):
                self._s.pop(tok, None)
                return None
            s["last"] = now
            return s["user"]

    def current(self, s: dict) -> bool:
        return not self.stamp or self.stamp(s["user"]) == s["mark"]

    def logout(self, tok: str | None) -> None:
        with self._lock:
            self._s.pop(tok or "", None)

    def revoke_user(self, user: str) -> None:
        with self._lock:
            for t in [t for t, s in self._s.items() if s["user"] == user]:
                self._s.pop(t, None)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="대시보드 관리자 계정 관리")
    ap.add_argument("cmd", choices=["add", "list", "passwd", "remove"])
    ap.add_argument("user", nargs="?")
    a = ap.parse_args(argv)
    if a.cmd == "list":
        for u, r in load_admins().items():
            print(u, r.get("created", ""))
        return 0
    if not a.user:
        print("아이디를 입력하세요.")
        return 2
    try:
        if a.cmd == "remove":
            print("삭제했습니다." if remove_admin(a.user) else "없는 아이디입니다.")
            return 0
        pw = getpass.getpass("비밀번호(8자 이상, 화면에 안 보임): ")
        if pw != getpass.getpass("한 번 더: "):
            print("두 번 입력이 다릅니다.")
            return 2
        add_admin(a.user, pw, replace=(a.cmd == "passwd"))
        print("저장했습니다.")
    except ValueError as e:
        print(f"실패: {e}")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
