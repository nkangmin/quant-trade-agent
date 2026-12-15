import threading

import dashboard
from test_dashboard import data_dir  # noqa: F401
from test_dashboard_v2 import call


def test_no_login_local_only(data_dir):
    s = dashboard.make_server(0, auth_required=False)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    port = s.server_address[1]
    try:
        assert call(port, "GET", "/api/tickers")[0] == 200                                           # 직접 접속: 로그인 생략
        assert call(port, "GET", "/api/tickers", headers={"X-Forwarded-For": "1.2.3.4"})[0] == 401   # 프록시 경유: 로그인 필요
    finally:
        s.shutdown()
        s.server_close()
