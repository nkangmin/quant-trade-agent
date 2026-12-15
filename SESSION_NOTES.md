# SESSION_NOTES (2026-12-16)

## 1. 요청과 제약
- 사용자 요청 흐름: 5분 모의투자 + 상세 텔레그램/엑셀 보고 → "파생상품도 거래할 수 있게해줘 선물거래" → 선물 모의 구현 → 해외 브로커·API 조사 → "폴더 이름도 수정해 도메인명도 수정하고 퀀트 투자 에이전트로".
- 제약: 한국어·보고체, 모의 전용(실전 주문 금지), `.env`·토큰 읽기/출력 금지, 푸시 안 함, 계좌 개설·약관·입금은 사용자가 직접.
- 선물 범위: 모의 전용, 지수선물(MNQ/NQ), 레버리지 3배 이상 허용(손실 예산으로 제한).

## 2. 결정과 이유
- 선물 한도는 레버리지가 아닌 손실 예산(-2.8%)과 갭 계수 1.5로 계산: 기존 -3% 규칙과 맞추려고.
- 청산은 검증 없이 항상 허용, 신규 진입만 `validate_futures` 승인 필요.
- 증거금 80% 초과·당일 -2.5%·만기 1거래일 이내면 전량 정리(`guard_cycle`).
- 브로커 연동은 설계만(`docs/FUTURES_BROKER_ADAPTER.md`). MNQ 지원·모의 주문 가능 여부가 미확인이라 구현 보류.
- 폴더명 `나스닥 투자 에이전트`→`퀀트 투자 에이전트`, Tailscale 호스트 `swarmdesk`→`quant-desk`(사용자 선택). Tailscale 계정 고유 부분은 비공개.

## 3. 변경 파일
- 신규: `scripts/futures_risk.py`, `scripts/futures_book.py`, `scripts/futures_report.py`, `scripts/run_state.py`, `docs/FUTURES_DESIGN.md`, `docs/FUTURES_BROKER_ADAPTER.md`, `tests/test_futures_risk.py`, `tests/test_futures_book.py`, `tests/test_futures_report.py`, `tests/test_run_state.py`, `tests/test_run_cycle.py`.
- 수정: `scripts/session.py`(day_return에 선물 손익, `run_futures`), `scripts/dashboard.py`(`/api/futures`), `dashboard/index.html`·`trading.js`·`app.js`(선물 탭), `scripts/open5_report.py`(선물 시트·글 연결), `scripts/domain_setup.py`·`tests/test_site_features.py`(NAME=quant-desk), `docs/NEXT.md`·`DAILY_USE.md`·`REMOTE_ACCESS.md`.
- 폴더 이름 변경(구글드라이브 경로). git 변경 34건 미커밋.

## 4. 검증
- `.venv/bin/python -m pytest tests -q` → 286 passed.
- 임시 장부 시연: MNQ 50계약 거부, 23계약 체결, 갭 손절 -$2,242.5(예산 안).
- 임시 장부로 `open5_report` 엑셀 시트 5개(선물 포함)와 텔레그램 글 생성 확인(발송 안 함).
- `domain_setup.py` 실행 → "연결됐습니다: (주소는 비공개)".
- 대시보드 서버 새 경로에서 켬, 8501 수신 확인.

## 5. 미확인
- 새 도메인에 실제 접속·로그인, 선물 포지션이 있는 화면, 엑셀을 앱에서 열어 보기.
- 텔레그램에 선물 시트가 담긴 보고 실제 도착.
- 실제 `session.py` 루프의 선물 정리 동작(단위 테스트만).
- 증거금(MNQ 2,100/NQ 21,000)·수수료는 가정값.
- KIS 해외선물: MNQ 지원, 모의 주문 가능, 계좌 조건, CME 시세료. IBKR: 한국 거주자·개인 API.
- 실제 장부 자산이 $999.54로 보이는 이유(선물 시험 시 증거금 초과로 전부 거부될 수 있음).
- `com.swarm.drivesync`(launchd)가 없는 `~/Documents/나스닥 투자 에이전트`를 가리킴 → 이미 동작 안 함. 폴더명과 `scripts/drive_sync.py`, plist 경로 정리 필요.
- `CLAUDE.md` 첫 줄 제목은 아직 `nasdaq-toss-swarm`(이름 변경 요청 범위 확인 안 함).

## 6. 다음 단계
1. 새 도메인으로 폰에서 접속해 열리는지 확인(사용자).
2. KIS 고객센터에 MNQ·모의 해외선물 주문·시세 신청 조건 확인, 계좌·모의 앱키 발급(사용자 직접).
3. 확인 결과로 `docs/FUTURES_BROKER_ADAPTER.md` 확정 → `scripts/broker_kis.py`를 가짜 응답 테스트와 함께 구현(실전 경로 없음).
4. 가정값(증거금·수수료)을 실제 브로커 값으로 교체.
5. drive_sync plist·경로 정리, 문서·`CLAUDE.md`의 옛 이름 점검.
6. 변경분 커밋은 `python scripts/publish.py "..."` (사용자 요청 시에만).
