# 시스템 아키텍처 V3 — AI 네이티브 퀀트 운용사

V2(사람 흉내 채팅 에이전트)에서 V3로 바뀌는 원칙 다섯 가지.
1. 에이전트 간 내부 통신은 산문이 아니라 **ANIP**(Agent-Native Information Protocol) 타입 JSON 이다.
2. **Claude + Gemini** 이종 모델 메시. 교정 점수(Brier/LogLoss)로 가중하며 다수결은 쓰지 않는다.
3. **결정론 파이썬**이 모든 계산·수량·VETO 를 맡는다. LLM 은 리스크 커널을 번복할 수 없다.
4. 외부 보고서만 한국어(주인님 보고체, 기관 서한 수준). 수치는 장부·텔레메트리 파일에서 결정론으로 계산한다.
5. 과학적 정직: 알파를 지어내지 않는다. 룩어헤드 금지, 시행 수를 `experiments.jsonl` 에 남겨 Deflated Sharpe 에 반영한다.

## M0 감사 요약 (착수 시점)
- 테스트 286개 통과. 의존성은 yfinance·pandas·ta·requests·dotenv 뿐이었다. 이번에 **scipy** 만 추가한다(numpy 는 pandas 와 함께 있음).
- 가볍게 가기 위해 HMM·GARCH·Ledoit-Wolf·HRP·BOCPD·Hawkes·GPD 는 numpy/scipy 로 직접 구현한다.
  `statsmodels`·`scikit-learn`·`arch`·`hmmlearn`·`PyWavelets` 는 **선택** 패키지(없어도 동작, 있으면 교차검증용). Gemini 는 `google-genai` 대신 순수 `requests` REST.
- 재사용: `common.py`(경로·JSON), `usage.py`/`usage_board.py`(Claude 한도), `experiments.py`(시행 장부), `shadow.py`(규칙만 그림자), `scorecard.py`, `xlsx_writer.py`(다중 시트), `letter.py`, `open5_report.py`, `futures_*`(호환 유지).
- 알려진 결함: 헤드리스 `log_step.py step` 권한 거부, `drive_sync.py` 가 `admins.json`·`dashboard_hosts.txt`·`pids/` 를 미러링에서 거르는지 점검 필요(M5).

## 파일 배치
```
scripts/anip.py              Belief Tensor·StressPenaltyTensor 스키마, 검증, 직렬화
scripts/gemini_client.py     Gemini REST(Pro/Flash), 키는 환경변수에서만, 호출 쿼터 추적
scripts/llm_router.py        작업→모델 계약, 폴백 사슬, 프롬프트 주입 정화
scripts/belief_fusion.py     로그오즈 정밀도 가중 융합, JSD, size_multiplier, Falsification Engine
scripts/model_calibration.py 롤링 OOS Brier/LogLoss/Brier Skill → data/model_calibration.json
scripts/usage.py             (기존) + 모델 가족별 쿼터·폴백 기록 → data/usage_board.json
scripts/quant_core/          physics_econophysics, stat_econometrics, portfolio_opt, execution_tca, validation_lab
scripts/alpha_factory.py     가설→명세→인과 테스트→검증 관문→그림자→성적표→모의 승격
scripts/pit_data.py          point-in-time/상장폐지 포함 데이터 어댑터 인터페이스
scripts/institutional_report.py  티어시트(MD·HTML·XLSX·텔레그램), 주간 메모, 월간 LP 서한
```

## ANIP JSON 스키마
Belief Tensor (한 에이전트의 한 종목·한 시계 믿음). 모든 확률·수익률은 숫자이고 설명 문장은 `signal_lineage`(출처 id 배열)와 `falsification_trigger`(검증 가능한 한 줄 조건) 뿐이다.
```json
{
 "anip_version": "1",
 "agent_id": "A-macro-01", "model_family": "claude|gemini|quant_core",
 "model_id": "claude-sonnet-5-5", "ts_utc": "2026-12-16T14:30:00Z",
 "symbol": "NVDA", "horizon_bars": 78,
 "expected_return_bps": 35.0, "return_std_bps": 120.0, "tail_left_5pct_bps": -210.0,
 "p_up": 0.57, "epistemic_uncertainty": 0.30,
 "regime_posterior": {"BULL":0.4,"SIDEWAYS":0.35,"VOLATILE":0.2,"CRASH":0.05},
 "signal_lineage": ["ou_sscore:NVDA:-1.8","news:8f3a"],
 "falsification_trigger": "VIX>28 또는 NVDA 종가<진입가-1.5ATR",
 "information_gain_kl": 0.04
}
```
검증: p_up∈[0,1], regime 합=1(±1e-6), std>0, tail≤0, uncertainty∈[0,1], 수치는 유한. 위반 텐서는 버리고 `rejected` 에 사유를 남긴다.

StressPenaltyTensor (반증 엔진 출력, 반대 모델 가족이 만든다):
```json
{"attacker_family":"gemini","target_family":"claude","symbol":"NVDA",
 "penalties":{"regime_fragility":0.2,"tail_correlation":0.1,"liquidity_cliff":0.0,"factor_crowding":0.3,"hidden_event":0.0},
 "veto_request": false, "evidence_ids": ["..."]}
```
각 값 ∈[0,1]. 합산 페널티는 `size_multiplier` 에 곱해져 크기만 줄인다. `veto_request` 는 **요청**일 뿐이며 결정론 커널이 받아들여도 크기를 0으로 줄이는 것까지다(늘리는 방향의 권한은 없다).

