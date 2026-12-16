"""공동개발 루프(ai_co_dev)의 문맥 수집과 안전 실행 도구.

- git 상태, 샌드박스 pytest, doctor 요약, JS 문법, 파일 색인
- read_files: 색인에 있는 파일만 읽는다 (비밀 파일은 거절)
- scrub: 밖(Gemini·화면)으로 나가는 글에서 비밀값을 가린다
- run_proc: 시간 초과 때 프로세스 그룹까지 종료
- sandbox_*: AI 가 쓴 코드는 macOS sandbox-exec 안에서만 실행한다
"""
from __future__ import annotations

import fnmatch
import os
import re
import shutil
import signal
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import publish

ROOT = Path(__file__).resolve().parent.parent
INDEX_DIRS = ("scripts/", "dashboard/", "tests/", "docs/", "apple_app/")
INDEX_FILES = ("CLAUDE.md", "SESSION_NOTES.md", "PLAN_V5.md")
DENY_NAMES = (".env*", "*.pem", "*.key", "admins.json", ".token_cache.json", "live_armed.json", "*token_cache*")
SANDBOX_BIN = "/usr/bin/sandbox-exec"

SECRET_RULES = ("텔레그램 봇 토큰", "API 키", "개인키", "JWT", "값이 채워진 비밀 항목")
SECRET_ENV = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|CHAT_ID|ACCOUNT)", re.I)
ASSIGN = re.compile(r"(?i)((?:api[_-]?key|secret|token|passw(?:or)?d|chat_id|authorization)[\"']?\s*[:=]\s*[\"'])([^\"'\n]{8,})([\"'])")


# ------------------------------------------------------------------ 비밀 가리기
def scrub(text: str, env: dict | None = None) -> str:
    text = str(text)
    env = os.environ if env is None else env
    for k, v in env.items():
        if SECRET_ENV.search(k) and len(str(v)) >= 6:
            text = text.replace(str(v), "[REDACTED]")
    for name, rx in publish.COMPILED.items():
        text = rx.sub("~" if name == "내 컴퓨터 경로" else "[REDACTED]", text)
    text = ASSIGN.sub(r"\1[REDACTED]\3", text)
    return text.replace(str(Path.home()), "~")


def clean_env_for_agent(env: dict) -> dict:
    """Claude 에 넘길 환경에서 증권·텔레그램·Gemini 키를 뺀다."""
    return {k: v for k, v in env.items() if not SECRET_ENV.search(k)}


# ------------------------------------------------------------------ 프로세스
def run_proc(argv: list, cwd=None, env=None, timeout: float = 60, stdin: str | None = None) -> tuple[int, str, str]:
    """(returncode, stdout, stderr). 시간 초과면 프로세스 그룹을 죽이고 returncode=124."""
    p = subprocess.Popen([str(a) for a in argv], cwd=None if cwd is None else str(cwd), env=env, start_new_session=True,
                         stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace")
    try:
        out, err = p.communicate(stdin, timeout=timeout)
        return p.returncode, out, err
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout {timeout}s"
    finally:
        try:                                   # 남은 자식까지 정리
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        p.wait()


# ------------------------------------------------------------------ 샌드박스
def _q(path) -> str:
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


DASHBOARD_PORT = 8501   # dashboard.DEFAULT_PORT


def _python_dirs(python: Path, closed: list) -> list:
    """파이썬 실행에 필요한 읽기 폴더(venv, 원본 설치). 홈이나 저장소를 통째로 여는 경로는 뺀다."""
    python = Path(python).absolute()
    dirs = {python.parent.parent.resolve(), python.resolve().parent.parent}
    return sorted(d for d in dirs if not any(c == d or d in c.parents for c in closed))


def sandbox_profile(main_root: Path, writable: list, readonly: list = (), python: Path | None = None) -> str:
    """네트워크(localhost 제외, 대시보드 포트 차단)·홈과 저장소 읽기·작업 폴더 밖 쓰기를 막는 SBPL.

    홈·주 저장소 아래는 writable 과 파이썬만 읽을 수 있다. stat(메타데이터)은 pytest 설정 탐색 때문에 허용한다.
    """
    main = Path(main_root).resolve()
    closed = [Path.home().resolve(), main]
    py_ok = _python_dirs(python or main / ".venv" / "bin" / "python", closed)
    deny_read = [main / "data" / n for n in ("admins.json", ".token_cache.json", "live_armed.json")]
    tmp_ok = " ".join(f"(subpath {_q(Path(p).resolve())})" for p in writable)
    lines = [
        "(version 1)", "(allow default)",
        "(deny network*)",
        '(allow network-bind (local ip "localhost:*"))',
        '(allow network-inbound (local ip "localhost:*"))',
        '(allow network-outbound (remote ip "localhost:*"))',
        # no-log 를 빼면 위의 localhost:* 허용이 이 거절을 이긴다 (실제 sandbox-exec 로 확인, 테스트 있음)
        f'(deny network-outbound (remote ip "localhost:{DASHBOARD_PORT}") (with no-log))',
        "(deny appleevent-send)", "(deny lsopen)", "(deny job-creation)",
        '(deny process-exec (literal "/usr/bin/open") (literal "/usr/bin/security") (literal "/bin/launchctl"))',
        "(deny file-read* " + " ".join(f"(subpath {_q(p)})" for p in closed) + ")",
        "(allow file-read-metadata)",
        *(f"(allow file-read* (subpath {_q(p)}))" for p in py_ok),
        '(deny file-read* (regex #"/\\.env[^/]*$") (regex #"/admins\\.json$") (regex #"token_cache[^/]*$") (regex #"/live_armed\\.json$"))',
        f"(allow file-read* {tmp_ok})",
        '(allow file-read* (regex #"/\\.env\\.example$"))',
        "(deny file-read* " + " ".join(f"(literal {_q(p)})" for p in deny_read) + f" (regex #{_q('^' + re.escape(str(main)) + '/[.]env')}))",
        "(deny file-write*)",
        f'(allow file-write* {tmp_ok} (literal "/dev/null") (literal "/dev/tty") (literal "/dev/dtracehelper"))',
    ]
    if readonly:
        lines.append("(deny file-write* " + " ".join(f"(literal {_q(p)}) (subpath {_q(p)})" for p in readonly) + ")")
    return "\n".join(lines) + "\n"


def sandbox_usable(workdir: Path) -> bool:
    """허용 폴더에는 쓰이고 그 밖에는 막히는지 실제로 확인한다."""
    if not Path(SANDBOX_BIN).exists():
        return False
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=workdir) as td:
        inside, outside = Path(td) / "in", Path(td) / "out"
        inside.mkdir()
        outside.mkdir()
        prof = Path(td) / "p.sb"
        prof.write_text(sandbox_profile(ROOT, [inside]), encoding="utf-8")
        ok = run_proc([SANDBOX_BIN, "-f", prof, "/usr/bin/touch", inside / "a"], timeout=20)[0] == 0
        blocked = run_proc([SANDBOX_BIN, "-f", prof, "/usr/bin/touch", outside / "a"], timeout=20)[0] != 0
    return ok and blocked


