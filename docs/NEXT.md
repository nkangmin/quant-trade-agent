# 이어서 할 일 (2026-11-27 기록)

- 2026-11-27: 손실 3% 미만·이익 5% 기준 적용(`docs/RISK_POLICY.md`). 실제 개장일에서 효과 검증 필요.

작업 폴더는 `~/Documents/quant-trade-agent` 이고, 구글드라이브 `내 드라이브/quant-trade-agent` 는 `scripts/drive_sync.py` 가 맞추는 사본입니다(맥 → 드라이브 한쪽).

## 실행 환경
- PATH 에 `python` 이 없습니다. 의존성은 프로젝트 `.venv` 에만 있으니 `.venv/bin/python` 으로 실행합니다.
- 드라이브 사본을 지우거나 고쳐도 맥 파일은 바뀌지 않고, 다음 동기화 때 사본이 다시 채워집니다.

## 남은 일
- 실제 개장일에 텔레그램 자동 세션(`scripts/session.py`)을 처음부터 끝까지 돌려본 적 없음. 처음엔 스윙(라운드 4회) 권장.
- 도메인 연결 완료(2026-11-27): https://quant-trade-agent.<내 테일넷>.ts.net (초대한 기기만). 재부팅 후에는 `scripts/services.py start` 필요.
- 화면 없는 라운드에서 `log_step.py step` 기록 일부가 권한 검사에 거부됨(03번 기록 누락).
- 자동 세션은 모의투자 전용(실전 주문 미연결, 의도적).
- `data/replay_active.json`(11/25 과거 재현)이 남아 있음. `/start` 세션이 시작되면 자동 해제.

## V4 이후 (2026-12-16, 코드 작성만 하고 실행한 적 없음)
- V4 코드는 드라이브의 `내 드라이브/개인 프로젝트/웹/quant-trade-agent` 에 있음. `drive_sync.py` 의 사본(`내 드라이브/quant-trade-agent`)은 다른 폴더이며 맥의 옛 코드임.

### 맥 인수 순서 (통과 전까지 V4 전체가 미검증)
1. 미리보기: `bash "<드라이브 V4 폴더>/scripts/mac_pull_from_drive.sh"` (맥 원본에는 아직 이 스크립트가 없음). "맥이 더 최근" 표시 파일을 확인.
2. 복사: 같은 명령에 `--apply`. 맥 원본 옆에 `_backup_날짜시각` 폴더가 먼저 생김. 삭제는 하지 않음.
3. 맥 원본에서 `bash scripts/mac_activate_v4.sh` (S&P 500 일봉만 받음, 리허설 리포트 "자료 없음" 0건이 아니면 실패).
4. 알파랩 V3 기록 실행: `.venv/bin/python scripts/quant_alpha_lab_v3.py`. 이후 `docs/quant_research/validation_report_2026-12-16.md` 7절과 `verdict.json` 은 손으로 갱신(랩은 `data/research/alpha_lab_v3_result.json` 과 장부만 씀).

### V4.1 수정 (작성 대상, 전부 미검증)
- `sec_macro_feed`: BRK-B 표기 통일, `.env` 로드(`SEC_USER_AGENT` 없으면 SEC 만 건너뜀).
- `execute_order.py` 주문 경로에 `broker_router` 연결.
- 선물 레버리지 3배 상한, BEAR_CRASH 에서 주식+선물 합산 상한.
- 스크리너 가격·거래대금 하한을 `modes` 값으로 사용.
- 대시보드: `podSel` 을 주 선택기로, 노드 상세 대화창.
- `scripts/mac_activate_v4.sh` 수정, `scripts/mac_pull_from_drive.sh` 신규.
- 위 변경은 모두 코드에 반영했고 읽기 리뷰를 거쳤으나 **실행 검증은 없음**. 지수선물의 국면 상한은 BEAR_CRASH 에만 적용(다른 국면은 3배 상한만) — 확대 여부는 주인님 결정 대기.

### 열린 문제
- 알파랩 V3(H0010~H0015) 미실행, 결과 없음. `--no-record` 시험은 장부에 남지 않음.
- 리포트 7절과 `docs/quant_research/verdict.json` 은 V4 내용으로 갱신하지 않음.

## V3.1 이후 할 일
- Gemini 키 설정 후 `--smoke`, 모의 라운드로 anip_bus/history 를 쌓아 교정 루프 첫 채점 확인.
- `research_view.py` 가 소문자 `rejected` 를 HOLD 로 표시하는 문제 수정.
- 생존편향 보정(상장폐지 포함 PIT 데이터), `quant_real_eval.py --full` 및 독립 재현.
- `setup/apply_claude_config.py` 로 허용 규칙 반영(log_step 헤드리스 거부 해소 여부 확인).

## V3.2 이후
- 주인님 조치: `python setup/apply_claude_config.py`, GEMINI_API_KEY 설정 후 `python scripts/gemini_client.py --smoke`, 모의 라운드로 history.jsonl 축적.
- 알파랩 V2 한계: 생존편향, SGOV 3.5% 고정, MNQ 는 QQQ 프록시, 독립 재현 없음.
