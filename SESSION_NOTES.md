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
