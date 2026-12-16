"""대시보드를 무료 도메인(https://quant-trade-agent.<내 테일넷>.ts.net)으로 연결한다.

  python scripts/domain_setup.py            연결 (Tailscale 앱 설치·로그인을 먼저 해야 한다)
  python scripts/domain_setup.py --off      연결 해제

Tailscale 'serve' 만 쓴다: 초대한 기기에서만 열린다. 누구에게나 공개하는 'funnel' 은 이 스크립트가 쓰지 않는다
(이 화면에는 투자 시작·청산 버튼이 있다).
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA  # noqa: E402

NAME = "quant-trade-agent"
PORT = 8501
HOSTS = DATA / "dashboard_hosts.txt"
APP_CLI = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"


def find_cli() -> str | None:
    return shutil.which("tailscale") or (APP_CLI if Path(APP_CLI).exists() else None)


def dns_name(status: dict) -> str | None:
    name = str((status.get("Self") or {}).get("DNSName") or "").rstrip(".").lower()
    return name if re.match(r"^[a-z0-9-]+(\.[a-z0-9-]+)*\.ts\.net$", name) else None


def run(cli: str, *args: str, runner=subprocess.run) -> str:
    r = runner([cli, *args], capture_output=True, text=True, timeout=90)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip()[:600])
    return r.stdout


def connect(cli: str, runner=subprocess.run, hosts: Path | None = None, hostname: str = NAME) -> str:
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", hostname):
        raise ValueError("이름은 영문 소문자·숫자·하이픈만 쓸 수 있습니다.")
    status = json.loads(run(cli, "status", "--json", runner=runner))
    if status.get("BackendState") != "Running":
        raise RuntimeError("Tailscale 에 로그인되어 있지 않습니다. 메뉴 막대의 Tailscale 에서 로그인한 뒤 다시 실행하세요.")
    run(cli, "set", f"--hostname={hostname}", runner=runner)
    name = None
    for _ in range(20):                      # 이름 변경이 반영될 때까지 잠깐 걸린다 (옛 이름이 먼저 읽힌다)
        name = dns_name(json.loads(run(cli, "status", "--json", runner=runner)))
        if name and name.split(".")[0] == hostname:
            break
        time.sleep(1)
    if not name:
        raise RuntimeError("도메인 이름을 읽지 못했습니다. 관리 화면에서 MagicDNS 와 HTTPS Certificates 를 켜 주세요.")
    run(cli, "serve", "--bg", str(PORT), runner=runner)
    p = hosts or HOSTS
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(name + "\n", encoding="utf-8")
    return f"https://{name}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--off", action="store_true")
    ap.add_argument("--hostname", default=NAME, help=f"테일넷에서 쓸 이 맥의 이름 (기본 {NAME})")
    a = ap.parse_args(argv)
    cli = find_cli()
    if not cli:
        print("Tailscale 이 설치되어 있지 않습니다.\n"
              "1) https://tailscale.com/download 에서 macOS 앱을 설치하고 로그인합니다(무료).\n"
              "2) https://login.tailscale.com/admin/dns 에서 MagicDNS 와 HTTPS Certificates 를 켭니다.\n"
              "3) 이 명령을 다시 실행합니다.")
        return 2
    try:
        if a.off:
            run(cli, "serve", "reset")
            HOSTS.unlink(missing_ok=True)
            print("도메인 연결을 해제했습니다.")
        else:
            print(f"연결됐습니다: {connect(cli, hostname=a.hostname)}\n초대한 기기에서 이 주소로 접속해 관리자 아이디로 로그인하세요.")
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as e:
        print(f"실패: {e}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
