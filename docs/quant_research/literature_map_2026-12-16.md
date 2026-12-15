# 문헌 지도 (2026-12-16)

원문 대조 전이다. "채택" 은 코드에 구현해 평가에 썼다는 뜻이지 논문 주장을 검증했다는 뜻이 아니다. 아래 구현은 `scripts/quant_core/` 에 있다.

| 주제 | 수식·가정 요지 | 구현 위치 | 이번 평가 | 결과 요약 |
|---|---|---|---|---|
| Marchenko-Pastur / RMT 디노이즈 | 표본 상관행렬 고유값 중 상한 이하는 잡음 → 평균으로 치환 | `portfolio_opt.rmt_clean_cov` | 채택 | 공분산 품질 직접 검증은 안 함. HRP 성과로만 간접 확인 |
| Ledoit-Wolf 축소 (2004) | 표본·타깃 혼합, 축소계수 해석해 | `portfolio_opt.ledoit_wolf` | 채택(RMT 위에 얹음) | 위와 동일 |
| HRP (López de Prado 2016) | 상관거리 군집+재귀 이분, 역행렬 불필요 | `portfolio_opt.hrp_weights` | 채택 | QQQ 대비 연 7%p 열세(아래 validation_report) |
| Black-Litterman (1992) | 균형수익 + 뷰의 베이지안 혼합 | `portfolio_opt.black_litterman` | 채택(균형 = 거래대금 가중, 뷰 = 12-1 모멘텀) | 시총 없음 → 정식 BL 아님 |
| CVaR 최적화 (Rockafellar-Uryasev 2000) | 시나리오 LP 로 꼬리손실 최소화 | `portfolio_opt.cvar_optimize` | 채택(95%, 종목당 5% 상한) | 낙폭 최소(-27.9%) 이나 수익 열세 |
| HMM 국면 (Hamilton) | 가우시안 방출 3상태, 전방 필터 | `stat_econometrics.gaussian_hmm_fit` | 채택(과거로만 재적합, 63일마다) | H4 에서 개선 근거 없음 |
| BOCPD (Adams-MacKay 2007) | 베이지안 온라인 변화점 | `stat_econometrics.bocpd` | 채택 | 동일 |
| 변동성 타깃팅 (Moreira-Muir 2017) | 실현변동성 역비례 노출 | `quant_real_eval.vol_target_exposure` | 채택(상한 1, 레버리지 없음) | 낙폭은 줄지만 수익이 더 줄어 Sharpe 열세 |
| Hurst / DFA (Peng 1994) | 장기 기억 지수 | `physics_econophysics.dfa_hurst` | 채택(<0.45 시 노출 0.75배) | 단독 기여 확인 못 함 |
| 순열엔트로피 (Bandt-Pompe 2002) | 순서 패턴 분포의 엔트로피 | `physics_econophysics.permutation_entropy` | 채택(H2 필터, H4 무질서 플래그) | 필터가 모멘텀을 개선하지 못함 |
| Hawkes 과정 (Hawkes 1971) | 자기흥분 강도 | `physics_econophysics.hawkes_*` | 채택(급락 사건 강도 상위 10% 시 디리스크) | 단기반전 전략 자체가 비용에 무너짐 |
| Deflated Sharpe (Bailey-López de Prado 2014) | 시행 수·왜도·첨도 보정 | `validation_lab.deflated_sharpe` | 채택(누적 시행 수 반영) | 4개 모두 미달 |
| PBO / CPCV (Bailey et al. 2017, LdP 2018) | 순위 역전 확률, 조합 퍼지 CV | `validation_lab.pbo/cpcv_*` | 채택 | PBO 는 통과했으나 DSR·SPA 가 막음 |
| Reality Check / SPA (White 2000, Hansen 2005) | 데이터 스누핑 보정 우월성 검정 | `validation_lab.hansen_spa` | 채택(QQQ 대비 초과수익 행렬) | 4개 모두 p=1.0 |

## 미채택·후속
- 시계열 모멘텀·횡단면 팩터(요인 모형) 정식 대조, 거래비용 모형(Almgren-Chriss) 연결, 장기기억 변동성(FIGARCH) 등은 이번에 평가하지 않았다.
- 논문 수식·가정의 원문 대조는 별도 검증관 작업이다(`research_view.py` 의 문헌 목록은 모두 미확인).

## 알파 랩 v2 추가 대응 (H0005~H0009)
- H0005 포터블 알파·현금 캐리 + 변화점(Adams-MacKay BOCPD)·Hawkes 급락 군집 꼬리 헷지 → 구현 `stress_score`/`hedge_exposure`. 결과: QQQ 대비 우위 없음.
- H0006 횡단면 멀티팩터(Jegadeesh-Titman 12-1 모멘텀, Ang 등 저변동, Amihud 비유동성, George-Hwang 52주 고가) 달러·베타 중립 롱숏 → `asset_factors`/`ls_schedule`. 결과: 시장중립은 달성, 다중검정 미통과.
- H0007 공적분 페어(Engle-Granger, 칼만 시변 헷지비, OU s-score; Gatev 등 거리 페어) → `select_pairs`/`pair_spread_s`/`ou_positions`. 결과: 순손실.
- H0008 메타라벨링(López de Prado, Advances in Financial ML: 퍼지·엠바고, 보정확률 사이징) → `fit_meta`/`meta_schedules`. 결과: 규칙만보다 열위.
- H0009 변동성 타깃팅(Moreira-Muir)·추세(시계열 모멘텀) 위험예산, 선물 손실예산은 `futures_risk` 상수 재사용 → `risk_budget_exposure`. 결과: 낙폭은 줄었으나 QQQ 대비 CAGR 열위.
모든 출처는 문헌상 알려진 아이디어이며 이 저장소 실데이터에서는 어느 것도 gauntlet 을 통과하지 못했다.
