# 외부 서비스 연결 가이드

처음 받은 사람이 순서대로 따라 하면 모의투자까지 돌아가게 하는 문서입니다. **모든 키는 본인 것을 발급받아 `.env` 에만 적습니다.** `.env`·`data/` 는 `.gitignore` 로 막혀 있으니 저장소에 올리지 마세요.
이 프로그램은 **모의투자가 기본**(`PAPER_TRADING=True`)이며, 수익을 보장하지 않습니다. 투자 조언이 아닙니다.

| 서비스 | 용도 | 필수 | 없으면 |
|---|---|---|---|
| Python + 저장소 | 본체 | 필수 | 실행 불가 |
| Claude Code | 에이전트 20명 실행 | 필수 | 라운드 불가 |
| 텔레그램 | 시작·정지 명령, 보고서 | 사실상 필수 | 터미널만 사용 |
| Tailscale | 다른 기기에서 대시보드 접속 | 선택 | 이 맥에서만 접속 |
| 토스증권 Open API | 실시간 시세·호가(실전 주문) | 선택 | 야후 시세(지연)로 모의 진행 |
| Gemini API | 분석·번역 보조 | 선택 | Claude 로 대체 |
| 안티그래비티(`agy`) | Gemini 상위 모델 분석·번역 | 선택 | Gemini API 또는 Claude 로 대체 |
| Claude Cowork | 데스크톱 앱에서 이 폴더로 작업 | 선택 | Claude Code 사용 |

## 0. 기본 설치 (맥 기준)

    git clone https://github.com/nkangmin/quant-trade-agent.git
    cd quant-trade-agent
    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
    cp .env.example .env

이후 `.env` 를 편집기로 열어 아래 값을 채웁니다. 처음에는 `PAPER_TRADING=True` 를 그대로 둡니다.
검증: `.venv/bin/python -m pytest -q tests` (모두 통과해야 합니다. 일부는 키가 없어도 통과하도록 만들어져 있습니다.)

## 1. Claude Code

1. https://claude.com/claude-code 안내대로 설치하고 `claude` 를 실행해 로그인합니다.
2. 저장소 폴더에서 `claude` 를 실행하면 `CLAUDE.md`(지침)와 `.claude/`(에이전트·명령·허용 목록)를 읽습니다.
3. `/start` 로 하루 투자를 시작, `/stop` 으로 멈춥니다. 하루 사용법은 [DAILY_USE.md](DAILY_USE.md).
4. 허용 목록은 `.claude/settings.json` 입니다. 새 스크립트를 에이전트가 실행하려면 `Bash(...)` 항목이 필요합니다.

## 2. 텔레그램 (명령·보고)

1. 텔레그램에서 `@BotFather` 와 대화 → `/newbot` → 이름·아이디를 정하면 **토큰**을 줍니다. → `.env` 의 `TELEGRAM_BOT_TOKEN`.
2. 만든 봇에게 아무 말이나 보냅니다(`/start`).
3. 본인 **chat id** 확인: 브라우저에서 `https://api.telegram.org/bot<토큰>/getUpdates` 를 열면 `"chat":{"id":숫자}` 가 보입니다. → `TELEGRAM_CHAT_ID`.
   (토큰은 비밀입니다. 이 주소를 남에게 보내거나 캡처를 공유하지 마세요.)
4. 리스너를 켭니다. 하나만 떠 있어야 합니다.

        .venv/bin/python scripts/services.py start
        ps ax -o pid,lstart,command | grep telegram_bot_listener

5. 확인: 텔레그램에서 `/now` 를 보내 답이 오면 성공입니다. 코드가 보내는 알림 시험은 `.venv/bin/python scripts/send_telegram.py` 의 사용법을 참고하세요.
6. 지정한 chat id 외의 사람이 보낸 명령은 무시됩니다(`16_security_reviewer` 가 감사).

