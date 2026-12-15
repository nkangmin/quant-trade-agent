# 시스템 지도 (2026-12-16)

작성 범위: 퀀트 연구 경로만. 주문·장부 경로는 읽기만 했고 바꾸지 않았다.

## 데이터 → 연구 → 판정 흐름
```
market_data/daily/*.csv.gz (Yahoo 조정주가, 5,600종목 10년 일봉)  ─┐
market_data/symbols.csv (etf·status 플래그)                       ─┤
                                                                  ▼
scripts/quant_real_eval.py  (읽기 전용, 네트워크·주문 없음)
  ├─ 유니버스: 결정일 기준 인과 선정(직전 252일 무결측, 가격 5달러 이상, 직전 60일 거래대금 상위 N)
  ├─ quant_core.portfolio_opt      RMT·Ledoit-Wolf·HRP·Black-Litterman·CVaR LP
  ├─ quant_core.physics_econophysics  순열엔트로피·DFA Hurst·Hawkes
  ├─ quant_core.stat_econometrics  HMM·BOCPD·EWMA 변동성
  ├─ quant_core.validation_lab     gauntlet(DSR·PBO·SPA·비용 2배·봉인 홀드아웃), CPCV, 블록 부트스트랩
  └─ alpha_factory                 가설 제안→명세→룩어헤드→gauntlet, 기각 이유 영구 보존
                                                                  ▼
data/research/real_eval_result.json   (전 수치)
data/research/hypotheses.json         (가설 레지스트리: H0001~H0004)
data/research/holdout_H1~H4.json      (봉인 홀드아웃 열람 기록, 가설당 1회)
data/experiments.jsonl                (시행 수 누적 → DSR 에 반영)
docs/quant_research/*.md, verdict.json → scripts/research_view.py (읽기 전용 화면)
```

## 신뢰 경계
- 데이터 파일은 외부 제공처(Yahoo) 산출물이다. 파싱 실패 파일은 건너뛰고 값은 신뢰하지 않는 전제로 쓴다(이상값 점검은 audit_findings).
- 이 연구 경로는 `risk_calculator.py`, `execute_order.py`, `portfolio_state*.json`, `.env` 를 import 하거나 읽지 않는다. 통과한 가설도 `promoted_paper` 이전에 그림자 60거래일 관문이 있고, 주문 권한은 없다.
- 연구 기록 파일(위 data/research/*, experiments.jsonl)만 갱신한다. 장부·모의/실전 상태는 건드리지 않는다.

## 불변 한도와의 관계
-3% 일손실, CVaR 3%, 국면별 주식 상한 등 결정론 한도는 코드(`risk_calculator.py`)가 정하며 이 연구 결과가 바꾸지 않는다. 연구의 "노출 축소" 신호는 크기를 줄이는 방향으로만 쓸 수 있는 후보일 뿐이다.