## 수식
- 융합(로그오즈): `z_i = logit(p_i)`, 정밀도 `w_i = c_i · (1-u_i)`, 교정 가중 `c_i = max(ε, BSS_i)`(롤링 OOS Brier Skill, 표본 부족시 1/N 균등에 수축). `z* = Σ w_i z_i / Σ w_i`, `p* = σ(z*)`. 수익률은 정밀도 `1/σ_i²·w_i` 가중 평균.
- 불확실성: `u* = max(Σ w_i u_i/Σ w_i, 가족 누락 페널티)`.
- JSD: 가족별 융합 분포(이진 p_up 과 국면 사후확률 결합)를 `JSD(P‖Q)=½KL(P‖M)+½KL(Q‖M)`, 밑 2 로 [0,1]. `size_multiplier = exp(-λ·JSD)`, λ 기본 3. JSD>0.35 이면 추가 자료 수집 플래그.
- 분수 켈리: `f = κ · (μ/σ²) · (1-u*) · size_multiplier · Π(1-penalty)`, κ≤0.25, 이후 `risk_calculator` 한도로 절단.
- 교정: `Brier = mean((p-y)²)`, `BSS = 1-Brier/Brier_ref(base rate)`, `LogLoss = -mean(y ln p + (1-y)ln(1-p))`.

## Gemini/Claude 라우팅 계약
| 작업 | 모델 | 비고 |
|---|---|---|
| 장문 코퍼스·거시·가설 발굴 | Gemini Pro | 출력은 ANIP JSON 또는 가설 JSON |
| 실시간 이벤트 파싱 | Gemini Flash | 입력은 정화(제어문자·지시문 제거), 출력은 스키마만 |
| 수식 형식화·검증·한국어 리포트 | Claude Opus 급 | 숫자는 파이썬이 준 것만 인용 |
| 알파 구현·적대적 반증·중재 | Claude Sonnet | |
| 감시 | Claude Haiku | |
| 모든 계산 | 결정론 파이썬 | `quant_core`, `risk_calculator` |
폴백: 요청 → 같은 가족 하위 모델 → 다른 가족 → `quant_core` 단독. 가족이 빠지면 남은 가족으로 재가중하고 `epistemic_uncertainty` 를 올린다(가족 누락 페널티 0.25 가산). 리스크 보호(`risk_calculator`, `loss_guard`, `futures_risk`, 서킷브레이커)는 LLM 상태와 무관하게 항상 동작한다. API 키는 `.env` 에서 `common.load_env()` 로만 읽고 로그·텐서에 넣지 않는다. 테스트는 전부 mock.

## 안전 경계
LLM 출력은 크기를 **줄이는** 방향으로만 반영된다. 주문 수량·손절·VETO 는 `risk_calculator.py` 가 정한다. 알파 팩토리·자동 세션·대시보드는 실전 주문을 보내지 않는다(`PAPER_TRADING=True` 기본, 실전은 기존 `--live`+`LIVE_MAX_CAPITAL_USD`+`arm_live.py`).

## 마일스톤 → 상태
M0 문서 · M1 메시/ANIP · M2 quant_core · M3 알파 팩토리 · M4 기관 리포트 · M5 대시보드·보안·최종검증. 진행 기록은 `data/worklog`.

## V3.1 배선 현황 (2026-12-16)
- 라운드: `session.run_round` → `cognitive_round.run_round_symbols`(quant_core 사전분포 + Claude×Gemini + 교차 반증 + JSD 융합, JSD>0.35 재질의 1회) → `anip_bus.publish` + `data/anip_brief.json` → `telemetry.refresh`. 실패는 라운드를 막지 않는다.
- 리스크: `risk_calculator.anip_violations` 는 6시간 이내 신선한 BUY 항목에서 kelly<=0·stress==0·유효상한 초과일 때 VETO 만 한다(완화 불가). Gemini 키가 없으면 불확실성 +0.25 로 kelly 가 0 이 되어 VETO 가 늘 수 있다.
- 마감: `finalize` → `calibrate_outcomes.run`(만기 예측을 실현가격으로 채점, `model_calibration` 갱신, 이중 집계 방지) → `institutional_report.deliver`(일일, 금요일 주간, 월말 월간, 텔레그램 요약+xlsx/html 첨부, 서사는 `verify_narrative_numbers` 가드 통과 시만).
- 실데이터 평가: `scripts/quant_real_eval.py`, 결과 `docs/quant_research/`(verdict REJECTED: QQQ 를 이긴 전략 없음, 생존편향 미보정).
- 검증: `tests/test_v3_e2e_pipeline.py`, JS 문법은 osascript(JXA) 파싱(`tests/test_js_syntax.py`).
- 사용자 조치: `python setup/apply_claude_config.py`(settings 허용 규칙 반영), `python scripts/gemini_client.py --smoke`(키 설정 후).

## V3.2 결함 수정 (2026-12-16)
- 교차 가족 반증: `llm_router` 의 `red_team_claude`/`red_team_gemini` 사슬, `cognitive_round._stress_attacker` 가 반대 가족으로 라우팅.
- 라운드 3단계: `cognitive_round --phase pre`(quant+Gemini, `anip_pre.json`) → `/round n`(Claude ANIP) → `--phase fuse`(융합·반증·발행) → `telemetry.refresh`.
- Gemini 키 미설정은 `gemini_unconfigured` 로 기록하고 size_multiplier 0.80 만 적용(마비 방지). 키가 있는데 런타임 실패면 불확실성 +0.25.
- 마감 발송은 `institutional_report.deliver` 가 일차, 실패 때만 `send_telegram.py` 폴백. `risk_calculator validate` VETO 는 trade_journal 에 기록.
- 알파랩 V2 (`scripts/quant_alpha_lab_v2.py`, H0005~H0009): 5개 모두 기각, verdict REJECTED. 점검 도구 `scripts/doctor_v3.py check|rehearsal|setup-help`.
