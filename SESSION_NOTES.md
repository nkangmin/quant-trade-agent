STATUS: DONE_WITH_CONCERNS (2026-12-25). V17: H0040 거래소 간 펀딩 스프레드 REJECTED(주 설정 초과샤프 -1.05, 6개 설정 모두 음수). 테스트 전체 2002+1 통과. 점수 91.5 유지, S2 관문 통과 없음. 재튜닝 금지.
NEXT: forward_tracker 2일차(07:05 KST 이후). 남은 market_data/lake/xvenue/ 옛 캐시는 지워도 됨.

STATUS: DONE_WITH_CONCERNS (2026-12-19). 토스식 홈, 에이전트 평가 254회, 01~04·10·12 Gemini 실행 경로(리뷰 5건 수정). 테스트 914 통과. 미커밋.
NEXT: 주인님이 .claude/settings.json 허용 목록에 gemini_role.py 실행 항목 추가. 실제 /round 종단 미검증.

STATUS: DONE_WITH_CONCERNS (2026-12-19 새벽). 편성판 버튼 눌림 수정, 차트 탭 토스식 배치, Gemini pro 분석 = agy gemini-4-neon-high(실패 시 API). 테스트 877 통과. 미커밋.
NEXT: 주인님이 터미널에서 `.venv/bin/python scripts/agent_eval.py --gemini-top --approve-budget` 실행 → data/eval_results.json 점수로 역할 배정(18 은 고정). neon 이 최상위라는 것은 이름 기준 추정.

--- 이전 노트 ---
STATUS: DONE_WITH_CONCERNS (2026-12-18 밤, 맥). V10·V11·V12 + 애플풍 테마 + 실시간 차트·호가. 미커밋·미푸시, 직전 커밋 `5de5737`.

OWNED_FILES: (마지막 요청분, 전체는 git status)
- dashboard/index.html, dashboard/app.js, dashboard/avatars.js, dashboard/trading.js, dashboard/icon.svg, dashboard/apple-touch-icon.png
- dashboard/css/{tokens,layout,components}.css, dashboard/js/chart.js, dashboard/js/views/research.js
- scripts/{common,run_state,live_feed,dashboard}.py, scripts/web_api/routes.py
- tests/{test_live_feed,test_web_api_v6,test_web_frontend_v6}.py

FACTS/DIFF_SUMMARY:
- 요청: "사이트 오류 해결, 디자인 애플스럽게, 파란계열 안좋아해, 차트·호가는 전부 실시간연결". 답변은 한국어, '주인님' 보고체.
- 테마: 무채색 다크/라이트, 상승 초록·하락 빨강(KR 선택 시 반대). 파랑 금지.
- 토스 403 원인 = 공인 IP 미등록. 주인님 로그인 후 <공인IP-신> 등록(기존 <공인IP-구> 유지). IP 가 바뀌면 재등록 필요.
- 토스 끊김 시 차트는 yfinance '지연 시세' 표시, 호가는 '연결 안 됨+사유'(추정 호가를 실시간처럼 보이지 않음).
- 보유 종목이 없으면 마지막 검색 종목 또는 QQQ 표시. 재현 모드 종료. 저장 임시파일 이름 충돌 수정.
- 웹 확인은 ego lite 만. 대시보드 탭이 여러 개 쌓이면 페이지 열기 시간 초과(탭 1개 'quant site' 유지).
- 비밀 파일·키·data/admins.json 은 읽지 않음. PAPER_TRADING=True 유지.

TEST_RESULT:
- `.venv/bin/python -m pytest -q tests` : 875 passed, 12 warnings
- `.venv/bin/python scripts/publish.py --check` : 통과
- ego lite 맥 폭 마켓 화면: QQQ 호가·체결 갱신 확인.

OPEN_RISKS/NEXT:
1. 호가 막대 색 마지막 수정(매수 초록·매도 빨강)은 화면 미확인.
2. 새 테마의 아이폰 폭·데스크·AI 메시·설정 창·라이트 모드 미확인. 실제 iPhone, 텔레그램 실발송, tailnet 접속, 브라우저 콘솔 오류, Gemini smoke 미검증.
3. 커밋은 주인님 요청 시에만. publish 시 market_data/daily 새 파일 약 344개 포함 가능(결정 필요).
4. 유료 평가 실행은 주인님 승인 전 금지.

## Solo CTO 2026-12-23 (완료)
- W0~W6 완료, pytest 1035 통과, publish --check 통과, 독립 감사 3회 연속 결함 없음. 커밋·푸시 안 함. 상태 `.solo_cto/HANDOVER.json`, 남은 일 `docs/NEXT.md`.

## V12 1차 (2026-12-23)
- M1~M3 수학 모듈 신규 작성(기존 파이프라인 미연결, 독립 리뷰 안 함). pytest 1071 통과 1 실패(scheduler.py 의 forward_tracker 호출 4줄).
- M4·M5 는 워크벤치 orchestrate 가드에 막힘. `.solo_cto/BLOCKED_OPS.json`, 계획 초안 `.solo_cto/PLAN_V12_proposed.md`.

## V12 점검 (2026-12-23)
- scheduler.py 잔여 4줄 제거, CDaR 목표 불가 시 현금 보유·Kelly 비정상 상한 0 처리. pytest 1075 통과.
- 미해결(M1~M3 리뷰): dependence_copula(MST 거리 하한, 소표본 꼬리의존), CVaR 목표 불가 시 전액 투자, NaN 입력 처리, alpha_ml_core·cost_models 경계값.
- M4~M7: 훅 차단. `.solo_cto/PLAN_V12_proposed.md` 승인(PLAN.md 복사) 대기.

