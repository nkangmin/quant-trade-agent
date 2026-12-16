# 시스템 구조 V6 (웹·API·애플 앱)

V4 는 `SYSTEM_ARCHITECTURE_V4.md`, API 계약은 `API_V6.md`, 공동개발 루프는 `AI_CO_DEV.md`. 안전 규칙은 `CLAUDE.md` 그대로다.

## 구성
```
data/ 파일 → dashboard.py build_* → scripts/web_api/ (FastAPI+Uvicorn, REST+SSE, 127.0.0.1:8501)
                                       ├ dashboard/ (빌드 없는 ES Module PWA)
                                       └ apple_app/ (SwiftUI)
밖에서: Tailscale serve → https://quant-trade-agent.<테일넷>.ts.net  (scripts/domain_setup.py, funnel 미사용)
```

## 백엔드 `scripts/web_api/`
- `app.py` 앱 생성·바인딩, `routes.py` 라우트, `security.py` Host 허용 목록·세션·CSRF·보안 헤더·비밀 필드 제거, `sse.py` 바뀐 `data/` 만 `/api/stream` 으로 전송.
- 계정·잠금·세션 만료는 `dashboard_auth.py` 를 그대로 쓴다. 웹 프로세스는 `.env`·토스 키를 읽지 않는다.
- 쓰기는 `/api/command` 등 POST 만이며 시작·청산·분석 실행은 모의투자에서만. 실전 주문 입력 API 는 없다.
- `services.py` 는 대시보드를 `--no-login` 으로 켠다. 프록시를 거친 접속은 그래도 로그인해야 한다(`REMOTE_ACCESS.md`).

## 화면 `dashboard/`
- `app.js` + `js/{api,store,chart,ui}.js` + `js/views/{desk,market,mesh,research,control}.js`, 스타일 `css/{tokens,layout,components}.css`.
- 차트는 로컬 `/vendor/lightweight-charts.js`.

## 애플 앱 `apple_app/`
- iPhone(iOS 18+)·Mac(macOS 15+). 모의투자 명령만 있고 실전 주문·청산·정지 해제는 없다. 설치는 `apple_app/README.md`.
- 확인 범위는 macOS `swift build` 뿐이다.

## V5 분석·위험 모듈 (V6 화면에 표시)
| 파일 | 역할 |
|---|---|
| `microstructure.py` | 호가·체결 지표(15분 이내 자료만) |
| `belief_fusion.py`·`cognitive_round.py` | 양방향 믿음. 주문 게이트 kelly 는 롱 전용, 숏은 참고 값 |
| `pod_engines.py` | pod 별 후보. statarb pod 일 때만 페어 종목 매수 허용 |
| `alpha_dsl.py`·`alpha_factory.py` | JSON AST 화이트리스트(eval 없음), 생존해도 shadow 까지 |
| `portfolio_constructor.py` | 비중 제안만(`data/portfolio_opt.json`). 주문 없음, 한도로 줄이기만 |
| `falsification_watchdog.py` | 가설 무효화 판정. 청산은 `session.py` 가 모의 장부에서만. 자료가 오래되면 경보만 |
| `execute_order.py`→`trade_journal.py` | 체결 비용(TCA) 기록 |

현물 주식·ETF 는 롱 전용이다. 주문은 모두 기존 `risk_calculator`/`futures_risk` 판정을 거친다.

## V7 공동개발 루프 `scripts/ai_co_dev.py`
Gemini 설계·검토, Claude Code 교차검증·구현. 저장소 밖 worktree 의 `co-dev/auto` 에만 커밋하고 푸시하지 않는다. 테스트는 `sandbox-exec` 안에서 돈다. 실제 Gemini·Claude 로는 아직 돌려 보지 않았다.

## 확인 안 된 것
iOS 빌드, 실제 Safari·iPhone 화면, 실제 Gemini·Claude 공동개발 실행.