def sandbox_env(python: Path, tmp: Path) -> dict:
    """키·토큰이 없는 최소 환경."""
    home = Path(tmp) / "home"
    home.mkdir(parents=True, exist_ok=True)
    return {"PATH": os.pathsep.join([str(Path(python).parent), "/usr/bin", "/bin", "/usr/sbin", "/sbin"]), "HOME": str(home),
            "TMPDIR": str(tmp), "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "PAPER_TRADING": "True"}


# ------------------------------------------------------------------ pytest
def run_pytest(targets=("tests",), cwd: Path = ROOT, python: Path | None = None, prefix: list = (), env: dict | None = None,
               tmp: Path | None = None, timeout: float = 600, clip: int = 1500, max_tracebacks: int = 5) -> dict:
    """junit 결과로 통과/실패/건너뜀 ID 를 센다. prefix 는 샌드박스 명령."""
    python = python or Path(cwd) / ".venv" / "bin" / "python"
    with tempfile.TemporaryDirectory(dir=tmp) as td:
        xml = Path(td) / "junit.xml"
        rc, out, err = run_proc([*prefix, python, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={xml}", *targets],
                                cwd=cwd, env=env, timeout=timeout)
        passed, failed, skipped, traces = [], [], [], []
        try:
            cases = list(ET.parse(xml).getroot().iter("testcase"))
        except (OSError, ET.ParseError):
            cases = []
        for c in cases:
            tid = f"{c.get('classname')}::{c.get('name')}"
            bad = c.find("failure")
            bad = c.find("error") if bad is None else bad
            if bad is not None:
                failed.append(tid)
                if len(traces) < max_tracebacks:
                    traces.append(f"{tid}\n{(bad.text or bad.get('message') or '')[-clip:]}")
            elif c.find("skipped") is not None:
                skipped.append(tid)
            else:
                passed.append(tid)
    broken = not cases or (rc != 0 and not failed)
    return {"ok": not broken and not failed, "broken": broken, "returncode": rc, "passed": sorted(set(passed)),
            "failed": sorted(set(failed)), "skipped": sorted(set(skipped)), "tracebacks": traces,
            "tail": (out + err)[-clip:] if broken else ""}


def pytest_summary(r: dict) -> str:
    head = f"passed={len(r['passed'])} failed={len(r['failed'])} skipped={len(r['skipped'])}" + (" (실행 실패)" if r["broken"] else "")
    return "\n".join([head, *r["failed"][:20], *r["tracebacks"], r["tail"]]).strip()


# ------------------------------------------------------------------ git·진단·JS
def git_summary(root: Path = ROOT) -> str:
    parts = []
    for title, args in (("branch", ["branch", "--show-current"]), ("status", ["status", "--short"]),
                        ("log", ["log", "--oneline", "-8"]), ("diff --stat", ["diff", "--stat", "HEAD"])):
        rc, out, _ = run_proc(["git", "-C", root, "-c", "core.quotepath=false", "-c", "core.fsmonitor=false", *args], timeout=60)
        parts.append(f"## git {title}\n{out.strip()[:4000] if rc == 0 else '(확인 불가)'}")
    return "\n".join(parts)


def doctor_summary(root: Path = ROOT) -> str:
    try:
        import doctor_v3
        return scrub(doctor_v3.format_rows(doctor_v3.run_check(root)))
    except Exception as e:
        return f"doctor 확인 불가: {type(e).__name__}"


JXA = r"""function run(argv){ ObjC.import('Foundation'); var out=[];
  var AF = Object.getPrototypeOf(async function(){}).constructor;
  argv.forEach(function(p){ var s=$.NSString.stringWithContentsOfFileEncodingError(p,4,$());
    if(!s||s.isNil()){out.push(p+': READ_FAIL');return;}
    var src=ObjC.unwrap(s)
      .replace(/^\s*import\s+(?:[\w*${}\s,]+?\s+from\s+)?['"][^'"\n]+['"]\s*;?/gm,'')
      .replace(/^\s*export\s*(?:\*|\{[^}]*\})(?:\s*from\s*['"][^'"\n]+['"])?\s*;?/gm,'')
      .replace(/^(\s*)export\s+default\s+/gm,'$1void ')
      .replace(/^(\s*)export\s+/gm,'$1')
      .replace(/import\.meta/g,'({})');
    try{ new AF(src); out.push(p+': OK'); }catch(e){ out.push(p+': '+e); } });
  return out.join('\n'); }"""


def check_js(root: Path = ROOT, runner=None) -> list[str]:
    """dashboard 의 JS(vendor 제외) 문법 오류 목록. 빈 목록이면 통과. 코드는 실행하지 않고 해석만 한다."""
    base = Path(root) / "dashboard"
    files = sorted(p for p in base.rglob("*.js") if "vendor" not in p.relative_to(base).parts)
    if not files:
        return []
    osa = shutil.which("osascript")
    if not osa and runner is None:
        return ["osascript 없음: JS 문법을 확인하지 못했습니다"]
    with tempfile.TemporaryDirectory() as td:
        script = Path(td) / "chk.js"
        script.write_text(JXA, encoding="utf-8")
        rc, out, err = (runner or run_proc)([osa, "-l", "JavaScript", script, *files], timeout=60)
    lines = out.strip().splitlines()
    if rc != 0 or len(lines) < len(files):
        return [f"JS 검사 실패: {err.strip()[:300]}"]
    return [line for line in lines if not line.endswith(": OK")]


# ------------------------------------------------------------------ 색인·읽기
def denied_name(rel: str) -> bool:
    parts = Path(rel).parts
    if any(fnmatch.fnmatch(parts[-1].lower(), pat) for pat in DENY_NAMES if parts) and parts[-1] != ".env.example":
        return True
    return rel.startswith("data/pids/") or ".git" in parts


def indexed(rel: str) -> bool:
    if rel.startswith("dashboard/vendor/") or "__pycache__" in rel or denied_name(rel):
        return False
    return rel in INDEX_FILES or rel.startswith(INDEX_DIRS)


def file_index(root: Path = ROOT) -> list[str]:
    root = Path(root)
    rc, out, _ = run_proc(["git", "-C", root, "-c", "core.fsmonitor=false", "ls-files", "-z", "-co", "--exclude-standard"], timeout=60)
    names = out.split("\0") if rc == 0 else [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()]
    return sorted(n for n in set(names) if n and indexed(n) and (root / n).is_file())


def read_files(paths, root: Path = ROOT, max_chars: int = 24000) -> str:
    """색인에 있는 파일만 읽는다. 심볼릭 링크와 .. 를 푼 뒤 판정한다."""
    real_root = Path(root).resolve()
    allowed = set(file_index(real_root))
    out, left = [], max_chars
    for raw in paths or []:
        try:
            real = (real_root / str(raw)).resolve()
            rel = real.relative_to(real_root).as_posix()
        except (ValueError, OSError):
            rel = None
        if rel is None or rel not in allowed or denied_name(rel):
            out.append(f"=== {str(raw)[:200]} ===\nDENIED")
            continue
        if left <= 0:
            out.append(f"=== {rel} ===\n(생략: 분량 초과)")
            continue
        body = real.read_text(encoding="utf-8", errors="replace")
        cut = body[:left]
        left -= len(cut)
        out.append(f"=== {rel} ===\n{cut}" + ("\n(잘림)" if len(cut) < len(body) else ""))
    return scrub("\n".join(out))