## 2026-12-24 V12 재개
- M4 알파 랩 v5: H0028~H0035, 0/8 통과(REJECTED). M5 forward_tracker 생성(자료 낡아 기록 0건). M1~M3 잔여 결함 수정.
- 테스트 1098 통과, publish --check 통과. 새 컨텍스트 리뷰 미실시.
- 다음: M4·M5 리뷰(scheduler/doctor 연결, S3 롤 치환, 포워드 상태 해석) → M3.5·M6. 선물·일봉 자료 갱신 후 forward_tracker.py record.

## 2026-12-24 V12 재개 2 (한도 대기)
- 5시간 한도 94%: 새 작업 없음. pytest 1098 통과, publish --check 통과. 다음은 그대로(M4·M5 리뷰 → M3.5·M6).

- 2026-12-24 00:15 KST 재개 점검: 5h 한도 95%. 코드 변경 없음, pytest 1098 통과, publish --check 통과. 다음: M4/M5 레드팀 검토 → M3.5/M6.

## 2026-12-24 V12 재개 3
- M4/M5 opus 리뷰 결함 8건 + M3.5 리뷰 3건 수정. M3.5: Grossman-Zhou 쿠션(축소 전용)·λ_L·점프·conformal 진단 연결.
- S3 롤 rf 이중계상 수정 재실행은 `data/research/alpha_lab_v5_result_s3fix_rerun.json`(S3 Sharpe 0.503, 여전히 REJECTED). 원 판정 파일 유지.
- 포워드 장부 0건: 야후에 2026-12-22 현물 ETF·IRX 일봉이 없어 기록 거절(정상 동작). 계속 비면 원천 확인.
- 다음: M6(라운드 E2E·리포트·대시보드·문서).
- M6 완료(우려 있음): 리포트 '포워드·프론티어리스크' 시트, `/api/v12` 패널, 문서. pytest 1127, publish --check 통과. 다음: M7(R2 혼돈 점검 → R1 새 가설). forward_tracker.py 는 첫 기록 후 수정 금지(새 등록 필요).
- M7: R2 혼돈 점검(quant_core NaN·빈 입력·fail-open 수정), R1 H0036·H0037 모두 기각. pytest 1151. 남음: nco_weights 극소 분산 자산에 0 비중(병리적 입력), alpha_lab_v5.py:286 워밍업 RuntimeWarning, alpha_lab_v6 0나눗셈 경고.

## 2026-12-24 M7-R4 실전 주문 실패 경로
- 매수 정정가 상한(+0.5%), 전송 뒤 오류는 취소 시도·UNKNOWN·후속 주문 중단, pending_stops 로 손절가 유지, 손절 매도 플래그는 다음 뉴욕 날짜에 해제, 멱등 키는 뉴욕 날짜, 손절 매도에도 멱등 키. 포워드 기록에 data_gaps. pytest 1159, publish --check 통과.
- 남음: 정정 주문 filledQuantity 가 누적값인지 실계좌 확인, 당일 부분체결 손절은 다음 날까지 재감시 안 됨. 실계좌 시험 안 함. 마지막 수정은 재리뷰 안 함. 커밋 안 함.

## 2026-12-24 M7-R4 재리뷰(opus)
- 수정: 손절 매도가 끝나면(FILLED/CANCELED/REJECTED/EXPIRED) 같은 날 남은 수량 재감시, 재전송은 새 멱등 키. 상태 문자열은 실계좌 미확인(불일치면 기존처럼 다음 날 해제).
- 추가 수정: 미보유 종목의 지난 날짜 pending_stops 폐기. 정정 orderId 누락은 KeyError → UNKNOWN 이라 그대로 둠. 남음: run() UNKNOWN 뒤 중단·멱등 키 날짜 테스트 보강.

## 2026-12-24 M7-R4 테스트 보강·R3 지연 점검
- run() 이 UNKNOWN 뒤 다음 주문을 보내지 않는 테스트 추가. pytest 1163 통과.
- R3: 느린 테스트는 연구용 알파랩·e2e. 엔트로피 풀링은 운영 경로에서 안 씀. HMM 은 이미 스케일링 방식. 최적화 안 함(실제 라운드 시간 계측은 안 함).
- 다음: 12-23 미국장 마감 뒤 forward_tracker record, R2 잔여 항목.

## 2026-12-24 M7-R2 2027 휴장일 표
- safety.py 에 2027 NYSE 휴장 10일·조기마감 11-26 추가(nyse.com 확인). 1월 1일부터 판정 불가 차단이 걸릴 문제였다. 2028 표는 2027년 말에 추가.
- nco_weights 0 비중은 극소 분산 자산에 몰리는 최소분산의 정상 동작이라 수정 안 함.

## 2026-12-24 M7-R2 장부 동시성
- 수정: 웹 panic·"/pause now" 가 장부 잠금을 건너뛰던 것(잠금을 handle_command 로 이동), 20 보고의 일마감이 그사이 저장된 정지를 덮어쓰던 것, 장중 일마감이 일일 주문 수·손실 기준을 초기화하던 것. pytest 1168, publish --check 통과. 새 컨텍스트 재리뷰 안 함. 커밋 안 함.
- 남음: web_api 나머지 경로·proposal.json 쓰기 쪽 감사. 12-23 마감 뒤 forward_tracker record.

- 12-24 M7: 레드팀 거부를 execute_order 집행 게이트에 추가(pre 캐시·버스 잠금 포함), executions.json 원자적 저장. pytest 1171. 다음: 마감 뒤 forward_tracker record, web_api 미확인분 감사.

