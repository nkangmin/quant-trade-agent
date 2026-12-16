# PLAN V5 — 기능 고도화 (승인 대기)

요구 명세: 2026-12-16 SYSTEM_DIRECTIVE 5.0 (F1~F6, 검증·전달 기준). 이 문서는 순서·파일 소유·안전 해석만 정한다.

## 확인한 사실 (코드 검색)
- `engine.py` ENGINES 는 beast/scalp/long 3개뿐이다.
- `belief_fusion.kelly_fraction` 은 mu<=0 이면 0, `cognitive_round.py` 프롬프트는 "롱 믿음"이다.
- `portfolio_opt` 는 연구 랩에서만 쓰고 `execution_tca` 는 import 하는 곳이 없다.
- `execute_order.paper_fill` 은 reason·horizon·stop·target·mode 만 보존한다.
- `market_data.path_for` 는 점 표기를 그대로 저장한다(`BRK.B_.csv.gz`).
- `institutional_report.py:85` 는 운용 중 빈 항목을 '자료 없음' 으로 적는다.
- V4·V4.1 은 작성만 했고 한 번도 실행하지 않았다(SESSION_NOTES, docs/NEXT.md).

## 안전 해석
- 현물 주식·ETF 는 계속 롱 전용이다. SHORT 는 CME 선물(모의 장부)과 shield 헤지에만 주문이 된다. statarb 숏 다리는 MES/MNQ 헤지 또는 참고 신호로만 남긴다.
- `portfolio_constructor` 는 제안만 만든다. 모든 주문은 기존 `risk_calculator`/`futures_risk` 판정을 거친다. ANIP 은 크기를 줄이기만 한다.
- 무효화 청산은 기존 청산 경로·게이트(PAPER_TRADING, `--live`, 당일 무장)를 그대로 쓰고 새 주문 경로를 만들지 않는다. 규칙 값이 없거나 자료가 오래되면 청산하지 않고 경보만 남긴다.
- DSL 은 JSON AST 화이트리스트만 해석한다(eval/exec 없음). gauntlet 생존자는 shadow 까지만 승격한다.

## 작업 순서와 파일 소유 (같은 물결 안에서 파일이 겹치지 않는다)
| 물결 | 담당 | 파일 | 테스트 |
|---|---|---|---|
| 1 | A (F5 수학) | microstructure.py, market_feed.py, live_feed.py | test_microstructure_and_watchdog_v5 |
| 1 | B (F4) | alpha_dsl.py, alpha_factory.py | test_alpha_dsl_v5 |
| 1 | C (F2) | anip.py, belief_fusion.py, cognitive_round.py | test_bidirectional_anip_v5 |
| 1 | D (F1 데이터) | market_data.py | test_pod_engines_v5 의 BRK-B 부분 |
| 2 | E (F1) | pod_engines.py, engine.py | test_pod_engines_v5 |
| 2 | F (F3) | portfolio_constructor.py, execute_order.py, trade_journal.py, futures_book.py | test_portfolio_constructor_tca_v5 |
| 3 | G (F5 감시) | falsification_watchdog.py, session.py | test_microstructure_and_watchdog_v5 |
| 3 | H (F6 보고) | institutional_report.py, telemetry.py | test_dashboard_and_report_v5 의 보고 부분 |
| 3 | I (F6 화면) | dashboard.py, dashboard/{index.html,app.js,style.css} | test_dashboard_and_report_v5 의 API 부분 |
| 4 | 문서·리뷰 | docs/SYSTEM_ARCHITECTURE_V5.md, CLAUDE.md, AGENTS.md, docs/FUND.md, SESSION_NOTES.md, 리뷰어(opus) 1회 | 전체 pytest |

실패는 디버거로 보낸다. 커밋·푸시는 하지 않는다.

## 검증
현재 이 PC 에서는 실행할 수 없다. `.claude/settings.json` 의 Bash 훅이 맥 venv(`.venv/bin/python`)를 불러 모든 Bash 명령이 차단되고, 이전 세션 지시는 "윈도우에서는 돌리지 않는다" 였다. 훅은 안전장치이므로 다른 셸로 우회하지 않는다. 시작·끝 worklog 게시도 같은 이유로 못 한다.

## 주인님 결정 필요
1. 검증 방법: (가, 권장) 윈도우에서 임시 폴더에 별도 venv 를 만들어 터미널로 pytest 만 실행하는 것을 허용(실주문·키·외부 호출 없음, Bash 훅이 지키던 검사는 이 터미널에는 적용되지 않음) / (나) 코드만 작성하고 맥에서 검증.
