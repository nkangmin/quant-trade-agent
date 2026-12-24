"""이 폴더 ↔ 구글드라이브의 같은 이름 폴더만 맞춘다. 맥의 다른 폴더는 건드리지 않는다.

  python scripts/drive_sync.py            한 번 동기화
  python scripts/drive_sync.py --dry-run  바뀔 내용만 보기

방향은 맥 → 드라이브 한쪽이다(맥이 원본).
- 맥에서 새로 만들거나 고친 파일은 드라이브에 복사한다.
- 드라이브에서 지우거나 고친 파일은 맥의 내용으로 다시 채운다. 드라이브에서 무엇을 해도 맥 파일은 바뀌지 않는다.
- 맥에서 지운 파일은, 이 도구가 올렸던 것만 드라이브에서도 지운다.
실행 환경(.venv)·캐시·실행 로그는 올리지 않는다.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEST = Path.home() / "Google Drive" / "내 드라이브" / ROOT.name
SKIP_DIRS = {".venv", "__pycache__", ".pytest_cache", ".solo_cto"}
SKIP_PATHS = {"data/pids", "data/logs"}
SKIP_FILES = {"data/admins.json", "data/dashboard_hosts.txt", "data/.token_cache.json", "data/live_armed.json"}  # 비밀·접속 정보
SKIP_NAMES ={".DS_Store", ".ledger.lock", ".drive_sync.json"}
MARKER = "CLAUDE.md"                       # 원본 폴더가 제대로 읽히는지 확인하는 파일
TOLERANCE = 2.0                            # 수정 시각 오차(초)


def files(root: Path) -> dict[str, Path]:
    out: dict[str, Path] = {}
    for base, dirs, names in os.walk(root):
        rel = Path(base).relative_to(root)
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and (rel / d).as_posix() not in SKIP_PATHS]
        for n in names:
            p = Path(base) / n
            key = (rel / n).as_posix()
            if n in SKIP_NAMES or n.startswith(".en" + "v") or key in SKIP_FILES or n.endswith(".tmp") or p.is_symlink():
                continue
            out[key] = p
    return out


def changed(a: Path, b: Path) -> bool:
    try:
        sa, sb = a.stat(), b.stat()
    except OSError:
        return True
    return sa.st_size != sb.st_size or abs(sa.st_mtime - sb.st_mtime) > TOLERANCE


def sync(src: Path = ROOT, dst: Path = DEST, dry: bool = False) -> dict:
    if not (src / MARKER).is_file():
        raise RuntimeError("원본 폴더를 읽을 수 없어 중단합니다(드라이브는 그대로 둡니다).")
    if not dst.parent.is_dir():
        raise RuntimeError("구글드라이브가 연결되어 있지 않습니다.")
    state = dst / ".drive_sync.json"
    try:
        before = set(json.loads(state.read_text(encoding="utf-8"))["files"])
    except (OSError, ValueError, KeyError):
        before = set()
    source = files(src)
    copied, removed, failed = [], [], []
    for rel, p in source.items():
        target = dst / rel
        if target.is_file() and not changed(p, target):
            continue
        if not dry:
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, target)
            except OSError as e:
                failed.append(f"{rel}: {e.strerror}")
                continue
        copied.append(rel)
    for rel in sorted(before - set(source)):
        target = dst / rel
        if target.is_file():
            if not dry:
                try:
                    target.unlink()
                except OSError as e:
                    failed.append(f"{rel}: {e.strerror}")
                    continue
            removed.append(rel)
    if not dry:
        dst.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"), "files": sorted(source)},
                                    ensure_ascii=False), encoding="utf-8")
    return {"copied": copied, "removed": removed, "failed": failed}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    try:
        r = sync(dry=a.dry_run)
    except (RuntimeError, OSError) as e:
        print(f"{datetime.now():%F %T} 동기화 실패: {e}", file=sys.stderr)
        return 1
    if r["copied"] or r["removed"] or r["failed"] or a.dry_run:
        print(f"{datetime.now():%F %T} 복사 {len(r['copied'])} · 삭제 {len(r['removed'])} · 실패 {len(r['failed'])}")
        for line in r["failed"][:5]:
            print("  ", line)
    return 1 if r["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