## 2026-12-24 M7-R2 web_api 감사
- 수정: 계정 삭제·비밀번호 변경 시 세션 무효, /api/setup 은 로컬 Host 도 요구, 잠금 키 공백 제거, SSE 상한 경합, 손상 장부가 있으면 정지 결과를 실패로 보고. pytest 1173 + 실패 1건 수정 후 관련 41개 통과, publish --check 통과. 재리뷰 안 함.
- 남음: 원격 로그인 잠금이 ip 하나로 묶임(프록시 식별 헤더 미검증), GET /api/market_stock 의 파일 쓰기(영향 작음). 07:00 KST 뒤 forward_tracker record.
- opus 재리뷰 APPROVE, 지적 1건(레거시 서버 admins_path) 수정.

## 2026-12-24 03:30 KST 전진기록 예약
- scheduler 가 꺼져 있어 forward 장부 0건. 07:05 KST 일회성 작업(scheduler._forward, 로그 data/forward_oneshot.log)을 예약. 다음 세션: status 확인. 맥 재부팅 시 예약 소멸.

## 2026-12-24 M7-R4 부분체결·타임아웃 복구
- 수정(execute_order.py): 정정·취소 뒤 재조회로 늦은 체결 반영, 취소 미확정·orderId 없음·장부 반영 거부는 UNKNOWN(다음 주문 중단). 전체 1177 통과 + 남은 1건(가짜 상태값) 수정 후 관련 64개 통과, publish --check 통과. 커밋 안 함.
- 남음: 토스 주문 상태 문자열·정정 주문 filledQuantity(정정분/누적)는 실계좌 미확인. 매도 정정가에는 하한이 없음(급락 시 손절 우선이라 유지). 2차 수정분은 재리뷰 안 함.
- 다음: 07:05 KST 뒤 forward_tracker status records>=1 확인.

## 2026-12-24 M7-R4 opus 재리뷰 반영
- 재리뷰 REJECT 2건 수정(execute_order.py): 같은 날 같은 주문은 체결 없이 취소·거절된 경우만 `-n` 새 키로 재전송, 그 외는 '중복 차단'; 닫힌 주문은 정정·취소 안 함. pytest 1180 통과. 이 수정분은 재리뷰 안 함. 커밋 안 함.
- 남음: 정정 주문 filledQuantity 누적 여부(실계좌 미확인), 원주문 재조회 실패 시 장부가 잠시 적게 잡힘(다음 동기화로 맞춤), orderId 없는 정정·장부 거부 테스트.
- 다음: 07:05 KST 뒤 forward_tracker status records>=1 확인(data/forward_oneshot.log).
- 재리뷰(2차): 정정·취소 뒤 'FILLED+체결수량 없음'이 CANCELED 로 낮아져 재매수될 수 있던 것을 UNKNOWN 으로 수정, 중복 차단 테스트 보강. pytest 1184 통과. 남음: 목록 밖 상태 문자열(소문자 등)은 정정 시도(결과는 UNKNOWN, 재전송 없음; 토스 문자열 실계좌 미확인). 커밋 안 함.

## 2026-12-24 M7-R2 지난 제안서 재집행 차단
- execute_order.py CLI: 12시간 넘은 제안서에 매수가 있으면 거부(exit 3). 테스트 1개 추가, pytest 1185 통과, publish --check 통과. 재리뷰 안 함. 커밋 안 함.
- 남음: 12시간 안에 같은 모의 제안서를 두 번 실행하면 중복 체결(모의에는 멱등 키 없음). 07:05 KST 뒤 forward_tracker status records>=1 확인(예약 프로세스 살아 있음, 03:55 확인).

## 2026-12-24 M7-R2 모의 중복 체결 차단
- execute_order.py CLI: 체결이 있었던 모의 제안서 파일(내용 해시+수정시각)은 다시 집행하지 않음(data/executed_proposal.json). 테스트 1개, pytest 1186 통과, publish --check 통과. 재리뷰 안 함. 커밋 안 함.
- 다음: 07:05 KST 뒤 forward_tracker status records>=1 확인(forward_tracker.py 수정 금지).

## 2026-12-24 M7-R4 집행 게이트 재리뷰
- opus REJECT 3건 수정(execute_order.py): FILLED+체결수량 0 은 UNKNOWN, 지난 제안서는 매수만 빼고 매도 집행, 모의 실행 표시는 run 전에 기록. 2차 opus 재리뷰 APPROVE. 전체 1190 통과 후 테스트 2개 추가(해당 파일만 재실행). 커밋 안 함.
- 다음: 07:05 KST 뒤 forward_tracker status records>=1 확인 -> M7 계속.

## 2026-12-24 M7-R2 비정상 값 위험 입력 차단
- portfolio_opt.portfolio_cvar 는 NaN/inf 면 ValueError, fractional_kelly 는 0. 관련 24개 통과, publish --check 통과. 커밋 안 함. (risk_calculator 의 NaN 방어는 이미 있음을 확인.)
- 다음: 07:05 KST 뒤 forward_tracker status records>=1 확인. 예약 프로세스 살아 있음(04:12 확인).

## 2026-12-24 M7-R2 손실 차단기 청산 결함 3건
- session.py: 차단기가 한번 걸리면 회복해도 남은 보유분을 계속 매도. 청산 중 프로세스가 죽어도 보유분이 있으면 청산 전용으로 재시작(아침 기준 자산 유지, 사후 회의 하루 1회).
- execute_order.py: 차단기 작동일의 매수는 세션이 끝난 뒤에도 VETO.
- opus 감사 -> 수정 -> opus 재리뷰 지적 2건 수정(이 2차 수정은 재리뷰 안 함). 커밋 안 함.
- 다음: 07:05 KST 뒤 forward_tracker status records>=1 확인(forward_tracker.py 수정 금지).

