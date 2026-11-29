"""GitHub 에 올리기 전 민감정보 검사 후 커밋·푸시.

  python scripts/publish.py --check          검사만 (지금 브랜치의 커밋 이력 전체)
  python scripts/publish.py "바꾼 내용"       테스트 → 커밋 → 검사 → 푸시

검사에 걸리면 올리지 않는다. 걸린 값은 화면에 찍지 않고 파일 이름과 규칙만 알린다.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

BAD_PATHS = re.compile(r"(^|/)(\.env(?!\.example$)[^/]*|[^/]*token_cache[^/]*|admins\.json|[^/]*\.(pem|key|p12))$|^(data|\.codex|references|logs)/")
RULES = {
    "텔레그램 봇 토큰": r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b",
    "API 키": r"\b(sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{30,}|AIza[\w-]{35}|AKIA[0-9A-Z]{16})",
    "개인키": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "JWT": r"\beyJ[\w-]{10,}\.eyJ[\w-]{10,}\.[\w-]{10,}",
    "값이 채워진 비밀 항목": r"(?m)^[ \t]*(export )?[A-Z_]*(SECRET|TOKEN|API_KEY|APP_KEY|PASSWORD|CHAT_ID|ACCOUNT)[A-Z_]*=[\"']?[A-Za-z0-9_\-:/+]{8,}",
    "개인 이메일": r"[\w.+-]+@(gmail|naver|daum|kakao|icloud|hanmail|outlook|hotmail)\.(com|net)",
    "Tailscale 주소": r"\b[\w-]+\.(?!tail1(234)?\.)[\w-]+\.ts\.net\b",
    "내 컴퓨터 경로": r"/Users/" r"mac\b",
}
COMPILED = {name: re.compile(rx) for name, rx in RULES.items()}
SKIP_CONTENT = ("market_data/", "dashboard/vendor/")


def git(*args: str) -> bytes:
    return subprocess.run(["git", "-C", str(ROOT), "-c", "core.quotepath=false", *args], check=True, capture_output=True).stdout


def findings(path: str, text: str) -> list[tuple[str, str]]:
    out = [(path, "올리면 안 되는 파일")] if BAD_PATHS.search(path) else []
    if not path.startswith(SKIP_CONTENT):
        out += [(path, name) for name, rx in COMPILED.items() if rx.search(text)]
    return out


def scan_history() -> list[tuple[str, str]]:
    """올라갈 브랜치의 모든 커밋, 모든 파일 버전을 본다. 지운 파일도 이력에 남아 있으면 함께 올라가기 때문이다."""
    found: set[tuple[str, str]] = set()
    wanted: list[tuple[str, str]] = []
    for line in git("rev-list", "--objects", "HEAD").decode().splitlines():
        sha, _, path = line.partition(" ")
        if not path:
            continue
        if path.startswith(SKIP_CONTENT):
            found.update(findings(path, ""))          # 압축 시세 자료는 파일 이름만 본다
        else:
            wanted.append((sha, path))
    out = subprocess.run(["git", "-C", str(ROOT), "cat-file", "--batch"], input="".join(f"{s}\n" for s, _ in wanted).encode(),
                         check=True, capture_output=True).stdout
    at = 0
    for _, path in wanted:
        end = out.index(b"\n", at)
        _, kind, size = out[at:end].split()
        body = out[end + 1:end + 1 + int(size)]
        at = end + 2 + int(size)
        if kind == b"blob":
            found.update(findings(path, body.decode("utf-8", "ignore")))
    authors = git("log", "--format=%ae %ce %B", "HEAD").decode()
    if COMPILED["개인 이메일"].search(authors):
        found.add(("커밋 작성자/메시지", "개인 이메일"))
    return sorted(found)


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    if argv[0] != "--check":
        if subprocess.run([sys.executable, str(ROOT / "scripts" / "worklog.py"), "--test"]).returncode:
            print("테스트 실패: 올리지 않았습니다.")
            return 1
        git("add", "-A")
        if git("status", "--porcelain").strip():
            git("commit", "-m", argv[0])
    bad = scan_history()
    if bad:
        print("민감정보 의심 — 올리지 않았습니다:")
        for path, rule in bad:
            print(f"- {path}: {rule}")
        return 1
    print("민감정보 검사 통과")
    if argv[0] == "--check":
        return 0
    if not git("remote").strip():
        print("원격 저장소가 아직 없습니다. 커밋만 했습니다.")
        return 1
    return subprocess.run(["git", "-C", str(ROOT), "push", "-u", "origin", "HEAD"]).returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
