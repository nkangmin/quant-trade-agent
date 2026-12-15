# 이어서 할 일 (2026-11-27 기록)

- 2026-11-27: 손실 3% 미만·이익 5% 기준 적용(`docs/RISK_POLICY.md`). 실제 개장일에서 효과 검증 필요.

작업 폴더는 `~/Documents/퀀트 투자 에이전트` 이고, 구글드라이브 `내 드라이브/퀀트 투자 에이전트` 는 `scripts/drive_sync.py` 가 맞추는 사본입니다(맥 → 드라이브 한쪽).

## 실행 환경
- PATH 에 `python` 이 없습니다. 의존성은 프로젝트 `.venv` 에만 있으니 `.venv/bin/python` 으로 실행합니다.
- 드라이브 사본을 지우거나 고쳐도 맥 파일은 바뀌지 않고, 다음 동기화 때 사본이 다시 채워집니다.

## 남은 일
- 실제 개장일에 텔레그램 자동 세션(`scripts/session.py`)을 처음부터 끝까지 돌려본 적 없음. 처음엔 스윙(라운드 4회) 권장.
- 도메인 연결 완료(2026-11-27): https://quant-desk.<내 테일넷>.ts.net (초대한 기기만). 재부팅 후에는 `scripts/services.py start` 필요.
- 화면 없는 라운드에서 `log_step.py step` 기록 일부가 권한 검사에 거부됨(03번 기록 누락).
- 자동 세션은 모의투자 전용(실전 주문 미연결, 의도적).
- `data/replay_active.json`(11/25 과거 재현)이 남아 있음. `/start` 세션이 시작되면 자동 해제.

## V3.1 이후 할 일
- Gemini 키 설정 후 `--smoke`, 모의 라운드로 anip_bus/history 를 쌓아 교정 루프 첫 채점 확인.
- `research_view.py` 가 소문자 `rejected` 를 HOLD 로 표시하는 문제 수정.
- 생존편향 보정(상장폐지 포함 PIT 데이터), `quant_real_eval.py --full` 및 독립 재현.
- `setup/apply_claude_config.py` 로 허용 규칙 반영(log_step 헤드리스 거부 해소 여부 확인).

## V3.2 이후
- 주인님 조치: `python setup/apply_claude_config.py`, GEMINI_API_KEY 설정 후 `python scripts/gemini_client.py --smoke`, 모의 라운드로 history.jsonl 축적.
- 알파랩 V2 한계: 생존편향, SGOV 3.5% 고정, MNQ 는 QQQ 프록시, 독립 재현 없음.
