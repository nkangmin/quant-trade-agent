# V5 E(F1) pod 엔진 (승인·구현됨)

원문(SYSTEM_DIRECTIVE 5.0)이 없어 기존 코드를 바탕으로 새로 제안하는 규칙이다. 숫자는 검증 전 값이며 수익을 뜻하지 않는다.

## 범위
- 신규 `scripts/pod_engines.py`: pod 별 후보를 코드로 고른다. 주문·수량 계산·LLM 호출·외부 호출 없음.
- 실행: `python scripts/pod_engines.py scan [--pod X]` → `data/pod_engine.md`, `data/pod_engine.json`
- 후보 1건: `{symbol, side, reason, ref_only}`. `ref_only=true` 는 주문에 쓰지 않는 참고 신호.
- `engine.py`: 저장된 pod 가 statarb·shield·omni 일 때만 위 후보를 쓴다. micro·event·macro 는 지금 동작 그대로.

## pod 별 규칙
| pod | 후보 | 에이전트 편성 |
|---|---|---|
| micro | 기존 `engine.candidates("beast")` 그대로 | 기존 단타 |
| event | 기존 `engine.candidates("scalp")` 그대로 | 기존 스윙 |
| macro | 기존 `engine.candidates("long")` 그대로 | 기존 장기 |
| statarb | 일봉 252일로 정해 둔 페어 목록을 `engle_granger` 검정. 통과한 페어의 스프레드 z(60일) 절댓값이 2 이상이면 싼 쪽 BUY, 비싼 쪽은 `ref_only` SHORT | 스윙 편성 |
| shield | `vix_ratio > 1` 이거나 국면이 BEAR_CRASH 이면 SGOV·GLD BUY. 아니면 없음. 위험자산 BUY 는 내지 않는다 | 12 → 11 → 18 → 19 |
| omni | 위 다섯 후보의 합집합. `pod_allocation.json` 비중이 0 인 pod 는 뺀다 | 장기 편성 |

statarb 페어 초안: KO/PEP, V/MA, XOM/CVX, HD/LOW, JPM/BAC.

## 안전
- 현물은 롱 전용. SHORT 는 `ref_only` 로만 남긴다. MES/MNQ 헤지 주문은 이번 범위에서 만들지 않는다.
- 한도·VETO 는 기존 `risk_calculator`/`futures_risk` 그대로. 새 주문 경로 없음.
- 자료가 없거나 오래되면(일봉 마지막 날짜가 5일 초과) 후보는 빈 목록.

## 테스트 `tests/test_pod_engines_v5.py` (합성 자료, 오프라인)
- 공적분 페어에서 z 가 벌어지면 싼 쪽만 BUY, 반대쪽은 `ref_only`
- 공적분이 아니거나 |z| < 2 이면 후보 없음
- shield 는 안전자산 BUY 만 낸다
- omni 는 비중 0 인 pod 를 뺀다
- 자료 없음·오래됨 → 빈 목록
- micro·event·macro 의 `engine.plan` 결과가 바뀌지 않는다

## 확인할 점
- statarb 는 롱 다리만 사므로 시장 중립이 아니다. 중립이 꼭 필요하면 지수선물 헤지(모의 장부)를 추가 범위로 잡아야 한다.
- 페어 목록·z 기준 2·VIX 기준 1 은 백테스트하지 않았다.
- 승인 후 변경: statarb pod 일 때만 페어 10종목 매수를 허용한다. 실적일이 확인되지 않으면 거부한다.
