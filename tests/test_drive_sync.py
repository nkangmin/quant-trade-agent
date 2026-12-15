import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import drive_sync as ds  # noqa: E402


def make(root: Path, rel: str, text: str = "x") -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def test_one_way_sync_restores_drive_and_never_touches_mac(tmp_path):
    src, dst = tmp_path / "mac", tmp_path / "drive" / "proj"
    dst.parent.mkdir()
    for rel in ("CLAUDE.md", "scripts/a.py", "data/s.json", ".venv/lib/x", "data/logs/l.log", "__pycache__/c.pyc"):
        make(src, rel)
    r = ds.sync(src, dst)
    assert sorted(r["copied"]) == ["CLAUDE.md", "data/s.json", "scripts/a.py"] and not (dst / ".venv").exists()
    assert ds.sync(src, dst) == {"copied": [], "removed": [], "failed": []}

    (dst / "scripts/a.py").unlink()                     # 드라이브에서 지워도
    make(dst, "data/s.json", "drive edit")              # 고쳐도
    make(dst, "mine.txt")                               # 드라이브에만 있는 파일은 둔다
    ds.sync(src, dst)
    assert (dst / "scripts/a.py").read_text() == "x" and (dst / "data/s.json").read_text() == "x"
    assert (src / "data/s.json").read_text() == "x" and (dst / "mine.txt").exists() and not (src / "mine.txt").exists()

    (src / "data/s.json").unlink()                      # 맥에서 지운 것만 드라이브에서도 지운다
    assert ds.sync(src, dst)["removed"] == ["data/s.json"]


def test_refuses_when_source_unreadable_or_drive_missing(tmp_path):
    with pytest.raises(RuntimeError):
        ds.sync(tmp_path / "empty", tmp_path / "drive")
    make(tmp_path / "mac", "CLAUDE.md")
    with pytest.raises(RuntimeError):
        ds.sync(tmp_path / "mac", tmp_path / "nodrive" / "proj")


def test_secrets_never_mirrored(tmp_path):
    src, dst = tmp_path / "mac", tmp_path / "drive" / "proj"
    dst.parent.mkdir()
    secret = ["data/admins.json", "data/dashboard_hosts.txt", "data/pids/a.pid", "data/.token_cache.json",
              "data/live_armed.json", ".env", ".env.local"]
    for r in ("CLAUDE.md", "data/ok.json", *secret):
        make(src, r)
    ds.sync(src, dst)
    assert (dst / "data/ok.json").exists()
    for r in secret:
        assert not (dst / r).exists(), r