- M7-R2: 차단기 작동 뒤 선물 청산 누락(수익률 회복 시·선물만 남은 종료/재시작) 수정, 체결 표시 파일 손상 시 매도는 통과. 선물만 남은 run 루프 테스트 추가, launch 테스트는 남음.

## 2026-12-24 M7-R2 선물만 남은 launch 테스트
- tests/test_session.py 에 추가. 23개 통과, publish --check 통과. 전체 테스트는 다시 안 돌림. 커밋 안 함.
- 다음: 07:05 KST 뒤 forward_tracker status records>=1 확인.

- M7-R2-breaker-rereview: 차단기 기록 순서, 시세 없는 선물 청산가 지어내기, 실전 -2.5% 매수 차단 3건 수정. pytest 1204. 수정분 재리뷰 안 함. 다음: 07:05 KST 뒤 forward_tracker status records>=1 확인.

## 2026-12-24 05시 차단기 보강·복구
- NaN 수익률 매수 거부, 전일 자산 이상 시 실전 매수 거부, 선물 NaN 시세 제거, 선물 차단기 기록. tests/test_breaker_failclosed.py. 전체 1204 + 신규 3 통과, 재검토 안 함.
- 사고: 편집 스크립트가 session.py 를 비움. /tmp 사본 + 대화 기록 재적용으로 복구. 파일은 읽은 뒤에 연다.
- 다음: 07:05 KST 뒤 forward_tracker.py status records>=1 확인.

## 2026-12-24 05시 재개 점검
- 전체 1207 통과, publish --check 통과. 코드 변경 없음. 07:05 예약 작업(PID 21440) 대기 중, forward records=0.
- 다음: 07:05 KST 뒤 forward_tracker.py status records>=1 확인 -> M7.

- 05:05 재개: 5시간 한도 91% 사용. 07:05 예약 작업 생존 확인, forward records=0. 코드 변경·테스트 재실행 없음. 06:20 초기화 뒤 이어감.

## 2026-12-24 06시 차단기 재리뷰(opus)
- NaN 수익률 선물 정리 누락, 장부의 NaN 시세, 차단기 청산의 묵은 시세 체결 3건 수정. pytest 1210, publish --check 통과. 수정분 재리뷰 안 함. 남음: start_equity 자체가 NaN 이면 차단기 미작동(매수는 거부). 다음: 07:05 뒤 forward_tracker status.

## 2026-12-24 M7-R2 시세 없는 보유 종목 매수 차단
- risk_calculator.validate_orders: 시세가 한 번도 없는 보유 종목이 있으면 신규 매수 VETO(매도는 통과). tests/test_unpriced_holding.py, 1212 통과. 커밋 안 함.
- 남음: last_prices 에 시각이 없어 오래된 시세는 걸러지지 않음. start_equity=inf 테스트, 전진검증 2일차(다음 거래일 뒤).

## 2026-12-24 M7-R2 묵은 보유 시세 매수 차단
- last_prices_at 기록, 4일 넘은 시세·낡은 시장 자료는 매수 VETO. start_equity=inf 테스트. 1214 통과. 리뷰 지적 수정분 재리뷰 안 함. 커밋 안 함.
- 다음: 다음 거래일 07:05 뒤 forward_tracker status 2일차.

## 2026-12-24 M7-R2 재리뷰(opus)
- 결과 미확정 주문 뒤에도 매도는 계속 전송(execute_order.py, 테스트 추가). 전체 1215 통과 시점 확인. 커밋 안 함.
- 승인 대기: 같은 날 stop→start 가 손실 예산을 초기화함(.solo_cto/pending_same_day_restart.txt, 훅이 session.py 편집 차단).
- 미수정(낮음/판단): NaN 보유 시세는 매입가 평가(매수는 VETO), breaker_day.json 손상 시 보유분 청산.

## 2026-12-24 M7-R2 낡은 시장 자료 매수 차단
- 보유가 없어도 4일 넘은 시장 자료면 매수 VETO, execute_order 는 now 의 NY 날짜로 판정. 1216 통과. 커밋 안 함, 이번 수정 재리뷰 안 함.
- 남음(낮음): 날짜 없는 market dict 는 새 시세로 취급. 승인 대기: 같은 날 재시작 손실 예산(.solo_cto/pending_same_day_restart.txt).

- 12-24 M7-R2: 가격이 멈춘 종목 하나가 비중 제안 전체를 비우던 것을 해당 종목만 제외하도록 수정(pytest 1217).
- 12-24 M7-R2: opus 재리뷰(APPROVE) 지적 2건 수정 — 공통 구간에서만 멈춘 종목 제외, VETO 날짜 기본값을 뉴욕 날짜로. 1219 통과, publish --check 통과. 커밋 안 함, 이번 수정 재리뷰 안 함. 남음(낮음~중간): 낡은 자료 VETO 가 같은 제안의 매도까지 막음.

- 12-24 08시: 전진검증 1일차 기록·검증 정상, scheduler 가동(07:14 시작). 장부 손상 8종 모두 거부(0xff 는 LedgerError 대신 UnicodeDecodeError, 멈추므로 미수정). 1219 통과, 코드 변경 없음.

- 12-24 M7 상태 점검: 1219 통과, publish --check 통과. NaN start_equity 차단은 이미 처리됨(test_breaker_failclosed). M1·M2 미연결은 fracdiff·sec_xbrl_pit 뿐. 코드 변경 없음. 테스트는 .venv/bin/python 으로 실행.

