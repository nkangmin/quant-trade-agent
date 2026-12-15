# 보안 점검 V3

## log_step 권한 거부
- 허용 규칙은 `Bash(python scripts/log_step.py*)` 뿐이다. 에이전트·명령 문서는 모두 `python scripts/log_step.py` 로 쓰고, web_control.py:37 이 `.venv/bin/` 접두어를 금지한다(PATH 의 python 이 .venv).
- 모델이 `.venv/bin/python scripts/log_step.py` 로 부르면 규칙과 맞지 않아 헤드리스 `claude -p` 에서 거부된다(실제 거부 로그는 미확인, 추정 원인).
- 조치안: settings.json allow 에 `Bash(.venv/bin/python scripts/log_step.py*)` 한 줄 추가. 이 세션은 .claude 편집이 막혀 미적용이라 주인님 적용이 필요하다. deny 규칙은 그대로 둔다.

## --no-login / 프록시 경계
- 서버는 항상 127.0.0.1 바인딩이다(dashboard.py make_server, `ThreadingHTTPServer(("127.0.0.1", port)`). --no-login 으로 외부 바인딩이 되는 경로는 없다.
- 로그인 생략은 `_user()` 에서 프록시 헤더(X-Forwarded-For/Proto/Host, Forwarded, Tailscale-User-Login)가 없을 때만 된다. Tailscale serve·Cloudflare 는 이 헤더를 붙이므로 항상 로그인한다.
- 경미한 결함: 헤더를 안 붙이는 순수 TCP 전달(socat, tailscale serve --tcp)이면 우회될 수 있었다. 패치로 Host 가 127.0.0.1/localhost/[::1] 일 때만 생략한다(`_user()`). 테스트는 tests/test_ops_scripts.py.
- drive_sync: admins.json, dashboard_hosts.txt, pids, 환경파일(점env*), 토큰 캐시, live_armed.json 을 미러에서 제외하고 테스트를 붙였다.
