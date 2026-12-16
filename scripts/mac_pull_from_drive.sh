#!/usr/bin/env bash
# 구글드라이브의 V4 코드 → 맥 원본. 기본은 미리보기이고 --apply 를 줘야 복사한다. 삭제는 하지 않는다.
#   bash scripts/mac_pull_from_drive.sh            바뀔 내용만 보기
#   bash scripts/mac_pull_from_drive.sh --apply    DEST 백업 후 복사
# 경로 지정: SRC="..." DEST="..." BACKUP_DIR="..." bash mac_pull_from_drive.sh
# 주의: drive_sync.py 의 드라이브 사본(내 드라이브/<폴더명>)은 맥의 옛 코드라 SRC 가 아니다.
# 복사 대상: scripts/ dashboard/ tests/ docs/ setup/, 루트 *.md, requirements.txt
# 복사하지 않음: .env*, .venv/, data/, market_data/, .git/, .claude/, 토큰 캐시·키
set -euo pipefail

APPLY=0
case "${1:-}" in
  "") ;;
  --dry-run) ;;
  --apply) APPLY=1 ;;
  *) echo "사용법: bash mac_pull_from_drive.sh [--dry-run|--apply]" >&2; exit 2 ;;
esac

NAME="quant-trade-agent"
DIRS="scripts dashboard tests docs setup"
DEST="${DEST:-$HOME/Documents/$NAME}"

# CloudStorage 경로에는 계정 주소가 들어 있어 화면에는 가려서 보여 준다.
show() { printf '%s\n' "$1" | sed 's|GoogleDrive-[^/]*|GoogleDrive-*|'; }

if [ -z "${SRC:-}" ]; then
  for sub in "개인 프로젝트/웹/$NAME" "$NAME"; do
    for drive in "$HOME/Library/CloudStorage"/GoogleDrive-*/"내 드라이브" "$HOME/Google Drive/내 드라이브"; do
      if [ -f "$drive/$sub/scripts/pod_allocator.py" ]; then
        SRC="$drive/$sub"
        break 2
      fi
    done
  done
fi

if [ -z "${SRC:-}" ] || [ ! -f "$SRC/scripts/pod_allocator.py" ]; then
  echo "V4 원본(scripts/pod_allocator.py 가 있는 폴더)을 찾지 못했습니다. SRC=\"경로\" 로 지정하세요." >&2
  exit 1
fi
if [ ! -f "$DEST/scripts/modes.py" ]; then
  echo "DEST 에 scripts/modes.py 가 없습니다. DEST=\"경로\" 로 지정하세요: $(show "$DEST")" >&2
  exit 1
fi

SRC=$(cd "$SRC" && pwd -P)
DEST=$(cd "$DEST" && pwd -P)
if [ "$SRC" -ef "$DEST" ] || [ "$SRC/scripts" -ef "$DEST/scripts" ]; then
  echo "SRC 와 DEST 가 같은 폴더라 중단합니다." >&2
  exit 1
fi
case "$SRC/" in "$DEST"/*) echo "SRC 가 DEST 안에 있어 중단합니다." >&2; exit 1 ;; esac
case "$DEST/" in "$SRC"/*) echo "DEST 가 SRC 안에 있어 중단합니다." >&2; exit 1 ;; esac

echo "SRC : $(show "$SRC")"
echo "DEST: $(show "$DEST")"

# 복사 대상 파일의 상대 경로를 NUL 로 구분해 낸다.
list_files() {
  local d f
  cd "$SRC"
  for d in $DIRS; do
    [ -d "$d" ] || continue
    find "$d" \( -name .git -o -name .claude -o -name .venv -o -name __pycache__ -o -name .pytest_cache \) -prune \
      -o -type f ! -name '.env*' ! -name '.DS_Store' ! -name '*.pyc' ! -name '*token_cache*' \
      ! -name 'admins.json' ! -name '*.pem' ! -name '*.key' ! -name '*.tmp' -print0
  done
  for f in *.md requirements.txt; do
    if [ -f "$f" ] && [ ! -L "$f" ]; then printf '%s\0' "$f"; fi
  done
}

LIST=$(mktemp "${TMPDIR:-/tmp}/v4pull.XXXXXX")
trap 'rm -f "$LIST"' EXIT
( list_files ) > "$LIST"

new=0; mod=0; newer=0
while IFS= read -r -d '' rel; do
  if [ ! -e "$DEST/$rel" ]; then
    echo "  새 파일  $rel"; new=$((new + 1))
  elif ! cmp -s "$SRC/$rel" "$DEST/$rel"; then
    if [ "$DEST/$rel" -nt "$SRC/$rel" ]; then
      echo "  덮어씀  $rel   (주의: 맥 파일이 더 최근)"; newer=$((newer + 1))
    else
      echo "  덮어씀  $rel"
    fi
    mod=$((mod + 1))
  fi
done < "$LIST"
echo "새 파일 $new, 덮어쓸 파일 $mod (그중 맥이 더 최근 $newer)"
echo "data/ 는 복사하지 않습니다. git 이 추적하는 data/ 파일은 없고, data/engine_plan.md 는 engine.py plan, data/mode_playbook.md 는 modes.py 가 다시 만듭니다."

if [ "$APPLY" -ne 1 ]; then
  echo "미리보기입니다. 복사하려면 --apply 를 붙이세요."
  exit 0
fi
if [ $((new + mod)) -eq 0 ]; then
  echo "바뀐 파일이 없습니다."
  exit 0
fi

BACKUP="${BACKUP_DIR:-${DEST}_backup_$(date +%Y%m%d_%H%M%S)}"
if [ -e "$BACKUP" ]; then
  echo "백업 폴더가 이미 있어 중단합니다: $(show "$BACKUP")" >&2
  exit 1
fi
mkdir -p "$BACKUP"
for d in $DIRS; do
  if [ -d "$DEST/$d" ]; then cp -Rp "$DEST/$d" "$BACKUP/$d"; fi
done
for f in "$DEST"/*.md "$DEST"/requirements.txt; do
  if [ -f "$f" ]; then cp -p "$f" "$BACKUP/"; fi
done
echo "백업: $(show "$BACKUP")"

while IFS= read -r -d '' rel; do
  if [ -L "$DEST/$rel" ]; then
    echo "  건너뜀(맥 쪽이 링크)  $rel"
    continue
  fi
  if [ -e "$DEST/$rel" ] && cmp -s "$SRC/$rel" "$DEST/$rel"; then continue; fi
  mkdir -p "$(dirname "$DEST/$rel")"
  cp -p "$SRC/$rel" "$DEST/$rel"
done < "$LIST"

echo "복사 완료. 다음: cd \"$(show "$DEST")\" && bash scripts/mac_activate_v4.sh"
