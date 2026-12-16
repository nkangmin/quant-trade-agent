# PLAN V4 — Quant Trade Agent (승인 대기, 2026-12-16)

원문은 주인님 지시문(V4.0-EXTENDED). 안전 법칙 5개는 그대로 적용한다. 승인 전에는 코드를 바꾸지 않는다.

## 시작 전 해결할 것
1. 실행 환경: 이 Windows 세션에서는 Bash 가 보호 훅 오류로, PowerShell 은 비활성으로 막혀 있다. `.venv` 는 맥용이다. pytest·데이터 수집·리허설·osascript 검사는 맥에서 해야 한다.
2. 원본 위치: `scripts/drive_sync.py` 는 맥 → `내 드라이브/<폴더명>` 한쪽 덮어쓰기다. 지금 폴더(`내 드라이브/개인 프로젝트/웹/...`)가 원본인지 사본인지 확인해야 한다.

## 지시문에서 고쳐서 적용할 항목
- `max_hold_days=0` 은 `positions_review.py:35` 에서 거짓으로 읽혀 "무제한"이 된다. 0 과 None 을 구분하도록 `positions_review`, `session`, `modes` 표시 코드를 함께 고친다.
- `test_modes_safety.py:38` 은 모든 MODES 의 배분 합이 1.0 이어야 한다. 6개 pod 는 별도 `PODS` 정의로 두고 `MODES` 3개는 유지한다.
- H0012 는 H0006 의 홀드아웃 결과를 보고 다시 설계한 것이라 같은 구간은 표본 외가 아니다. H0010~H0015 는 그 구간을 "재사용됨"으로 표시하고, 판정은 사전 등록 뒤의 모의 운용으로 한다.
- Yahoo 연속선물은 롤 조정이 없어 추세 결과가 왜곡되고, 근월물 하나로는 선물 캐리를 계산할 수 없다. H0014 의 캐리는 "자료 없음"으로 두고 추세만 검증한다.
- 현재 S&P 500 구성 종목으로 과거를 검증하면 생존편향이 생긴다. 결과에 명시한다.
- SEC EDGAR 는 User-Agent 연락처를 요구한다. 개인 이메일은 넣지 않고, 필요하면 주인님이 `.env` 로 지정한다.

## 순서 (각 단계 뒤 전체 pytest)
| 단계 | 내용 | 주 파일 | 위험 |
|---|---|---|---|
| M14 | 전 미국 종목, pod 6개, pod_allocator, 기능 노드 | market_data, screener, modes, pod_allocator, cognitive_nodes | 중 |
| M15 | CME 14계약, broker_router(선물→토스 차단) | futures_risk, futures_book, broker_router | 상 |
| M16 | 데이터 수집, 이벤트 피드, gauntlet 수정, 알파랩 V3 | cross_asset_data, sec_macro_feed, validation_lab, quant_alpha_lab_v3 | 중 |
| M17 | 리포트 NA 구분, 대시보드 5탭, 검증, 문서 | institutional_report, telemetry, doctor_v3, dashboard | 상(보안) |

구현자마다 파일을 분리하고, M15·M17 끝에는 리뷰어를 붙인다. 커밋·푸시는 하지 않는다.

## 승인 (2026-12-16)
주인님: 맥용 소스로 전부 구현. 이 Windows PC 에서는 실행하지 않는다 → 모든 코드는 맥에서 pytest 전까지 미검증.

## 모듈 간 약속 (구현자 공통)
- `modes.MODES` 는 beast/scalp/long 3개 그대로(배분 합 1.0). `modes.normalize("1"|"2"|"3")` 결과 불변.
- 새 `modes.PODS`: omni(0)·micro(1)·event(2)·macro(3)·statarb(4)·shield(5). 항목: id, ko, legacy, exchanges, max_hold_days. legacy: micro→beast, event→scalp, macro/omni/statarb/shield→long.
- `modes.set_pod(raw)`: `data/pod.json` 저장 + 대응 legacy 로 `set_mode`. `modes.get_pod()`. `normalize_pod(raw)`.
- 리스크 커널은 더 엄격해지기만 한다. shield 는 안전자산 외 신규 매수 VETO.
- beast `max_hold_days=0`(당일 정리, None 은 무제한).
- `pod_allocator.allocate(...)` → `data/pod_allocation.json` {ts, weights:{pod:w}(합<=1, omni 제외), regime, absorption, bocpd, reasons}.
- `broker_router`: `BrokerUnsupportedAssetError`, `EquityBrokerAdapter`, `FuturesBrokerAdapter`, `route(order)`, `translate_future_to_toss_etf_proxy(order, etf_price)`, `status()` → {equities, futures}.
- CME 14계약: ES MES NQ MNQ YM MYM RTY M2K GC MGC CL MCL ZB ZN. `futures_book.status()["exposure_by_class"]` = {equity_index, metals, energy, rates}.
- `cross_asset_data`: `market_data/cross_asset/`, `market_data/cme_futures/`(이름 ES, NQ…; ^IRX→IRX), `market_data/nyse_daily/`; 형식은 `market_data.py` 일봉과 동일; `load(name, kind)`.
- `data/event_corpus.json`: {ts, events:[{event_id, source, type, symbol, title, date, url}]}.
- 알파랩 V3 결과: `data/research/alpha_lab_v3_result.json`. 실행 전에는 파일을 만들지 않는다.