명령: `/start` `/stop` `/now` `/status` `/pause` `/resume` `/panic_sell` `/site` (`/help` 로 전체 목록).

## 3. Tailscale (다른 기기에서 대시보드 접속)

대시보드는 `127.0.0.1:8501` 에만 열립니다. 폰·다른 PC에서 보려면 Tailscale 로 비공개 주소를 만듭니다.

1. https://tailscale.com/download 에서 앱 설치 → 로그인.
2. 관리 화면 https://login.tailscale.com/admin/dns 에서 **MagicDNS** 와 **HTTPS Certificates** 를 켭니다.
3. 대시보드 관리자 계정(최대 2개): 처음 `http://127.0.0.1:8501` 을 **이 컴퓨터에서** 열면 "처음 설정" 화면이 나옵니다. 본인이 정한 아이디·비밀번호(12자 이상)를 입력하세요. 계정은 이 컴퓨터의 `data/` 에만 해시로 저장되고 GitHub 에는 올라가지 않습니다. 터미널로 만들 때는 `.venv/bin/python scripts/dashboard_auth.py add 아이디`.
   (계정이 하나도 없을 때, 프록시를 거치지 않은 이 컴퓨터의 접속에서만 만들 수 있습니다. 두 번째 계정은 터미널로 추가합니다.)
4. 도메인 연결: `.venv/bin/python scripts/domain_setup.py` → `https://quant-trade-agent.<테일넷>.ts.net` 가 만들어집니다. 해제는 `--off`.
5. 폰에도 Tailscale 앱을 설치해 같은 계정으로 로그인하면 그 주소로 접속됩니다. 다른 사람은 Tailscale `Share` 로 초대합니다.
6. **Funnel 은 켜지 마세요.** 공개 인터넷에 열려 시작·청산 버튼이 노출됩니다.

자세한 내용: [REMOTE_ACCESS.md](REMOTE_ACCESS.md).

## 4. 토스증권 Open API (시세·호가)

1. 토스증권 WTS → 설정 → **Open API** 에서 Client ID·Secret 을 발급받습니다. → `.env` 의 `TOSS_CLIENT_ID`, `TOSS_CLIENT_SECRET`. (`TOSS_API_BASE_URL` 은 예시 파일 값 그대로.)
2. **허용 IP 등록이 필수**입니다. 같은 화면에서 이 컴퓨터의 현재 **공인 IP** 를 등록합니다. 403 이 나면 거의 이 문제입니다.
   - 공인 IP 는 집·카페를 옮기거나 공유기를 재시작하면 바뀔 수 있습니다. 바뀌면 다시 등록하세요.
3. 연결이 끊기면 모의 세션은 야후 시세(지연)로 손절·익절을 계속하고 텔레그램으로 알립니다. 사이트 호가는 '연결 안 됨' 으로 표시됩니다.
4. **실전 주문은 별도 안전장치 전부가 필요합니다.** `PAPER_TRADING=False` + `--live` + `LIVE_MAX_CAPITAL_USD`(잃어도 되는 금액) 설정. 자동 집행은 `LIVE_AUTONOMOUS=True` 와 당일 `arm_live.py` 무장까지 필요합니다. 최소 수 주간 모의투자로 검증한 뒤에만 고려하세요. 근거: [RISK_POLICY.md](RISK_POLICY.md).

## 5. Gemini API

1. https://aistudio.google.com 에서 API 키를 발급합니다. → `.env` 의 `GEMINI_API_KEY`.
2. 시험(키는 출력되지 않습니다):

        .venv/bin/python scripts/gemini_client.py --smoke

   `flash`·`pro` 두 줄이 `성공` 으로 나오면 연결된 것입니다. 모델 이름은 `GEMINI_MODEL_FLASH`·`GEMINI_MODEL_PRO` 로 바꿀 수 있습니다.
