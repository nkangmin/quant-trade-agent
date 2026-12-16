# V4.0 Quant Trade Agent 설계

2026-12-16 작성. **코드만 작성했고 한 번도 실행하지 않았다.** 맥에서 `bash scripts/mac_activate_v4.sh` 를 통과하기 전까지 모두 미검증이다. 남은 문제는 `docs/NEXT.md`.

## 안전 원칙 (V3 와 같음)
- 기본 모의투자. 한도 판정은 코드(`risk_calculator.py`, `futures_risk.py`)가 하며 번복할 수 없다.
- V4 는 규칙을 더 엄격하게만 만든다. pod 비중·기능 노드·외부 이벤트는 참고 자료이고 주문 수량이나 한도를 늘리지 않는다.
- 선물은 모의 장부 전용이다. 실전 모드에서는 모든 선물 주문을 VETO 한다.

## 운용 pod (`scripts/modes.py`)
`MODES` 3종(beast/scalp/long)과 `/start 1|2|3` 은 그대로다. 그 위에 `PODS` 6개를 얹는다.

| 번호 | pod | 기본 모드 | 최대 보유 |
|---|---|---|---|
| 0 | omni | long | 제한 없음 |
| 1 | micro | beast | 당일 정리(0) |
| 2 | event | scalp | 7일 |
| 3 | macro | long | 제한 없음 |
| 4 | statarb | long | 제한 없음 |
| 5 | shield | long | 제한 없음 |

- 전환: `python scripts/modes.py --pod shield`(또는 0~5), 대시보드 "운용 포드". 사이클이 도는 중에는 대시보드 전환이 거부된다. 저장 `data/pod.json`.
- `/start`(`set_mode`)로 다른 모드를 고르면 맞지 않는 pod 는 해제되지만 **shield 는 해제되지 않는다.** pod 전환(`set_pod`)으로만 푼다.
- shield: 주식·ETF 는 안전자산(SGOV·TLT·GLD) 외 신규 매수 VETO. 선물은 금 매수, 보유 롱 명목 안의 지수선물 매도 헤지만 허용.
- `max_hold_days`: 0 은 당일 정리, None 은 무제한.

## pod 배분 (`scripts/pod_allocator.py`)
LLM 없는 결정론 계산. 국면 확률, 흡수비, 변화점 확률, VIX/VIX3M, Brier 를 받아 omni 를 뺀 5개 pod 비중(합 1 이하, 남으면 현금)을 낸다. 자료가 없거나 72시간 넘게 낡으면 보수값을 쓴다. 결과 `data/pod_allocation.json`(텔레메트리 갱신 때도 기록). 참고용이다.

`python scripts/pod_allocator.py [--telemetry 파일] [--vix-term 값] [--dry-run]`

## 선물 (`scripts/futures_risk.py`, `futures_book.py`)
- 14계약: ES MES NQ MNQ YM MYM RTY M2K GC MGC CL MCL ZB ZN. 증거금은 가정값.
- 손실 예산 2.8%(갭 1.5배), 증거금 사용률 60% 초과 진입 금지, 80% 초과 정리, 손익비 1.7, MDD 15%, 만기 5거래일 이내 진입 금지.
- 보유 종목에 추가 진입할 때 손절이 더 넓거나 만기가 다르면 VETO.
- 노출 구분: equity_index / metals / energy / rates.
- 지수선물 명목은 국면 주식 상한에 합산되지 않고 레버리지 상한이 없다(결정 대기).

## 브로커 라우터 (`scripts/broker_router.py`)
주문을 직접 보내지 않는다. 주식·ETF 는 토스 어댑터, 선물은 선물 어댑터로 분류하며 선물이 토스에 닿으면 `BrokerUnsupportedAssetError`. 선물 backend 는 `paper` 만 동작하고 `kis`·`ibkr` 는 거부 스텁이다. `translate_future_to_toss_etf_proxy` 는 ETF 대체 제안만 만들며 18 검증이 필요하다. 현재 주문 경로에는 연결되지 않았다.

## 자료와 이벤트
- `python scripts/market_data.py daily [--exchange all|nasdaq|nyse|sp500] [--refresh]`: 일봉.
- `python scripts/cross_asset_data.py fetch [--refresh]`: ETF(`market_data/cross_asset/`), 선물·지수(`cme_futures/`), NYSE 대형주(`nyse_daily/`). 선물은 Yahoo 연속물(롤 조정 없음).
- `python scripts/sec_macro_feed.py`: SEC 8-K, 연준 RSS, 거시 스냅샷 → `data/event_corpus.json`(14일 보관). 외부 글은 정화한다. 셸 환경변수 `SEC_USER_AGENT` 가 없으면 SEC 만 건너뛴다. `cognitive_round.py` 가 이 파일을 읽는다.

## 알파랩 V3 (`scripts/quant_alpha_lab_v3.py`)
사전 등록 가설: H0010 교차자산 TSMOM, H0011 올웨더 RMT-HRP, H0012 시장중립(H0006 재설계), H0013 섹터 순환, H0014 CME 추세 오버레이, H0015 앙상블.

`python scripts/quant_alpha_lab_v3.py [--top 500] [--out 파일] [--no-record]`

- `--no-record` 는 장부에 남기지 않고 임시 폴더에 쓴다.
- 홀드아웃은 이전 랩에서 이미 본 구간("재사용됨")이라 표본 외가 아니다. 판정은 사전 등록 뒤 모의 운용으로 한다.
- 한계: 생존편향, 롤 미조정, 선물 캐리 자료 없음, 비용·증거금은 가정값.
- **아직 실행하지 않았다. 결과 파일이 없다.**

## 기타
- 기능 노드 00~25 이름: `scripts/cognitive_nodes.py`(에이전트 번호 불변).
- 대시보드 5개 화면: 운용 데스크 / 인지 메시 / 알파 랩 / 기관 보고서 / 시스템·진단.
- 점검: `python scripts/doctor_v3.py check|rehearsal`.
