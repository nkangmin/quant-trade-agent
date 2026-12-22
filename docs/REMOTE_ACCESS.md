# Quant Trade Agent — 관리자 2명만 들어가는 주소 만들기

목표: `https://<맥이름>.<테일넷>.ts.net` 같은 **도메인 주소**로, 허락한 2명만 접속. 공개 인터넷에는 열지 않습니다.
(이 주소는 Tailscale 이 무료로 주는 도메인입니다. 본인 소유 도메인은 맨 아래 선택지 참고.)

## 1. 관리자 계정 2개 만들기 (1회)

첫 계정은 맥에서 `http://127.0.0.1:8501` 을 열면 나오는 "처음 설정" 화면에서 만들 수 있습니다(계정이 없을 때, 이 맥에서만). 터미널로 만들려면:

    cd "$HOME/Documents/quant-trade-agent"
    source .venv/bin/activate
    python scripts/dashboard_auth.py add 내아이디
    python scripts/dashboard_auth.py add 동료아이디

비밀번호는 12자 이상, 입력해도 화면에 안 보입니다. 3번째 계정은 만들 수 없습니다. 5번 틀리면 15분 잠깁니다.

## 2. Tailscale 설치 (맥, 1회)

1. https://tailscale.com/download 에서 macOS 앱 설치 후 로그인(구글·애플 계정 가능).
2. 웹 관리 화면 https://login.tailscale.com/admin/dns 에서 **MagicDNS** 와 **HTTPS Certificates** 를 켭니다.

## 3. 대시보드를 도메인으로 연결

    cd "$HOME/Documents/quant-trade-agent"
    .venv/bin/python scripts/domain_setup.py

맥 이름을 `quant-trade-agent` 로 바꾸고 `https://quant-trade-agent.<내 테일넷>.ts.net` 주소를 알려 줍니다. 해제는 `--off`. 다른 이름을 쓰려면 `--hostname 이름` (그때 생기는 주소는 `data/dashboard_hosts.txt` 에 자동으로 적힙니다).
**Funnel 은 쓰지 마세요**(공개 인터넷에 열림). 이 화면에는 투자 시작·청산 버튼이 있습니다.

대시보드 서버는 FastAPI+Uvicorn 입니다(처음 한 번 `.venv/bin/python -m pip install -r requirements.txt`). `127.0.0.1:8501` 에만 열리고,
접속을 허용하는 Host 는 `127.0.0.1`·`localhost`·`[::1]`·`quant-trade-agent.<테일넷>.ts.net` 과 `data/dashboard_hosts.txt`·`DASHBOARD_HOSTS` 에 적은 주소뿐입니다.
프록시를 거친 접속은 `--no-login` 으로 켜도 항상 로그인해야 합니다. API 목록은 `docs/API_V6.md`.

## 4. 두 번째 관리자가 접속하게 하기

둘 중 하나:
- 동료도 Tailscale 에 가입한 뒤, https://login.tailscale.com/admin/machines 에서 이 맥의 `Share` 로 동료를 초대 → 동료가 수락하면 같은 주소로 접속됩니다.
- 또는 같은 Tailscale 계정(팀)에 동료를 사용자로 초대합니다(무료 플랜 3명까지).
동료는 3단계의 도메인 주소로 들어가 2번에서 만든 자기 아이디로 로그인합니다.

## 보안 구조 (3겹)
1. Tailscale: 허락한 기기만 주소에 도달.
2. 대시보드 로그인: 아이디·비밀번호(해시 저장), 시도 제한, 12시간 무활동 시 로그아웃.
3. 명령 버튼은 로그인한 관리자만 쓸 수 있고, 직접 주문 입력은 없습니다. 웹의 시작·청산은 모의투자에서만 동작하며, 토스 키는 대시보드 프로세스가 읽지 않습니다.

## 선택: 본인 소유 도메인 (예: qta.내도메인.com)
Cloudflare 에 도메인이 있으면 Cloudflare Tunnel + Access(이메일 허용 목록 2개)로 연결합니다. 터널 대상은 `http://127.0.0.1:8501`,
허용 도메인은 `data/dashboard_hosts.txt` 에 같은 방식으로 추가합니다. Access 정책 없이 터널만 열면 로그인 화면이 인터넷에 노출되니 반드시 Access 를 먼저 설정하세요.

## 맥북이 꺼지면?
맥이 잠들거나 꺼지면 주소도 꺼집니다. 투자하는 날에는 전원을 켜 두고, `/start` 가 실행하는 리스너가 `caffeinate` 로 잠자기를 막습니다.
