# V5 F(F3) 포트폴리오 구성·체결 분석 (승인 대기, 미구현)

원문(SYSTEM_DIRECTIVE 5.0)이 없어 기존 코드를 바탕으로 새로 제안한다. 숫자는 검증 전 값이며 수익을 뜻하지 않는다.

## 범위
1. 신규 `scripts/portfolio_constructor.py`: 후보별 **목표 비중 제안**만 만든다. 주문·수량·LLM·외부 호출 없음.
   - 일봉 252일 → `ledoit_wolf` → `hrp_weights`(기존 `quant_core/portfolio_opt.py` 재사용).
   - 종목당 20% 상한, 국면 주식 상한(BULL 80 / OVERHEATED 50 / SIDEWAYS 60 / BEAR_CRASH 20%)으로 자른다. 남는 비중은 현금으로 둔다(재분배 없음).
   - `ref_only` 후보 제외. 자료가 없거나 5일 넘게 오래되면 빈 제안.
   - 실행: `python scripts/portfolio_constructor.py propose` → `data/portfolio_proposal.json`. 11 이 참고만 한다.
2. `execute_order.py`: 주문의 `decision_price`·`invalidation`·`pod` 를 보존한다.
   - `paper_fill` 은 보유 종목에 `invalidation`·`pod` 를 남긴다(G 감시가 읽는다).
   - `invalidation` 형식: `{"price_below": 숫자}` 또는 `{"until": "YYYY-MM-DD"}`. 형식이 다르면 저장하지 않는다.
3. 체결 분석: `decision_price` 가 있는 체결만 `implementation_shortfall` 로 bps 를 계산해 매매일지(`trade_journal.py`)에 `tca` 로 적는다. 없으면 적지 않는다. 계산 실패는 주문을 막지 않는다.
4. `futures_book.py`: `open_position`/`close_position` 결과에도 같은 `tca`·`invalidation` 을 남긴다(모의 장부 전용).

## 안전
- 한도·VETO 는 기존 `risk_calculator`/`futures_risk` 그대로. 새 주문 경로 없음.
- 제안은 주문 수량을 바꾸지 않는다.

## 테스트 `tests/test_portfolio_constructor_tca_v5.py` (합성 자료, 오프라인)
- 비중이 20%·국면 상한을 넘지 않는다. 오래된 자료면 빈 제안.
- `invalidation`·`pod` 가 보유 종목에 남고, 잘못된 형식은 버린다.
- 불리한 체결이면 `tca.total_bps` 가 양수, `decision_price` 가 없으면 `tca` 없음.
- 선물 장부에도 같은 값이 남는다.

## 한계
- 모의 체결은 지정가 전량 체결이라 TCA 는 결정가와 지정가의 차이만 보여 준다. 실제 시장 충격은 측정하지 못한다.