- 12-24 M7-R2: 직전 수정 opus 리뷰 APPROVE. 미래 날짜 시장 자료 매수 VETO, 시간대 없는 now 날짜 통일. 1220 통과, publish --check 통과. 커밋 안 함, 이번 수정 리뷰 안 함. 남음: 낡은 자료 VETO 가 섞인 제안의 매도까지 거부(매도 단독은 통과).

- 12-24 M7-R2: 실적 블랙아웃이 휴장일을 거래일로 세어 하루 늦게 막던 것 수정(risk_calculator.business_days_until). 기존 테스트 기대값 2곳 갱신. 1221 통과. 커밋 안 함, 리뷰 안 함.

- 12-24 M7-R2: 미검토 패치 2건 opus 검토 APPROVE. 미래 date 거부·제안기 실적 판정 뉴욕 날짜로 수정, 1223 통과. 커밋 안 함.

- M7-R2-breaker-bad-quote: 보유분 깨진 시세(NaN·0·음수)는 차단선 처리, 마감 때 전량 정리 미완료면 emergency_halt. pytest 1225, publish --check 통과. 수정분 재리뷰 안 함. 결정 필요(낮음): breaker_day.json 손상 시 보유분 청산까지 하는 현재 동작 유지 여부(지금은 유지). 다음: 12-25 07:05 KST 뒤 forward_tracker status 2일차.

- 12-24 M7-R2: 차단기 수정분 opus 재리뷰 CHANGES. 2건 실패 재현, session.py 수정은 훅 차단(우회 안 함) → .solo_cto/pending_breaker_guard.txt. 1225 통과, 코드 변경 없음.

- 12-24 M7-R4: 결과 미확인(UNKNOWN) 주문이 다음 실행에서 잊혀 같은 종목을 이중 매수할 수 있던 것 수정(execute_order, 그날 신규 매수 VETO). 1227 통과. 커밋 안 함, 수정분 리뷰 안 함. 남음: 정정 타임아웃의 새 주문 ID 는 추적·취소 안 됨.

## 2026-12-24 V14 1차
- 추가: scripts/quant_core/{behavioral_psych,anytime_valid}.py, tests/test_behavioral_anytime.py, .solo_cto/V14_QUEUE.json (22건 중 2건 완료). pytest 1236 통과. 미연결(연구용). 다음: V14_QUEUE 의 open 항목.

## 2026-12-24 V14 2차
- 추가(전부 연구용, 매매 미연결): quant_core/{optimal_stopping,microstructure_daily,lppls,rough_vol,path_signatures,info_geometry,causal_stats}.py, scripts/tax_fx_engine.py(계획용 추정) + 각 테스트. pytest 1345, publish --check 통과. 커밋 안 함.
- opus 검토: 1차 4건 APPROVE, 세금 엔진 결함 3건 수정(수정분 재검토 안 함). 2차 4건은 미검토.
- rough vol: OOS 1일 QLIKE 7종목 모두 HAR 에 패배 → 채택 안 함. CCM 은 미래 시점을 쓰는 사후 진단용(매매 피처 금지).
- 다음: V14-04(TDA), V14-08(e-값 읽기 전용 보고), V14-09/10, 2차 4건 검토.

- V14 batch3(2026-12-24T08:19:58Z): tda_topology·crowding·derivatives_rnd·stress_monte_carlo·evalue_report 추가, 거래 미연결. 테스트 1386. 다음: V14-09·15·16·19. 미커밋.

- V14-09(2026-12-24): quant_core/asset_pricing.py(SDF·HJ, IPCA, 캐리, NSS) 추가, 거래 미연결. 전체 1391 통과 후 입력 검사 보강(해당 모듈만 재실행). 미커밋. 다음: V14-15·16·19·24.

- V14-28·34(2026-12-24): causal_stats 순환이동 p값(판정은 p), scripts/nyse_calendar_check.py. 전체 1558 통과 + 추가분 대상 테스트 통과, 리뷰 APPROVE, 거래 미연결, 미커밋. 다음: V14-21·27·22·35.

- V14(2026-12-24): data/lake 에 French·COT 41계열 첫 수집(FRED 15계열은 ReadTimeout), risk_control gross_cap, CCM period 계절 대조(안 주면 거짓 양성 19/20), doctor 달력 점검, 전진검증 화면 e-값. 전체 1564 통과, 미커밋. 다음: V14-39·40·21.

## V14 세션 8 (2026-12-24)
- 추가: data_lake CLI, COT 쏠림 z(cot_crowding_report.py), 변동성 관리 모멘텀 Tier A(NOT_FALSIFIED, 승격 근거 아님), 인과 퍼즈, 주문 저널 로컬 경로. 주문 연결 없음.
- 남음: FRED 15계열 ReadTimeout, CFTC 2000년 이전 지연 미확인, 리뷰 수정분 재리뷰 안 함. 테스트 1618 통과, 미커밋.
- V14-44·47·49: COT 2000년 이전·2023 ION 공개 지연 보정(누설 수정), H0038 COT 쏠림 IC 0/5 통과(기각), rough QLIKE 실측(EWMA 대비 6종 중 5종, HAR 대비 2종 우위, DM 검정 안 함). 리뷰 지적 수정분 재리뷰 안 함. 미커밋.

## V14 순환 (V14-50·53·55, 2026-12-24)
- H0039(CGO·52주 고가·MAX) 0/3, H0040(신용->SPY 선행) 기각. Tier A, 주문 미연결.
- DM 검정: SPY·QQQ 는 HAR 가 rough 보다 낫고, rough 가 HAR 를 이긴 것은 HYG 뿐(Bonferroni 12회).
- 주의: `dml_partial_linear` 는 겹치는 라벨이면 `lags=0`. 코드 가드는 미구현(V14-57).
- 미커밋.

