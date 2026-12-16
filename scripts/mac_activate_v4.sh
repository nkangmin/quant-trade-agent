#!/usr/bin/env bash
# V4 활성화·검증. 맥에서 저장소 루트에서 사용자가 직접 실행한다: bash scripts/mac_activate_v4.sh
# 커밋·푸시·실전 주문은 하지 않는다. .env 를 이 스크립트에서 읽지 않는다.
set -euo pipefail

PY=.venv/bin/python
if [ ! -f scripts/modes.py ] || [ ! -x "$PY" ]; then
  echo "저장소 루트에서 실행해야 하며 .venv/bin/python 이 필요합니다." >&2
  exit 1
fi

STEP="시작"
trap 'rc=$?; "$PY" scripts/worklog.py "V4 활성화 실패: $STEP" --fail || true; exit $rc' ERR
step() { STEP="$1"; echo; echo "== $STEP"; }

"$PY" scripts/worklog.py "V4 활성화·검증 시작"

step "Claude 설정 적용(기존 .claude 는 백업)"
"$PY" setup/apply_claude_config.py

step "전체 테스트"
"$PY" -m pytest -q tests

step "교차자산·선물 일봉"
"$PY" scripts/cross_asset_data.py fetch

step "미국 주식 일봉(S&P 500)"
"$PY" scripts/market_data.py daily --exchange sp500

step "이벤트 피드"
"$PY" scripts/sec_macro_feed.py

step "알파랩 V3 시험(장부 기록 없음)"
"$PY" scripts/quant_alpha_lab_v3.py --no-record

step "점검"
"$PY" scripts/doctor_v3.py check

step "모의 리허설"
REPORT=data/reports/rehearsal_daily.md
rm -f "$REPORT"   # 이전 실행의 리포트로 통과하지 않게 지우고 새로 만든다
"$PY" scripts/doctor_v3.py rehearsal

step "민감정보 검사"
"$PY" scripts/publish.py --check

step "리허설 리포트의 '자료 없음'(NA_MISSING) 0건 확인"
if [ ! -s "$REPORT" ]; then
  echo "이번 실행의 $REPORT 가 없습니다." >&2
  false
fi
# institutional_report.NA_MISSING 문자열. '미집계(운영 전)' 은 세지 않는다.
NA_COUNT=$( { grep -oF '자료 없음' "$REPORT" || true; } | wc -l | tr -d ' ')
if [ "$NA_COUNT" != "0" ]; then
  echo "NA_MISSING ${NA_COUNT}건:" >&2
  grep -nF '자료 없음' "$REPORT" >&2 || true
  false
fi
echo "NA_MISSING 0건"

"$PY" scripts/worklog.py "V4 활성화·검증 스크립트 완료" --done
echo
echo "완료. 위 출력에서 점검의 조치 항목과 알파랩의 SKIP 을 직접 확인하세요(종료코드에 반영되지 않습니다)."
echo
echo "남은 일: 알파랩 V3 를 기록 모드로 실행하세요:  $PY scripts/quant_alpha_lab_v3.py"
echo "  이 실행은 data/research/alpha_lab_v3_result.json 과 장부만 갱신합니다."
echo "  docs/quant_research/validation_report.md 7절과 verdict.json 은 자동 갱신되지 않으므로 결과를 보고 따로 고쳐야 합니다."
echo
echo "선택: 전 종목 일봉은 오래 걸리므로 필요할 때 뒤에서 받으세요:"
echo "  mkdir -p data/logs && nohup $PY scripts/market_data.py daily --exchange all > data/logs/market_data_all.log 2>&1 &"
