"""setup/claude/ 의 Claude Code 설정(에이전트 지침, /start·/stop·/mode 명령, 권한 설정)을 .claude/ 로 복사한다.
원격 도구는 .claude 폴더에 쓸 수 없으므로 사용자가 이 스크립트를 한 번 실행한다. 기존 .claude 는 .claude_backup_<날짜> 로 백업한다.

  python setup/apply_claude_config.py
"""
import shutil
import sys
from datetime import datetime
from pathlib import Path

root = Path(__file__).resolve().parent.parent
src, dst = root / "setup" / "claude", root / ".claude"
if not src.is_dir():
    sys.exit("setup/claude 폴더가 없습니다.")
if dst.exists():
    bak = root / f".claude_backup_{datetime.now():%Y%m%d_%H%M%S}"
    shutil.copytree(dst, bak)
    print(f"기존 설정 백업: {bak.name}")
shutil.copytree(src, dst, dirs_exist_ok=True)
print("적용 완료:", sorted(p.name for p in (dst / "commands").glob("*.md")), f"에이전트 {len(list((dst / 'agents').glob('*.md')))}개")
