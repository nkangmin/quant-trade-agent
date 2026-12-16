# Gemini x Claude Code 공동개발 루프

`scripts/ai_co_dev.py`. 오프라인 테스트만 거쳤고 실제 Gemini·Claude 로는 아직 돌려 보지 않았다.

## 사용
```bash
.venv/bin/python scripts/ai_co_dev.py debate            # 설계 토론만, 파일 변경 없음
.venv/bin/python scripts/ai_co_dev.py run --cycles 5    # 구현·검증·로컬 커밋
.venv/bin/python scripts/ai_co_dev.py status            # 텔레그램 /codev_status
.venv/bin/python scripts/ai_co_dev.py stop              # 텔레그램 /codev_stop (사이클 사이에 멈춤)
.venv/bin/python scripts/ai_co_dev.py rollback          # 마지막 co-dev 커밋 revert
```
`run`·`rollback` 의 `--allow-core` 는 사용자가 터미널에서 직접 입력할 때만 받는다.
`GEMINI_API_KEY` 는 `.env` 에 둔다.

## 한 사이클
1. Gemini(pro) 설계안 → 2. Claude 읽기 전용 교차검증 → 3. Gemini 합의(최대 2라운드, REJECT 면 작업 건너뜀)
4. Claude 구현 → 결정적 관문 → Gemini 적대적 검토 → 수정 최대 2회 → 커밋 또는 되돌리기

## 작업 위치
- 저장소·Google Drive 밖 worktree `~/.cache/quant-co-dev/wt` (`CO_DEV_WT` 로 변경), 브랜치 `co-dev/auto`.
- 시작점은 지금 작업 폴더의 스냅샷(무시 파일 제외, 비밀 검사). 사용자의 작업 폴더·색인은 바꾸지 않는다. 푸시하지 않는다.
- 되돌려지지 않은 co-dev 커밋이 있으면 그 위에 이어 쌓고, 없으면 새 스냅샷으로 갱신한다.
- 결과 반영은 사용자가 직접 한다. 예: `git diff main...co-dev/auto`, 필요한 커밋만 `git cherry-pick`.
  (co-dev 커밋의 부모는 미커밋 작업을 담은 스냅샷이므로 브랜치째 병합하지 말고 커밋만 고른다.)

## 관문 (파이썬)
- 금지: `.env*`, `.claude/**`, `data/**` (`--allow-core` 로도 불가)
- 핵심(`--allow-core` 필요): safety·dashboard_auth·risk_policy·drive_sync·publish·risk_calculator·futures_risk·loss_guard·guard_hook·ai_co_dev·co_dev_*,
  `setup/**`, conftest·pytest 설정, `.gitignore`, 모의투자 기본값을 약화하는 diff
- 주문·실전 잠금 경로도 핵심: execute_order·broker_router·arm_live·session·web_control·`web_api/*`·toss_api_client·telegram_*·dashboard·common·modes·스케줄/재현 스크립트·`scripts/*.sh` (전체는 `ai_co_dev.py` 의 `CORE`)
- 합의한 `allowed_files` 밖, 심볼릭 링크, 비밀로 보이는 내용 거절
- `pytest -q tests`: 새 실패 없음, 기존 실패는 반드시 감소, 통과·건너뜀 수 악화 없음
- `publish.py --check`, `dashboard/**/*.js` 문법(osascript)

## 격리
- 관문 pytest 와 Claude 가 부르는 pytest(wrapper `wt-aux/sbpytest`)는 `sandbox-exec` 안에서 돈다:
  외부 네트워크 차단(localhost 허용, 대시보드 8501 은 차단), 홈(`$HOME`)과 주 저장소(`data/` 포함) 읽기 차단
  (worktree·임시 폴더·`.venv`·파이썬만 허용. 파일 존재·크기 같은 메타데이터는 보인다), `.env*`·admins·token cache·live_armed·`~/.ssh`·`~/.claude` 읽기 차단, worktree·임시 폴더 밖 쓰기 차단, 키 없는 환경.
- `sandbox-exec` 를 쓸 수 없으면 `run` 은 거부한다(`debate` 는 가능).
- Claude 는 `--permission-mode dontAsk`, 경로를 좁힌 `--allowedTools`(Read 는 worktree 만, Glob·Grep 은 경로 제한이 보장되지 않아 거절), `--strict-mcp-config`, `--setting-sources local`. 권한 우회 옵션은 쓰지 않는다.
- Gemini 로 보내는 글은 비밀값을 가린다. 저장소 코드 일부는 Gemini 에 전송된다.

## 멈춤 조건과 기록
- 사이클 전마다: Claude 5시간·주간 사용량 85% 이상이거나 알 수 없음, Gemini 불가, `data/co_dev/stop.flag`, 다른 실행 중(`.lock`).
- 제한 시간: Claude 480초, Gemini 90초, pytest 600초.
- 기록: `data/co_dev/backlog.json`, `history.jsonl`, `cycles/<id>.json`. 성공하면 worklog 와 텔레그램 요약.
- 백로그는 검토자가 `task_complete` 를 줄 때만 완료가 된다.

## 처음 돌리기 전에
- 작업 폴더의 파일이 `publish.py --check` 규칙(Tailscale 주소 등)에 걸리면 `run` 은 모델을 부르기 전에 멈춘다. 그 파일을 먼저 정리한다.
- worktree 에는 `data/` 가 없다. `data/` 에 기대는 테스트가 실패하면 "기존 실패는 반드시 감소" 규칙 때문에 모든 사이클이 반려된다.
  지금은 `tests/test_preflight_services.py::test_start_and_stop_send_one_honest_notice` 가 그렇다(`data/dashboard_hosts.txt` 필요).

## 남은 한계
- 테스트 통과는 AI 가 만든 코드의 안전을 보증하지 않는다. 병합 전에 diff 를 읽는다.
- Claude 프로세스 자체는 샌드박스 밖이며 CLI 권한 규칙에 의존한다.
- 샌드박스는 모든 macOS 서비스 호출을 막지는 않는다.
- `setup/claude/settings.json` 의 새 deny 2건은 `.claude/settings.json` 에 사용자가 복사해야 적용된다.
