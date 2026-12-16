# 펀드 조직도

```
주인님
 └ 00 최고 조율자 (Claude Fable, 크레딧이 없으면 Opus)
    ├ 분석팀      01 펀더멘털 · 02 차트 · 03 매크로 · 04 센티먼트
    ├ 토론팀      05 강세 · 06 약세 · 07 가치 · 08 매크로관 · 09 성장 · 10 역발상
    ├ 결정·집행   11 비중배분 · 12 헤지 · 18 리스크(거부권) · 19 집행 · 20 보고
    ├ 개발 점검   13 백테스트 · 14 과최적화 · 15 테스트 · 16 보안 · 17 토큰
    ├ 감시        21 종목 감시원 (보유 종목마다 하나씩 파생, 동시에 최대 5)
    ├ 코덱스 백오피스 (서류 지원만): news-clerk · community-clerk · calendar-clerk · link-clerk
    └ 안티그래비티 번역 서기 (공개 뉴스 제목 번역만)
```

## Claude Code 에이전트 26종
| 번호 | 역할 | 모델 |
|---|---|---|
| 00 | 최고 조율자: 일 배분, 의견 정리, 안티그래비티 지시 | fable (대체 opus) |
| 01 | 펀더멘털 분석 | haiku |
| 02 | 기술적 분석 | haiku |
| 03 | 매크로 분석 | haiku |
| 04 | 뉴스·심리 분석 | haiku |
| 05 | 강세 논거 | sonnet |
| 06 | 약세 논거·반박 | sonnet |
| 07 | 가치투자 관점 투표 | haiku |
| 08 | 거시·자산배분 관점 투표 | haiku |
| 09 | 성장투자 관점 투표 | haiku |
| 10 | 역발상 관점 투표 | haiku |
| 11 | 목표 비중·주문 제안 | opus |
| 12 | 하방 방어(헤지) 제안 | sonnet |
| 13 | 백테스트 | haiku |
| 14 | 과최적화 비판 | haiku |
| 15 | 코드·테스트 리뷰 | sonnet |
| 16 | 보안 감사 | sonnet |
| 17 | 토큰·지침 최적화 | haiku |
| 18 | 리스크 검증·거부 | opus |
| 19 | 승인된 주문 집행 | sonnet |
| 20 | 텔레그램 보고 | haiku |
| 21 | 보유 종목 감시 (종목 수만큼 파생) | haiku |
| 22 | news-clerk 대체: 기사 옮겨 적기 | sonnet |
| 23 | community-clerk 인수: 게시글 제목 | sonnet |
| 24 | calendar-clerk 인수: 일정 목록 | sonnet |
| 25 | link-clerk 인수: 원문 링크 | sonnet |

## 코덱스 백오피스 4역할 (2026-11-28 안티그래비티와 교체)
| 이름 | 하는 일 |
|---|---|
| news-clerk | 기사 제목·날짜·링크 옮겨 적기 |
| community-clerk | 게시글 제목 옮겨 적기, 루머 표시 |
| calendar-clerk | 실적일·공시·결정일 목록 정리 |
| link-clerk | 원문 링크 찾기 (링크 없으면 버림) |

도구는 웹 검색만, 3시간에 한 번, 무료 한도 오류면 Claude 22~25 가 대신합니다.

## 안티그래비티 번역 서기 1명
공개 뉴스 제목을 한국어로 옮깁니다(`translator.py`). macOS `sandbox-exec` 로 문서·드라이브·키 폴더 접근을 막고 실행하며, 남은 토큰 5% 미만이면 Claude 가 인수합니다.

## 상호작용
1. 00 이 `log_step.py order` 로 코덱스에 역할·종목·초점을 지시합니다.
2. 결과는 정제되어 `data/antigravity/digest.md`(백오피스 자료)로 옵니다. 투자팀은 참고만 합니다.

## 코드가 강제하는 것
- 백오피스·번역: 정해진 칸(종목·제목·출처·시각·종류·링크)만 받고, 자기 의견 문장은 버리며, 주문 경로가 없습니다.
- 조율자: 손실 예산·한도·VETO 는 `risk_calculator.py` 가 판정하며 조율자도 뒤집지 못합니다.

## 토큰 비상 규칙 (결제는 하지 않음)
- **Claude 남은 토큰 3% 미만**: 토론·매매 중단. 단타는 당일 정리 원칙: 하루를 넘긴 이월분은 바로 팔고, 당일분은 왕복 비용을 빼고 손해가 아닐 때 팔며, 마감 5분 전에는 손실이어도 정리한다(세션이 없으면 `scripts/winddown.py` 를 다시 실행). 스윙·장기는 코드 분석만. 손절선과 손실 차단기는 모든 보유분에 유지. 텔레그램 안내·매매일지 발송 후 그날 종료.
- **안티그래비티 남은 토큰 5% 미만**: Claude 가 번역을 인수하고 텔레그램으로 알림. 갱신되면 복귀.
- **코덱스 한도 오류**: 그날은 Claude 22~25 가 서류작업을 대신(3시간에 한 번, Claude 사용률 85% 미만).

## V4: 운용 pod 와 기능 노드
에이전트 번호는 그대로 두고 기능 이름만 붙였다(`scripts/cognitive_nodes.py`). pod 는 omni(0)·micro(1)·event(2)·macro(3)·statarb(4)·shield(5)이며 인원을 늘리지 않는다. 상세 `docs/SYSTEM_ARCHITECTURE_V4.md`.

## V3: ANIP 인지 버스
01~10 은 산문 대신 ANIP Belief JSON(`scripts/anip.py`)만 낸다. `belief_fusion.py` 가 교정 가중 로그오즈 풀링과 Claude–Gemini JSD 축소(`exp(-λ·JSD)`)로 합치고, 반대 모델 가족이 반증(StressPenalty)한다. 라우팅은 `llm_router.py`(Gemini Pro/Flash, Claude Opus/Sonnet/Haiku, 한쪽 장애 시 폴백). LLM 은 크기를 줄이는 방향만 가능하며 18 의 VETO 는 불변이다. 버스 `data/anip_bus/latest.json`, 텔레메트리 `data/telemetry.json`. Gemini 활성화 키: GEMINI_API_KEY.
