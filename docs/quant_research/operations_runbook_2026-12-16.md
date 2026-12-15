# 운영 지침서 (2026-12-16)

연구 평가는 주문 경로와 분리되어 있다. 이 문서는 연구 실행·기록 절차만 다룬다. 모의/실전 운영은 `docs/DAILY_USE.md`, 위험 한도는 `docs/RISK_POLICY.md`.

## 실행
| 목적 | 명령 | 소요 | 기록 |
|---|---|---|---|
| 시험(장부 무기록) | `.venv/bin/python scripts/quant_real_eval.py --top 200 --no-record --out /tmp/x.json` | 약 3분 | 홀드아웃 로그는 임시 폴더. alpha_factory·experiments 에 쓰지 않음 |
| 정식(기록) | `.venv/bin/python scripts/quant_real_eval.py --top 200` | 약 3분 | `data/research/real_eval_result.json`, `hypotheses.json`, `experiments.jsonl`, `holdout_H*.json` |
| 확장 | `--full` (상위 1000종목 실용 상한) | 더 오래 걸림, 미측정 | 위와 동일 |

- 장기 실행은 백그라운드로 돌리고 로그를 본다(`nohup ... > log &`). 포어그라운드 2분 초과 금지.
- 정식 실행은 **새 가설·새 데이터 구간일 때만** 한다. 같은 가설을 다시 기록 모드로 돌리면 `alpha_factory` 가 중복을 막고 홀드아웃 재열람은 오류로 처리된다(통과 불인정).
- 데이터 갱신: `python scripts/market_data.py daily --refresh` 후 새 구간이 생기면 새 가설로 등록한다(홀드아웃을 옮겨 재사용하지 않는다).

## 점검
- 테스트: `.venv/bin/python -m pytest -q tests/test_quant_real_eval.py` (합성 소형 패널·tmp_path, 실데이터는 읽지 않음).
- 화면: 연구 현황 탭(`research_view`). 가설 상태가 소문자(rejected)라 HOLD 로 보이는 표시 불일치가 있다(audit_findings #5).

## 정지·복구·롤백
- 이 경로는 주문을 내지 않으므로 별도 정지 절차가 없다. 실행 중 중단은 해당 프로세스만 종료(PID 로 지정).
- 잘못 기록된 가설은 삭제하지 않는다(알파 팩토리 규칙). 정정은 새 가설·새 메모로 남긴다.
- 롤백: `docs/quant_research/*`, `data/research/*` 는 git 이력으로 되돌린다. `data/` 는 저장소에 올리지 않으므로 `data/backups/` 일일 백업을 사용한다.

## 금지
`.env`·토큰 읽기 금지. 장부(`portfolio_state*.json`)·`emergency_halt`·모의/실전 상태 변경 금지. 연구 통과를 이유로 한도를 완화하지 않는다. 수익은 보장되지 않는다.

## 현재 판정에 따른 다음 일
1. 4개 가설 기각 → 모의 승격 없음. 에이전트·규칙만 장부는 기존 성적표(60거래일) 기준을 그대로 따른다.
2. 후속 연구는 데이터가 먼저다: 상장폐지 포함 PIT 데이터(`scripts/pit_data.py` 어댑터), 시가총액, 실제 체결 비용.