## 2026-12-24 V14-57·59
- H0041 월말 60/40 흐름 Tier A 통과(기울기 -0.119, 단측 p=0.0014, 위약 +0.057). 재사용 구간·비용 미반영이라 채택 아님.
- dml_partial_linear: label_horizon>1 이면 lags=0 강제. pytest 1632 통과, 미커밋, 별도 검토 없음.

- 12-24 V14-60: H0041 1962-2015 확인. 기울기 -0.134 p=0.0006 통과(v2 재실행), 월중 위약도 -0.070(p=0.051), 비용 차감 -21bp → 전략 기각. 커밋 안 함.
- 12-24 V14-64: H0041 창 위치 k=0..15 중 월말 기울기 2위(k=11 -0.141 이 더 음수). 월말 리밸런싱 기전 근거 약함. V14-62 중단.

- 12-24 V14-52: data_quality.lake_report(읽기 전용) 추가. COT 셧다운 밀린 발표의 공개일 순서 역전(25계열, 며칠치 선반영)을 load_series 에서 늦은 쪽으로 보정. 전체 1637 통과, 리뷰 안 함, 미커밋.

- 12-24 V14-21·48·58·63·65: 화면 행동·Tier A 카드, 스프레드·rough DM 보고. 리뷰 지적(COT 지연 발표 1일 누설, dml 겹침 가드, H0041 위약) 수정. 1647 통과, 화면 육안·수정분 재리뷰 안 함, 미커밋.

- 12-24 V14-69·70·71: tests/test_v14_differential.py 추가(세금·갭 손절·꼬리의존 기준값 대조, 88개 통과, 구현 결함 없음). 전체 1735 통과+2 xfail, publish --check 통과. 별도 검토 없음, 미커밋.

- 12-24 V14-51·67·72·78: 감사 지적 수정(DML 채움 행 제거, PF 가중치 0 예외, COT 공개일 최댓값·NaN 처리), 무거래 봉 제외 스프레드, 함정 사례 추가. DML phi=0.95 xfail 은 18/200 으로 상한에 걸쳐 통과(과대 경향 남음). 1830 통과+1 xfail, publish --check 통과. 수정분 재리뷰 안 함, 미커밋.

- 12-24 V14-77·79·80·81·82: H0039 e-value 화면 문자열 표시, COT 진입 지연 left/right 모두 p>0.01 로 판정 불변(ES 0.081/0.037), DML 소비처는 p·se 조건 AND 라 변경 없음, lambda_L 약한 꼬리 편향 docstring 명시. 전체 1831 통과+1 xfail, publish --check 통과. 화면 육안·별도 검토 안 함, 미커밋.

- 12-24 V14-83·85·87: agent_benchmark --record(토너먼트 장부 누적), nu 민감도 측정(docs/NEXT.md), 스프레드 추정 이상 봉 chaos 시험. 전체 1878 통과+1 xfail, publish --check 통과. 별도 검토 없음, 미커밋.

- 12-24 V17 1회전: structural_arb_lab(+funding_data)·rd_agent_quant·quant_core/lob_microstructure 신설. 차익·RD 모두 REJECTED(캐리 초과 샤프 0.64, 2배비용 0.38, cost_2x 만 통과). 검토 지적(유휴자본 rf, e bound, 날짜 공백, 시행 1개 PBO) 수정. 전체 1932 통과+1 xfail(수정 전), 수정 후 대상 32 통과, 수정분 재리뷰 안 함, 미커밋. LOB 는 합성 자료뿐. 채점기 JS 오류는 오탐(node --check 통과), 채점기 pytest 제한 300초 < 실제 443초.

- 12-24 V17 2회전: 감사 결함 5건+RD 숲 옛 보상 수정(호가 반올림, 표류 회전율 비용, 결측 수익, 슬리브 무비용 재배분). 두 결과 재실행 REJECTED 유지. pytest-xdist 로 453초→약 2분, 채점 90.0. 마지막 보상 수정은 테스트만(재리뷰 안 함), 미커밋.

## 2026-12-24 V17 순환
- JS import/export 배치만 변경(채점기 오탐 해소, `export` 를 윗줄에 둠). 점수 91.5, 1941 통과+1 xfail, publish --check 통과. 새 알파 시험 없음, 미커밋.

- 12-24 V17 3회전: 코드 변경 없음. 전체 채점 91.5(S5 9.0, 89.0은 --fast 값), pytest 1941+1xfail, publish --check 통과. French 변동성관리 모멘텀 NOT_FALSIFIED(Tier A, 비용 전 롱숏, 승격 근거 아님, 2000- 샤프 0.52). S2 통과 후보 없음(37개 가설 전부 기각).

## 2026-12-24 V17 4회전
- 독립 리뷰 지적 수정: 백테스터 Series 인덱스·갭 손절 잠금, order_fsm 거부 후 체결/ack·PARTIAL 유지, alpha_combiner 현금 수익·결측 손익, 차익 rf 미래값·슬리브 비용. 차등 테스트 기준 1줄을 새 잠금 규칙에 맞춤. 두 연구 REJECTED 유지(차익 초과 샤프 0.68, 2배비용 0.41 / 결합 0.14). 1951 통과+1 xfail, publish --check 통과, 채점 91.5. 미커밋.