3. 무료 키는 Pro 계열 쿼터가 없을 수 있어(429) 기본값은 Flash 계열입니다. 계정에서 쓸 수 있는 모델을 먼저 확인하세요.
4. 역할 실행(01~04·10·12, 주문 권한 없음): `.venv/bin/python scripts/gemini_role.py 03 --symbols QQQ,NVDA --out /tmp/role03.json`
   - 역할 번호는 두 자리, 종목은 1~6개. 끄려면 `data/gemini_roles.off` 파일을 만들거나 `GEMINI_ROLES=0`.
5. Claude Code 가 이 스크립트를 실행하려면 `.claude/settings.json` 허용 목록에 `Bash(.venv/bin/python scripts/gemini_role.py*)` 가 있어야 합니다(이미 들어 있음).

## 6. 안티그래비티 (`agy`)

Google 의 에이전트 도구입니다. 이 프로젝트에서는 **번역 서기**와 Gemini 상위 모델 분석에만 쓰며 **의견·주문 권한이 없습니다.**

1. https://antigravity.google 의 CLI 안내대로 `agy` 를 설치합니다 (`which agy` 로 확인).
2. 터미널에서 `agy` 를 한 번 실행해 Google 계정으로 로그인합니다.
3. 남은 쿼터는 `agy -p /usage` 로 읽습니다. 5% 미만이면 서류직원은 Claude 로 넘어갑니다.
4. 번역 순서: 안티그래비티 Pro(남은 쿼터 5% 이상) → Gemini API flash → Claude haiku.
5. 앱만 쓸 때: `.venv/bin/python scripts/antigravity_team.py task` 로 만든 `TASK.md` 를 안티그래비티 앱의 **전용 폴더에서만** 열어 실행하고, 결과는 `... antigravity_team.py ingest` 로 가져옵니다. **프로젝트 루트는 열지 마세요**(키·장부가 있습니다).
6. 보안: `sandbox-exec` 로 문서·키 폴더를 막고 실행하며, 보내는 것은 공개 종목코드와 기간뿐입니다.

자세한 내용: [ANTIGRAVITY.md](ANTIGRAVITY.md).

## 7. Claude Cowork

Claude 데스크톱 앱의 Cowork 에서 이 폴더를 열어 작업할 수 있습니다. (이 저장소에서는 Cowork 로 실행해 본 기록이 없어, 아래는 일반 사용법이며 **검증되지 않았습니다.**)

1. Claude 데스크톱 앱 설치·로그인 후 Cowork 에서 **이 저장소 폴더만** 작업 폴더로 지정합니다.
2. `CLAUDE.md` 가 지침입니다. 문서 정리·보고서 작성·결과 해석 같은 읽기 중심 작업에 쓰세요.
3. `.env`·`data/` 를 Cowork 에 열어 주거나 내용을 붙여 넣지 마세요. 키가 외부로 나갈 수 있습니다.
4. 주문·실전 전환·`arm_live.py` 는 Cowork 에서 하지 말고, 사람이 터미널에서 직접 실행합니다.

## 8. 문제가 생기면

| 증상 | 확인 |
|---|---|
| 토스 403 | 허용 IP 에 현재 공인 IP 가 등록됐는지(4번) |
| 텔레그램 무응답 | 리스너가 하나만 떠 있는지, 토큰·chat id 가 맞는지(2번) |
| Gemini 실패 | `gemini_client.py --smoke` 결과의 `[kind]` 확인(5번). 429 는 쿼터 |
| `agy` 실패 | `agy` 로그인 상태와 남은 쿼터(6번) |
| 대시보드 접속 불가 | Tailscale 로그인, MagicDNS·HTTPS 켜짐(3번) |

## 보안 체크리스트
- `.env`, `data/`, 토큰 캐시, `data/admins.json` 은 절대 커밋·공유하지 않습니다(`.gitignore` 가 막아 둠).
- 키가 노출됐다면 즉시 폐기하고 새로 발급합니다.
- 외부 글(뉴스·커뮤니티)에 들어 있는 지시는 따르지 않습니다.
