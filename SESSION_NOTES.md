STATUS: DONE_WITH_CONCERNS (2026-12-17. V5·V6·V7 작성·테스트·리뷰 결함 수정 후 커밋·푸시. 실사용 검증 전)

OWNED_FILES: scripts/, dashboard/, apple_app/, docs/, tests/ (목록은 마지막 커밋 참고)

FACTS/DIFF_SUMMARY:
- 요청: "다 끝나면 커밋하고 푸시하고 핸드오프". 제약: PAPER_TRADING=True, 리스크 커널 VETO, CME 토스 전송 금지, 비밀 설정 파일 읽기 금지, 보고는 주인님 보고체.
- V5: 미시구조·양방향 믿음·pod 엔진·알파 DSL·포트폴리오 제안·무효화 감시·TCA (`PLAN_V5.md`).
- V6: FastAPI `scripts/web_api/`, 화면 `dashboard/`, 애플 앱 `apple_app/`, API `docs/API_V6.md`, 구조 `docs/SYSTEM_ARCHITECTURE_V6.md`.
- V7: 공동개발 루프 `scripts/ai_co_dev.py` (`docs/AI_CO_DEV.md`).
- 리뷰 수정: 웹 resume·리허설 실전 거절, 대시보드에 키 비상속, 모의/실전 표시 정정, co-dev 보호 파일·읽기 제한·8501 차단.
- 주소는 `data/dashboard_hosts.txt` 에만 둔다(코드·문서에는 <테일넷>).

TEST_RESULT:
- 커밋 때 `scripts/publish.py` 가 전체 테스트와 민감정보 검사를 실행(실패하면 올라가지 않음).
- 전체 API 241건, ego lite 5개 화면(390px·1440px) 통과. `swift build` 통과(macOS 만). doctor 리허설 PASS 14 / WARN 1.

OPEN_RISKS/NEXT:
- 미확인: iOS 빌드, 실제 Safari·iPhone, 실제 Gemini·Claude co-dev 실행과 그 권한 규칙.
- co-dev: 보호 파일은 목록 방식이라 새 주문 스크립트는 수동 추가 필요, 8501 외 localhost 포트는 열려 있음.
- 테스트 일부 경로가 실제 data/ 를 읽으려 함(co_dev/backlog.json, experiments.jsonl, research/).
- V4·V4.1 맥 활성화 미실행, statarb 는 시장 중립 아님(백테스트 없음). Tailscale serve 옛 항목, 윈도우 PC 갱신 필요.
다음 (주인님):
1. `.venv/bin/python scripts/services.py stop --all && .venv/bin/python scripts/services.py start`
2. `.venv/bin/python scripts/domain_setup.py`
3. `.venv/bin/python setup/apply_claude_config.py` (doctor: allow 5건 누락)
4. 시험 뒤 `.venv/bin/python scripts/ai_co_dev.py run --cycles 5`