- 12-24 V17: 결측 구간 인과 수정(들고 건넘), 결측일 rf·표본 끝 비용, 네팅을 체결량 기준으로(380→63bp/년), order_fsm 거부 뒤 접수·체결은 UNKNOWN. 펀딩 캐리 0.68 REJECTED. 1956 통과+1 xfail, publish --check 통과, 채점 91.5. 리뷰 후 수정분 재리뷰 안 함, 미커밋.

- 12-24 V17: H0042 월말 국채 듀레이션 REJECTED, 네팅 자본 드리프트 수정, execute_order 지정가 누락 VETO. 1961 통과+1 xfail, 점수 91.5.
- 12-25 V17: 점수표 전체 91.5(S5 9/9), 외부 89.0 은 --fast 차이. alpha_combiner 재생성 → REJECTED 유지(순 Sharpe 0.137). 코드 변경 없음, 1971 통과+1 xfail.

- 12-25 V17 점검: 코드 변경 없음. 전체 1971 통과·민감정보 검사 통과, 성적 91.5(S2 21.5/30). 새 가설 시행 안 함(새 자료 없음). rf_daily 시점 확인, 홈 화면 Mac·390px 확인.

- 12-25 V17: MLOFI 실호가(BTCUSDT 4일) 진단 REJECTED(지연 1초 상위 10% 0.22bp < maker 왕복 4bp). 수집은 fetch_market_data.py --lob-sample. 전체 1974 통과+1 xfail(이후 테스트 1개 추가, 대상만 실행), 성적 91.5.

- 12-25 V17: lob_real_eval 판정 분기 시험 추가(제품 코드 변경 없음). 새 알파 시험 없음, S2 통과 후보 없음. 전체 1977 통과+1 xfail, publish --check 통과, 채점 91.5.

- 12-25 01:05 KST 검증 전용: pytest 1977 통과(+1 xfail), publish --check 통과, 채점 91.5(S2만 미달). 새 시험·코드 변경 없음. 전진검증 2일차는 07:05 KST 이후.

- 12-25 V17: H0038 분기선물 베이시스 캐리(Binance 2021~2026-11) REJECTED, 초과샤프 0.48(2배비용 0.23). gate_stats 공용화. 1982+1xfail, publish --check PASS, 점수 91.5. 새 컨텍스트 리뷰 1회.

- 12-25 V17 점검: 전체 채점 91.5, pytest 1982 통과(1 xfail). S2 잔여는 실제 관문 통과 후보 필요. N=345 에서 DSR 0.95 필요 초과 Sharpe 3년 2.65 / 7년 1.73 / 15년 1.18 / 25년 0.92(정규 가정). 코드 변경 없음, 새 시행 추가 안 함.

- 12-25 V17: basis_carry_lab 결측 처리 수정(보유 중 결측일 rf 중복, 오래된 신호 진입, 자료 종료 뒤 rf, 만기 행 결측 시 포지션 고착). H0038 설정 수치·REJECTED 동일. 1986+1xfail, publish --check PASS, 새 컨텍스트 리뷰 1회. 새 알파 시행 없음.
- 12-25 H0039 무기한선물 횡단면 펀딩 캐리(상폐 포함 701종목): REJECTED(DSR 원 0.21·PBO 0.33·최근 20% 샤프 -0.64·e 1.6). 1993 통과, 리뷰에서 판정을 뒤집을 버그 없음. 재조정 금지.

## V17 2026-12-25 03:35 KST
- H0039 극단 변동 28건 사후 진단(중립화해도 기각), 가격 드리프트 시험 추가. pytest 1994 통과 1 xfail, publish --check 통과, 점수 91.5. 통계 관문 통과 후보 없음.

## 2026-12-25 04시 사이클
- 외부 점수 91.5 (pytest 2003 통과, 1 xfail). S2 관문 미달 유지, 새 시행 없음.
- DML 귀무 모의: phi=0.95 오탐률 n=600 0.081, n=2000 0.054. 스튜던트화는 개선 없음, 코드 유지.
- 대시보드 전 탭 1440/390 점검, 보라 로고색 1건 수정.

- 12-25 04:35 H0041(CEF1) CEF NAV discount reversion REJECTED: primary Z252 active Sharpe 0.31 / 2x cost -0.23; pre-declared non-primary LEVEL 0.81 / 0.58 (survivorship-biased universe, not a pass); do not retune or swap primary. pytest 2006 passed, publish --check PASS, opus review: no result-changing defect.

- 12-25 04:47 검증 전용: pytest 2006 통과(1 xfail), publish --check 통과, 무결성 이상 없음, 채점 91.5(--fast 89.0 은 pytest 생략분 2.5). S2 통과 후보 없음, 새 시행·코드 변경 없음. 전진검증 2일차는 07:05 KST 이후.

- 12-25 04:52 V17 검증만: 2006 통과+1 xfail, publish --check 통과, 전체 점수 91.5(외부 89.0 은 --fast). 새 시행·코드 변경 없음. S2 미달.

## 2026-12-25 V17 05시
- H0045 COT 헤징압력 REJECTED(순 0.46, 2x 0.36, dsr_raw 0.147, MDD -45.3%). 장부 id H0042 는 월말 연구와 충돌. 지연 구간 비중 표류·임시휴무 미반영. 재조정 금지.

## 2026-12-25 05시 V17 주기
- DML 소표본(<2000) 플래그, credit_lead 통과 차단(게이트 강화). 신규 시험 없음. 외부 채점 S2 21.5/30 그대로(통과 후보 0).
- 미검증·남음: forward_tracker 2일차 미실행, credit_lead_tier_a.json 미재생성.
- 12-25 V17-문턱: 코드 변경·새 시험 없음. 장부 시행 361 기준 DSR 0.95 필요 순 초과 샤프(정규 근사) 5년 2.06 / 10년 1.45 / 20년 1.03. 2016 통과+1 xfail, publish --check 통과, 원장 정상. 전체 채점 91.5(S2 21.5).
- 12-25 05:4x 검증만: 2016 passed+1 xfail, publish --check 통과, 원장 1건 정상. 신규 시험·코드 변경 없음. forward 2일차는 07:05 KST 이후.
- 12-25 05:45 KST verify-only: 2016 passed +1 xfail, publish --check ok, full score 91.5 (S2 21.5, S5 9.0; external 89.0 = --fast pytest skip). S5 needs no code fix. No new trial (none with a mechanism able to clear the S2 gate). forward_tracker day 2 after 07:05 KST.
- 12-25 05:55 KST verify-only: 2016 passed +1 xfail, publish --check ok, ledger ok(1), 점수 91.5(S2 21.5). 새 시험·코드 변경 없음. 반복 verify-only 는 값이 없음: forward_tracker 2일차는 07:05 KST 이후
- 12-25 06시 V17-검증: 코드 변경·새 시험 없음. 2016 통과+1 xfail, publish --check 통과, 채점 91.5(S2 21.5), 원장 1건 정상. 모의 체결가의 지정가 초과는 비용 보수 쪽이라 유지(주인님 결정 대기). 2일차 기록은 07:05 KST 이후.
- 12-25 06:10 V17: 전체 2016 통과+1 xfail, publish --check 통과, 성적 91.5(S2 21.5). 노트의 "UNKNOWN 뒤 중단·멱등 키 날짜" 테스트 공백은 이미 테스트가 있어 해소됨. 코드 변경·새 시험 없음.
- 12-25 06:15 KST: credit_lead_tier_a.json 재생성(theta -0.0251→-0.0412, 판정 불변 pass=false). 2016 통과+1 xfail, publish --check 통과, 원장 1건. 새 시험 없음. forward 2일차는 07:05 KST 이후.
- 12-25 06:30 KST V17: 코드 변경·새 시험 없음. 2016 통과+1 xfail, publish --check 통과, 전체 91.5(S2 21.5, S5 9.0; 외부 89.0 차이는 --fast 가 pytest 2.5 미가산). 전진검증 2일차는 07:00 KST(NY 17:00) 이후 record|verify.
- 12-25 06:31 KST V17: 코드 변경·새 시험 없음. 전체 채점 91.5(S2 21.5, S5 9.0), publish --check 통과. 외부 89.0의 S5 차이는 --fast 의 pytest 2.5 미가산. forward 2일차는 07:00 KST 이후 record|verify.

- 12-25 06:34 검증 전용: 전체 채점 91.5(S2 21.5, S5 9.0=pytest 성공), publish --check 통과. 새 시행·코드 변경 없음. 전진검증 2일차 record 는 07:00 KST 이후.
- 12-25 06:42 V17 검증만: 2016 통과+1 xfail, publish --check 통과, 전체 점수 91.5(S2 21.5, S5 9.0). 새 시험·코드 변경 없음. 채점기 S2 통과 판정은 산출물의 passed/verdict 문자열만 읽음(파일로 뒤집을 수 있어 손대지 않음). forward 2일차 record|verify 는 07:05 이후.
- 12-25 06:46 V17: pytest rc0, publish --check 통과, 전체 S5 9.0(외부 89.0 은 --fast 차이), S2 21.5(통과 후보 0, 시행 361). 코드 변경·새 시험 없음. 장부 H0042 라벨 충돌은 표기 문제이며 시행 수에는 반영됨. forward 2일차는 07:05 KST 이후.

- 12-25 06:49 KST 검증만: 2016 통과+1 xfail, publish --check 통과. 코드 변경·새 시험 없음. forward 2일차는 17:00 ET 전이라 미기록.
- 12-25 06:55 KST 검증: 전체 채점 91.5(S2 21.5, S5 9.0), publish --check 통과. 코드 변경·새 시험 없음. forward 12-24 기록은 17:00 ET 이후.

- 12-25 07:01 KST V17: 전진검증 12-24 기록 확인(2건, 사슬 정상). 2016 통과+1 xfail, publish --check 통과. S2 요건(정규근사, DSR 0.95, N=362): 연 샤프 10년 1.46 / 20년 1.03. 새 시행·코드 변경 없음.
- 12-25 07:05 KST 검증: 2016 통과+1 xfail, publish --check 통과, 채점 91.5(S2 21.5). forward 12-24 기록은 이미 있었고 원장 2건 정상, 다음 기록은 12-28 장 마감 후. 신규 시험·코드 변경 없음. market_data 146개 미커밋 변경은 이번 작업 전부터 있었고 손대지 않음.

- 12-25 V17: order_fsm UNKNOWN 해제에 증거 요구·스레드 잠금, reconcile 에 미체결·결과불명 주문 대조(리뷰 2회). 2021+1xfail, publish --check PASS, 점수 91.5. 새 알파 시행 없음. 남음: S2, 마지막 2건 수정분 재리뷰 안 함, open_orders 는 ignore_symbols 미적용, market_data/ 갱신분 미커밋(과거 조정가 재작성 10.8만 행).

- 12-25 V17: order_fsm 중복 접수 응답의 UNKNOWN 해제 차단·저널 조회 잠금(0a245d8). 2022+1xfail, publish --check PASS. 새 알파 시행 없음. 남음: S2, evidence 는 문자열만 확인, reconcile 은 orders·open_orders 둘 다 없으면 미체결 대조 생략(호출처 없음), market_data 미커밋.
