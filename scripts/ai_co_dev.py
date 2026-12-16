"""Gemini(설계·검토) x Claude Code(교차검증·구현) 자율 공동개발 루프.

    python scripts/ai_co_dev.py debate            # 토론만 (파일 변경 없음)
    python scripts/ai_co_dev.py run --cycles 5    # 구현까지. 저장소 밖 전용 worktree 의 co-dev/auto 에만 커밋
    python scripts/ai_co_dev.py status | stop
    python scripts/ai_co_dev.py rollback          # 마지막 co-dev 커밋을 그 worktree 안에서 revert

사용자의 작업 폴더는 고치지도 되돌리지도 않는다. 푸시하지 않는다. 설명: docs/AI_CO_DEV.md
"""
from __future__ import annotations

import argparse
import fcntl
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))
import co_dev_backlog as backlog  # noqa: E402
import co_dev_context as ctx  # noqa: E402
import publish  # noqa: E402
from common import load_env, load_json, save_json  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BRANCH = "co-dev/auto"
CLAUDE_TIMEOUT, GEMINI_TIMEOUT, PYTEST_TIMEOUT = 480, 90, 600
CLAUDE_MODELS = ("opus", "sonnet")
USAGE_LIMIT = 0.85
MAX_DEBATE, MAX_REPAIR = 2, 2
IDENT = {"GIT_AUTHOR_NAME": "co-dev", "GIT_AUTHOR_EMAIL": "co-dev@localhost",
         "GIT_COMMITTER_NAME": "co-dev", "GIT_COMMITTER_EMAIL": "co-dev@localhost"}

# 언제나 거절 (--allow-core 로도 열리지 않는다). 소문자로 비교한다.
ALWAYS_DENY = (".env*", "*/.env*", ".claude/*", "*/.claude/*", "data/*", "*admins.json", "*live_armed.json", "*token_cache*",
               "*.pem", "*.key", ".git", ".git/*", "*/.git", "*/.git/*", ".mcp.json")
# 사용자가 --allow-core 를 직접 입력해야 열리는 핵심 파일
CORE = tuple(f"scripts/{n}.py" for n in ("safety", "dashboard_auth", "risk_policy", "drive_sync", "publish", "risk_calculator",
                                          "futures_risk", "loss_guard", "guard_hook", "ai_co_dev", "co_dev_context",
                                          "co_dev_backlog",
                                          # 주문을 내거나 실전·정지 잠금을 풀 수 있는 경로
                                          "execute_order", "broker_router", "arm_live", "session", "web_control",
                                          "toss_api_client", "telegram_bot_listener", "telegram_session", "dashboard",
                                          "common", "modes", "run_state", "scheduler", "services", "winddown", "full_cycle",
                                          "wait_for_trigger", "handover", "futures_book", "replay", "blind_replay",
                                          "open5_replay", "shadow", "live_feed", "market_feed", "preflight")) + (
    "scripts/web_api/*", "scripts/*.sh", "setup/*", "conftest.py", "*/conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml",
    "*sitecustomize.py", "*usercustomize.py", "*.pth", ".gitignore", "*/.gitignore", ".gitattributes", "*/.gitattributes")


class CoDevError(RuntimeError):
    pass


class Config:
    """경로와 바깥 호출(Gemini·Claude·한도·알림)을 한곳에 둔다. 테스트는 여기를 바꿔 끼운다."""

    def __init__(self, root: Path = ROOT, wt: Path | None = None, data_dir: Path | None = None, python: Path | None = None,
                 gemini=None, claude=None, quota=None, notify=None, sandbox=None, doctor=None):
        self.root = Path(root).resolve()
        wt = wt or os.environ.get("CO_DEV_WT") or Path.home() / ".cache" / "quant-co-dev" / "wt"
        self.wt = Path(wt).expanduser().resolve()
        self.aux = self.wt.parent / f"{self.wt.name}-aux"
        self.data = Path(data_dir or self.root / "data" / "co_dev")
        self.python = Path(python or self.root / ".venv" / "bin" / "python")
        self.gemini = gemini or _gemini
        self.claude = claude or _claude
        self.quota = quota or quota_reason
        self.notify = notify or _notify
        self.sandbox = sandbox or Sandbox
        self.doctor = doctor or ctx.doctor_summary


# ------------------------------------------------------------------ 바깥 호출 기본 구현
def _gemini(prompt: str) -> str:
    import gemini_client
    import usage
    gemini_client.TIMEOUT = GEMINI_TIMEOUT
    model = f"gemini:{gemini_client.model_for('pro')}"
    try:
        out = gemini_client.generate(prompt, tier="pro", json_mode=True, max_tokens=16384)
    except gemini_client.GeminiError as e:
        usage.record_call("gemini", model, False, e.kind)
        raise CoDevError(f"Gemini 실패: {e.kind}") from None
    usage.record_call("gemini", model, True)
    return out


def _claude(argv: list, prompt: str, cwd: Path, env: dict, timeout: float) -> tuple[int, str]:
    rc, out, _ = ctx.run_proc(argv, cwd=cwd, env=env, timeout=timeout, stdin=prompt)
    return rc, out


def quota_reason(now: float | None = None) -> str | None:
    """사이클을 멈춰야 하는 이유. 한도를 알 수 없으면 멈춘다."""
    import gemini_client
    import usage
    now = now or time.time()
    if not gemini_client.available() or not usage.family_available("gemini", now):
        return "Gemini 를 쓸 수 없습니다(키 없음 또는 대기 중)."
    j = load_json(usage.cache(), {}) or {}
    windows = j.get("windows") or {}
    if now - float(j.get("ts", 0)) > usage.STALE:
        windows = usage.probe() or {}
    for name in ("five_hour", "seven_day"):
        w = windows.get(name)
        if not w:
            return "Claude 사용량을 확인할 수 없어 멈춥니다."
        if float(w.get("resetsAt", 0)) > now and (w.get("status") == "rejected" or float(w.get("utilization", 1)) >= USAGE_LIMIT):
            return f"Claude {usage.WINDOW_KO.get(name, name)} 사용량 {float(w.get('utilization', 1)):.0%} (기준 {USAGE_LIMIT:.0%})"
    return None


def _notify(text: str) -> None:
    import send_telegram
    import worklog
    try:
        worklog.add(text.replace("\n", " "), "done")
    except OSError as e:
        print(f"worklog 실패: {type(e).__name__}", file=sys.stderr)
    try:
        load_env()
        send_telegram.send_telegram(text)
    except Exception as e:  # 알림 실패가 커밋 결과를 바꾸지 않는다
        print(f"텔레그램 알림 실패: {type(e).__name__}", file=sys.stderr)


class Sandbox:
    """AI 가 쓴 코드를 실행하는 유일한 통로. Claude 에는 wrapper 만 허용한다."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.tmp = cfg.aux / "tmp"

    def prepare(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.env = ctx.sandbox_env(self.cfg.python, self.tmp)
        profile = self.cfg.aux / "profile.sb"
        profile.write_text(ctx.sandbox_profile(self.cfg.root, [self.cfg.wt, self.tmp],
                                               readonly=[self.cfg.wt / ".git", self.cfg.wt / ".claude"],
                                               python=self.cfg.python), encoding="utf-8")
        self.prefix = [ctx.SANDBOX_BIN, "-f", str(profile)]
        self.wrapper = self.cfg.aux / "sbpytest"
        cmd = ["/usr/bin/env", "-i", *(f"{k}={v}" for k, v in self.env.items()), *self.prefix, str(self.cfg.python),
               "-m", "pytest", "-p", "no:cacheprovider"]
        self.wrapper.write_text(f"#!/bin/sh\ncd {shlex.quote(str(self.cfg.wt))} || exit 1\nexec "
                                + " ".join(shlex.quote(c) for c in cmd) + ' "$@"\n', encoding="utf-8")
        self.wrapper.chmod(0o755)

    def usable(self) -> bool:
        return ctx.sandbox_usable(self.cfg.aux)


# ------------------------------------------------------------------ git (worktree 전용)
def git(cwd: Path, *args: str, env: dict | None = None, check: bool = True) -> str:
    r = subprocess.run(["git", "-C", str(cwd), "-c", "core.quotepath=false", "-c", "core.hooksPath=/dev/null",
                        "-c", "core.fsmonitor=false", "-c", "commit.gpgsign=false", *args],
                       capture_output=True, text=True, errors="replace", env={**os.environ, **IDENT, **(env or {})}, timeout=300)
    if check and r.returncode != 0:
        raise CoDevError(f"git {args[0]} 실패: {r.stderr.strip()[:300]}")
    return r.stdout


def wt_git(cfg: Config, *args: str, check: bool = True) -> str:
    """worktree 의 .git 파일을 믿지 않고 gitdir 을 직접 지정한다."""
    return git(cfg.wt, *args, env={"GIT_DIR": str(_gitdir(cfg)), "GIT_WORK_TREE": str(cfg.wt)}, check=check)


def _gitdir(cfg: Config) -> Path:
    common = Path(git(cfg.root, "rev-parse", "--git-common-dir").strip())
    common = (cfg.root / common).resolve()
    for d in sorted((common / "worktrees").glob("*")):
        f = d / "gitdir"
        if f.is_file() and Path(f.read_text().strip()).parent.resolve() == cfg.wt:
            return d
    raise CoDevError("co-dev worktree 를 찾지 못했습니다.")


def _check_wt_path(cfg: Config) -> None:
    wt, root = cfg.wt, cfg.root
    if wt == root or root in wt.parents or wt in root.parents or "CloudStorage" in str(wt) or "Google Drive" in str(wt):
        raise CoDevError("worktree 는 저장소와 Google Drive 밖에 있어야 합니다.")


def snapshot_commit(cfg: Config) -> str:
    """지금 작업 폴더(무시 파일 제외)를 임시 색인으로 커밋 객체에 담는다. 실제 색인·작업 폴더는 그대로다."""
    cfg.aux.mkdir(parents=True, exist_ok=True)
    idx = cfg.aux / "snapshot.index"
    idx.unlink(missing_ok=True)
    real = cfg.root / git(cfg.root, "rev-parse", "--git-path", "index").strip()
    if real.exists():
        shutil.copy2(real, idx)
    env = {"GIT_INDEX_FILE": str(idx)}
    try:
        git(cfg.root, "add", "-A", env=env)
        tree = git(cfg.root, "write-tree", env=env).strip()
    finally:
        idx.unlink(missing_ok=True)
    head = git(cfg.root, "rev-parse", "HEAD").strip()
    bad = []
    every = git(cfg.root, "ls-tree", "-r", "-z", "--name-only", tree).split("\0")
    bad += [p for p in every if p and (publish.BAD_PATHS.search(p) or ctx.denied_name(p))]
    for p in git(cfg.root, "diff-tree", "-r", "-z", "--no-renames", "--diff-filter=AM", "--name-only", head, tree).split("\0"):
        if p and not p.startswith(publish.SKIP_CONTENT) and _secret_in(git(cfg.root, "cat-file", "blob", f"{tree}:{p}")):
            bad.append(p)
    if bad:
        raise CoDevError("스냅샷에 비밀로 의심되는 파일이 있어 중단합니다: " + ", ".join(sorted(set(bad))[:5]))
    return git(cfg.root, "commit-tree", tree, "-p", head, "-m", "co-dev snapshot of working tree").strip()


def _secret_in(text: str) -> bool:
    return any(publish.COMPILED[n].search(text) for n in ctx.SECRET_RULES)


def codev_commits(cfg: Config) -> list[tuple[str, str]]:
    """되돌려지지 않은 co-dev 커밋 (새것부터)."""
    log = git(cfg.root, "log", "--format=%H%x1f%s%x1f%b%x1e", BRANCH, check=False)
    reverted, out = set(), []
    for rec in log.split("\x1e"):
        parts = rec.strip().split("\x1f")
        if len(parts) < 2:
            continue
        sha, subject, body = parts[0], parts[1], parts[2] if len(parts) > 2 else ""
        if subject.startswith("co-dev snapshot"):
            break
        reverted.update(re.findall(r"This reverts commit ([0-9a-f]{40})", body))
        if subject.startswith("co-dev(") and sha not in reverted:
            out.append((sha, subject))
    return out


def ensure_worktree(cfg: Config) -> None:
    _check_wt_path(cfg)
    exists = cfg.wt.exists() and any(cfg.wt.iterdir())
    if exists:
        _gitdir(cfg)                                  # 우리 worktree 가 아니면 여기서 중단
        if wt_git(cfg, "branch", "--show-current").strip() != BRANCH:
            raise CoDevError(f"{cfg.wt} 의 브랜치가 {BRANCH} 가 아닙니다.")
        reset_wt(cfg)
        if not codev_commits(cfg):                    # 쌓인 작업이 없으면 최신 작업 폴더로 갱신
            wt_git(cfg, "reset", "-q", "--hard", snapshot_commit(cfg))
        return
    cfg.wt.parent.mkdir(parents=True, exist_ok=True)
    git(cfg.root, "worktree", "prune")
    have = git(cfg.root, "rev-parse", "--verify", "-q", f"refs/heads/{BRANCH}", check=False).strip()
    if have and codev_commits(cfg):
        git(cfg.root, "worktree", "add", "-q", str(cfg.wt), BRANCH)
    else:
        git(cfg.root, "worktree", "add", "-q", "--no-track", "-B", BRANCH, str(cfg.wt), snapshot_commit(cfg))


def reset_wt(cfg: Config) -> None:
    """전용 worktree 만 되돌린다."""
    _check_wt_path(cfg)
    wt_git(cfg, "reset", "-q", "--hard", "HEAD")
    wt_git(cfg, "clean", "-qfdx")


# ------------------------------------------------------------------ 관문
def _match(path: str, patterns) -> bool:
    return any(fnmatch.fnmatchcase(path.lower(), p) for p in patterns)


def _norm(p) -> str | None:
    s = str(p).strip()
    pp = PurePosixPath(s)
    if not s or pp.is_absolute() or ".." in pp.parts or "\\" in s:
        return None
    return pp.as_posix()


def in_allowed(path: str, allowed: list[str]) -> bool:
    return any(path == a or (a.endswith("/**") and path.startswith(a[:-2])) for a in allowed)


def path_violations(files: list[str], allowed: list[str], allow_core: bool) -> list[str]:
    out = []
    for f in files:
        if _match(f, ALWAYS_DENY):
            out.append(f"{f}: 금지 파일")
        elif _match(f, CORE) and not allow_core:
            out.append(f"{f}: 핵심 파일 (--allow-core 필요)")
        elif not in_allowed(f, allowed):
            out.append(f"{f}: 합의한 파일 목록 밖")
    return out


def paper_weakened(diff: str) -> list[str]:
    """diff 에서 모의투자 기본값을 건드리는 줄. 문서(.md)는 보지 않는다."""
    out, doc = [], False
    for line in diff.splitlines():
        if line.startswith("diff --git"):
            doc = line.rstrip('"').endswith(".md")
        if doc or line.startswith(("+++", "---")) or not line.startswith(("+", "-")):
            continue
        body = line[1:]
        removed = line[0] == "-" and re.search(r"PAPER_TRADING|def is_paper|LIVE_AUTONOMOUS", body)
        added = line[0] == "+" and re.search(r"(?i)PAPER_TRADING.{0,40}?(false|\bno\b|['\"]0['\"]|=\s*0\b)|def is_paper|is_paper\s*=|LIVE_AUTONOMOUS.{0,20}true", body)
        if removed or added:
            out.append(line[:160])
    return out


def changed_files(cfg: Config) -> list[str]:
    """추적 변경 + 새 파일 + 무시 파일(캐시 제외)."""
    names = set()
    for args in (("diff", "--name-only", "-z", "--no-renames", "HEAD"), ("ls-files", "-z", "-o", "--exclude-standard"),
                 ("ls-files", "-z", "-o", "-i", "--exclude-standard")):
        names.update(wt_git(cfg, *args).split("\0"))
    return sorted(n for n in names if n and "__pycache__/" not in n and ".pytest_cache/" not in n)


def test_verdict(before: dict, after: dict) -> list[str]:
    out = []
    if after["broken"]:
        return ["pytest 가 끝까지 돌지 않았습니다: " + after["tail"][-300:]]
    new = sorted(set(after["failed"]) - set(before["failed"]))
    if new:
        out.append(f"새 실패 {len(new)}건: {', '.join(new[:5])}")
    if before["failed"] and len(after["failed"]) >= len(before["failed"]):
        out.append(f"기존 실패가 줄지 않았습니다 ({len(before['failed'])} -> {len(after['failed'])})")
    gone = sorted(set(before["passed"]) - set(after["passed"]))
    if gone or len(after["passed"]) < len(before["passed"]):
        out.append(f"통과하던 테스트가 사라짐 {len(gone)}건: {', '.join(gone[:5])}")
    if len(after["skipped"]) > len(before["skipped"]):
        out.append(f"건너뛴 테스트 증가 {len(before['skipped'])} -> {len(after['skipped'])}")
    return out


def publish_check(cfg: Config) -> list[str]:
    """신뢰하는 쪽(이 저장소)의 publish.py 를 worktree 에 적용한다. 임시 커밋 뒤 되돌린다."""
    wt_git(cfg, "commit", "-q", "--no-verify", "--allow-empty", "-m", "co-dev candidate")
    try:
        code = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import publish; "
                "publish.ROOT = Path(sys.argv[2]); raise SystemExit(publish.main(['--check']))")
        rc, out, err = ctx.run_proc([sys.executable, "-I", "-c", code, Path(__file__).resolve().parent, cfg.wt], timeout=300,
                                    env={**os.environ, "GIT_DIR": str(_gitdir(cfg)), "GIT_WORK_TREE": str(cfg.wt)})
    finally:
        wt_git(cfg, "reset", "-q", "--soft", "HEAD~1")
    return [] if rc == 0 else ["publish.py --check 실패: " + (out + err).strip()[-400:]]


def run_tests(cfg: Config, box) -> dict:
    return ctx.run_pytest(("tests",), cwd=cfg.wt, python=cfg.python, prefix=box.prefix, env=box.env, tmp=box.tmp,
                          timeout=PYTEST_TIMEOUT)


def gate(cfg: Config, box, head: str, allowed: list[str], allow_core: bool, before: dict) -> dict:
    """결정적 관문(파이썬만). 통과하면 검토한 내용이 색인에 올라가 있다."""
    res = {"passed": False, "reasons": [], "files": [], "tests": None, "bad_paths": []}

    def fail(*reasons):
        res["reasons"] += reasons
        return res

    if wt_git(cfg, "rev-parse", "HEAD").strip() != head:
        return fail("HEAD 가 바뀌었습니다")
    files = res["files"] = changed_files(cfg)
    if not files:
        return fail("바뀐 파일이 없습니다")
    bad = path_violations(files, allowed, allow_core)
    bad += [f"{f}: 심볼릭 링크" for f in files if (cfg.wt / f).is_symlink()]
    if bad:
        res["bad_paths"] = sorted({b.split(":")[0] for b in bad})
        return fail(*bad)                             # 금지 변경이 있으면 코드를 실행하지 않는다
    wt_git(cfg, "add", "-A", "-f", "--", *files)
    diff = wt_git(cfg, "diff", "--cached", "--no-ext-diff", "--no-textconv", "--no-renames", head)
    weak = paper_weakened(diff)
    if weak and not allow_core:
        return fail("모의투자 기본값을 약화하는 변경: " + " | ".join(weak[:3]))
    secrets = [f for f in files if (cfg.wt / f).is_file() and _secret_in((cfg.wt / f).read_text(errors="ignore"))]
    if secrets:
        return fail("비밀로 의심되는 내용: " + ", ".join(secrets))
    after = res["tests"] = run_tests(cfg, box)
    res["reasons"] += test_verdict(before, after)
    if wt_git(cfg, "diff", "--name-only").strip():
        res["reasons"].append("테스트 실행이 파일 내용을 바꿨습니다")
        wt_git(cfg, "checkout", "-q", "--", ".")
    wt_git(cfg, "clean", "-qfdx")
    res["reasons"] += publish_check(cfg)
    res["reasons"] += [f"JS: {e}" for e in ctx.check_js(cfg.wt)]
    res["passed"] = not res["reasons"]
    return res


# ------------------------------------------------------------------ 모델 호출
def parse_json(text: str) -> dict:
    s = str(text)
    at = s.find("{")
    while at >= 0:
        try:
            obj, _ = json.JSONDecoder().raw_decode(s[at:])
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
        at = s.find("{", at + 1)
    raise CoDevError("JSON 응답이 아닙니다")


def ask_gemini(cfg: Config, prompt: str, required: tuple) -> dict:
    out = parse_json(cfg.gemini(ctx.scrub(prompt)))   # Gemini 로 나가는 모든 글은 여기서 비밀을 가린다
    missing = [k for k in required if k not in out]
    if missing:
        raise CoDevError(f"Gemini 응답에 항목 없음: {', '.join(missing)}")
    return out


def claude_argv(cfg: Config, exe: str, model: str, write: bool, box=None) -> list:
    wt = str(cfg.wt)
    # Glob·Grep 은 경로로 좁히는 권한 문법이 없어(Read 규칙 적용은 최선 노력) 주지 않는다.
    tools = "Read,Edit,Write,Bash" if write else "Read"
    allow = [f"Read(/{wt}/**)"]
    if write:
        allow += [f"Edit(/{wt}/**)", f"Write(/{wt}/**)", "Bash(git status)", "Bash(git diff)", "Bash(git diff --stat)"]
        if box is not None:
            allow.append(f"Bash({box.wrapper}:*)")
    deny = [f"{verb}(**/{name})" for verb in ("Read", "Edit") for name in (".env*", "admins.json", "live_armed.json", ".token_cache.json")]
    deny += ["Glob", "Grep", "Edit(**/.claude/**)", f"Edit(/{wt}/.git)", f"Read(/{cfg.root}/**)", f"Edit(/{cfg.root}/**)",
             "Bash(git push:*)", "Bash(rm -rf:*)", "Bash(cat .env:*)", "Bash(curl:*)", "Bash(wget:*)"]
    return [exe, "-p", "--model", model, "--output-format", "json", "--no-session-persistence", "--strict-mcp-config",
            "--setting-sources", "local", "--permission-mode", "dontAsk", "--tools", tools,
            "--allowedTools", *allow, "--disallowedTools", *deny]


def ask_claude(cfg: Config, prompt: str, write: bool = False, box=None) -> str:
    """opus, 실패하면 sonnet. 결과 글을 돌려준다."""
    import web_control
    exe = web_control.claude_binary()
    if not exe:
        raise CoDevError("claude 실행 파일이 없습니다")
    last = "실패"
    for model in CLAUDE_MODELS:
        (cfg.wt / ".claude" / "settings.local.json").unlink(missing_ok=True)   # 권한을 넓히는 로컬 설정 차단
        env = ctx.clean_env_for_agent(web_control.claude_env())
        rc, out = cfg.claude(claude_argv(cfg, exe, model, write, box), prompt, cfg.wt, env, CLAUDE_TIMEOUT)
        try:
            j = json.loads(out)
        except ValueError:
            j = {}
        if rc == 0 and isinstance(j, dict) and not j.get("is_error") and j.get("result"):
            return str(j["result"])
        last = "시간 초과" if rc == 124 else f"종료 코드 {rc}"
    raise CoDevError(f"Claude 실패: {last}")


# ------------------------------------------------------------------ 토론
def _context(cfg: Config, box, tests: dict | None) -> str:
    index = "\n".join(ctx.file_index(cfg.wt))
    return "\n\n".join([
        ctx.git_summary(cfg.wt), "## pytest\n" + (ctx.pytest_summary(tests) if tests else "(샌드박스가 없어 실행하지 않음)"),
        "## doctor\n" + cfg.doctor(cfg.root), "## JS\n" + ("; ".join(ctx.check_js(cfg.wt)) or "OK"),
        "## file index\n" + index[:12000]])


def _failures(cfg: Config) -> list[str]:
    rows = [r for r in history(cfg.data) if r.get("status") in ("reverted", "error", "skipped")]
    return [f"{r.get('task_id')} {r.get('status')}: {r.get('reason', '')}"[:300] for r in rows[-5:]]


RULES = ("안전 규칙: 모의투자 기본값 유지, 리스크 한도 완화 금지, 비밀 파일 접근 금지, .claude/** 수정 금지, "
         "테스트 삭제·skip·완화 금지, git push 금지.")


def debate(cfg: Config, box, rec: dict, tests: dict | None, allow_core: bool) -> dict | None:
    """합의 계약을 돌려준다. 건너뛰면 None."""
    task = backlog.next_task(cfg.data)
    rec.update(task_id=task["id"], title=task["title"])

    def say(who, verdict, text):
        rec["debate"].append({"who": who, "verdict": str(verdict)[:20], "text": ctx.scrub(str(text))[:2000]})

    spec = ask_gemini(cfg, f"""너는 설계자다. 이번 작업: {json.dumps(task, ensure_ascii=False)}
{RULES}
아래 문맥을 보고 이번 한 사이클(8분 안에 구현 가능한 크기)의 SpecProposal 을 JSON 하나로 답하라.
키: task_id,title,priority,diagnosis,target_files[],read_context_files[],design_plan,claude_prompt,acceptance_criteria[],forbidden_touch[]

백로그: {json.dumps(backlog.load(cfg.data), ensure_ascii=False)}
최근 실패: {json.dumps(_failures(cfg), ensure_ascii=False)}

{_context(cfg, box, tests)}""",
                      ("task_id", "title", "diagnosis", "target_files", "design_plan", "claude_prompt", "acceptance_criteria"))
    if spec["task_id"] != task["id"]:
        raise CoDevError(f"제안한 작업({spec['task_id']})이 순서({task['id']})와 다릅니다")
    rec["title"] = str(spec["title"])[:200]
    say("gemini", "PROPOSE", f"{spec['diagnosis']}\n{spec['design_plan']}")
    plan = spec
    for round_no in range(1, MAX_DEBATE + 1):
        check = parse_json(ask_claude(cfg, f"""너는 교차검증자다. 파일을 고치지 말고 저장소를 읽어 아래 제안을 확인하라.
{RULES}
답은 JSON 하나: {{"verdict":"AGREE|REVISE|REJECT","verified_facts":[],"spec_defects":[],"improved_plan":"","revised_target_files":[],"risk_assessment":""}}

{json.dumps(plan, ensure_ascii=False)}"""))
        verdict = str(check.get("verdict", "")).upper()
        if verdict not in ("AGREE", "REVISE", "REJECT"):
            raise CoDevError("교차검증 판정이 없습니다")
        say("claude", verdict, f"{check.get('improved_plan', '')}\n결함: {check.get('spec_defects', [])}\n위험: {check.get('risk_assessment', '')}")
        if verdict == "REJECT":
            return _skip(cfg, rec, f"Claude 거절: {check.get('risk_assessment') or check.get('spec_defects')}")
        final = round_no == MAX_DEBATE
        reads = ctx.read_files(spec.get("read_context_files") or [], root=cfg.wt)
        agree = ask_gemini(cfg, f"""너는 설계자다. 교차검증 결과를 반영해 합의하라. {"마지막 라운드다: CONSENSUS 또는 REJECT 만 가능하다." if final else "더 검증이 필요하면 REVISE."}
{RULES}
답은 JSON 하나: {{"decision":"CONSENSUS|REVISE|REJECT","reason":"","design_plan":"","final_prompt":"","allowed_files":["저장소 상대 경로, 폴더는 dir/**"],"test_command":""}}

제안: {json.dumps(plan, ensure_ascii=False)}
교차검증: {json.dumps(check, ensure_ascii=False)}
요청한 파일:
{reads}""", ("decision",))
        decision = str(agree["decision"]).upper()
        say("gemini", decision, agree.get("reason") or agree.get("design_plan") or "")
        if decision == "REJECT":
            return _skip(cfg, rec, f"Gemini 거절: {agree.get('reason', '')}")
        if decision == "CONSENSUS":
            return _contract(agree, allow_core)
        plan = {**plan, "design_plan": agree.get("design_plan") or check.get("improved_plan") or plan["design_plan"],
                "target_files": check.get("revised_target_files") or plan["target_files"]}
    return _skip(cfg, rec, "두 라운드 안에 합의하지 못했습니다")


def _skip(cfg: Config, rec: dict, reason: str) -> None:
    rec.update(status="skipped", reason=ctx.scrub(reason)[:300])
    return None


def _contract(agree: dict, allow_core: bool) -> dict:
    allowed = [_norm(a) for a in agree.get("allowed_files") or []]
    if not allowed or None in allowed or not str(agree.get("final_prompt", "")).strip():
        raise CoDevError("합의 계약에 final_prompt 또는 올바른 allowed_files 가 없습니다")
    for a in allowed:
        if a.endswith("/**"):
            if a[:-3] in ("", "*") or "*" in a[:-3]:
                raise CoDevError(f"허용 폴더가 너무 넓습니다: {a}")
        elif "*" in a or _match(a, ALWAYS_DENY) or (_match(a, CORE) and not allow_core):
            raise CoDevError(f"계약에 허용할 수 없는 파일: {a}")
    return {"final_prompt": str(agree["final_prompt"]), "allowed_files": allowed, "test_command": str(agree.get("test_command", ""))[:300]}


# ------------------------------------------------------------------ 한 사이클
def implement(cfg: Config, box, rec: dict, contract: dict, before: dict, allow_core: bool) -> None:
    head = wt_git(cfg, "rev-parse", "HEAD").strip()
    base = f"""{contract['final_prompt']}

{RULES}
수정할 수 있는 파일: {', '.join(contract['allowed_files'])} (그 밖은 관문에서 거절된다)
테스트는 이 명령으로만 실행하라: {box.wrapper} -q tests
git commit/push 는 하지 마라."""
    feedback = ""
    for attempt in range(MAX_REPAIR + 1):
        ask_claude(cfg, base + feedback, write=True, box=box)
        g = gate(cfg, box, head, contract["allowed_files"], allow_core, before)
        t = g["tests"]
        rec["gate"] = {"passed": g["passed"], "attempt": attempt + 1, "reasons": [ctx.scrub(r)[:400] for r in g["reasons"]],
                       "tests": None if t is None else {k: len(t[k]) for k in ("passed", "failed", "skipped")}}
        if g["passed"]:
            stat = wt_git(cfg, "diff", "--cached", "--stat", head).strip()
            diff = wt_git(cfg, "diff", "--cached", "--no-ext-diff", "--no-textconv", head)
            review = ask_gemini(cfg, f"""너는 적대적 검토자다. 버그·안전 규칙 위반·테스트 약화·범위 이탈을 찾아라.
{RULES}
답은 JSON 하나: {{"decision":"APPROVE|REQUEST_CHANGES","blocking_issues":[],"summary_ko":"","task_complete":false}}
task_complete 는 백로그 작업 {rec['task_id']} 전체가 끝났을 때만 true.

계약: {json.dumps(contract, ensure_ascii=False)}
테스트: {rec['gate']['tests']}
diff{' (잘림: 잘린 부분이 있으면 승인하지 마라)' if len(diff) > 80000 else ''}:
{diff[:80000]}""", ("decision",))
            decision = str(review["decision"]).upper()
            issues = review.get("blocking_issues") or []
            rec["debate"].append({"who": "gemini", "verdict": decision[:20],
                                  "text": ctx.scrub(f"{review.get('summary_ko', '')}\n{issues}")[:2000]})
            if decision == "APPROVE" and not issues:
                rec["diff_summary"] = ctx.scrub(stat)[:2000]
                title = " ".join(ctx.scrub(rec["title"]).split())[:80]
                wt_git(cfg, "commit", "-q", "--no-verify", "-m", f"co-dev({rec['task_id']}): {title} [{rec['id']}]")
                rec.update(status="committed", commit=wt_git(cfg, "rev-parse", "HEAD").strip(),
                           summary=ctx.scrub(str(review.get("summary_ko", "")))[:500])
                if review.get("task_complete") is True:
                    backlog.mark_done(rec["task_id"], cfg.data, commit=rec["commit"])
                return
            feedback = f"\n\n검토에서 반려되었다. 고쳐라: {json.dumps(issues, ensure_ascii=False)[:3000]}"
        else:
            for f in g["bad_paths"]:                   # 금지·범위 밖 변경은 먼저 되돌린다
                if wt_git(cfg, "ls-tree", "--name-only", head, "--", f).strip():
                    wt_git(cfg, "checkout", "-q", head, "--", f)
                else:
                    (cfg.wt / f).unlink(missing_ok=True)
            trace = "\n".join(t["tracebacks"])[:4000] if t else ""
            feedback = f"\n\n관문을 통과하지 못했다. 고쳐라: {json.dumps(g['reasons'], ensure_ascii=False)[:3000]}\n{trace}"
    reset_wt(cfg)
    reasons = rec["gate"]["reasons"] or ["검토 반려"]
    rec.update(status="reverted", reason=ctx.scrub("; ".join(reasons))[:300])


def cycle(cfg: Config, box, can_test: bool, execute: bool, allow_core: bool) -> dict:
    rec = {"id": datetime.now().strftime("%Y%m%d-%H%M%S-%f"), "ts": datetime.now().isoformat(timespec="seconds"),
           "task_id": "", "title": "", "status": "error", "debate": [], "diff_summary": "", "gate": None}
    try:
        reset_wt(cfg)
        tests = None
        if execute:                                   # 시작점이 이미 검사에 걸리면 토큰을 쓰기 전에 알린다
            bad = publish_check(cfg)
            if bad:
                raise CoDevError("시작점 " + bad[0])
        if can_test:
            box.prepare()
            tests = run_tests(cfg, box)
            reset_wt(cfg)
            if tests["broken"]:
                raise CoDevError("기준 pytest 실행 실패: " + tests["tail"][-200:])
        contract = debate(cfg, box, rec, tests, allow_core)
        if contract is None:
            if execute:
                backlog.mark_skipped(rec["task_id"], rec.get("reason", ""), cfg.data)
        elif not execute:
            rec.update(status="debated", contract={k: ctx.scrub(json.dumps(v, ensure_ascii=False)) for k, v in contract.items()})
        else:
            implement(cfg, box, rec, contract, tests, allow_core)
    except Exception as e:
        rec.update(status="error", reason=ctx.scrub(f"{type(e).__name__}: {e}")[:300])
    finally:
        if rec["status"] != "committed":
            try:
                reset_wt(cfg)
            except CoDevError as e:
                print(f"worktree 정리 실패: {e}", file=sys.stderr)
    persist(cfg, rec)
    if rec["status"] == "committed":
        cfg.notify(f"주인님, 공동개발 1건을 완료했습니다.\n- {rec['task_id']} {ctx.scrub(rec['title'])[:80]}\n"
                   f"- 테스트 {rec['gate']['tests']['passed']}건 통과, co-dev/auto 로컬 커밋 (푸시하지 않음)\n"
                   f"- 요약: {rec.get('summary', '')[:200]}\n- 되돌리기: python scripts/ai_co_dev.py rollback")
    return rec


# ------------------------------------------------------------------ 기록·상태
def persist(cfg: Config, rec: dict) -> None:
    (cfg.data / "cycles").mkdir(parents=True, exist_ok=True)
    save_json(cfg.data / "cycles" / f"{rec['id']}.json", rec)
    with open(cfg.data / "history.jsonl", "a", encoding="utf-8") as f:
        row = {k: rec.get(k) for k in ("id", "ts", "task_id", "title", "status", "reason", "commit")}
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def history(data_dir: Path) -> list[dict]:
    try:
        lines = (Path(data_dir) / "history.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _data(data_dir) -> Path:
    return Path(data_dir or ROOT / "data" / "co_dev")


def stop_flag(data_dir: Path | None = None) -> Path:
    return _data(data_dir) / "stop.flag"


def request_stop(data_dir: Path | None = None) -> str:
    stop_flag(data_dir).parent.mkdir(parents=True, exist_ok=True)
    stop_flag(data_dir).write_text(datetime.now().isoformat(timespec="seconds"), encoding="utf-8")
    return "공동개발 중지를 요청했습니다. 진행 중인 사이클이 끝나면 멈춥니다."


@contextmanager
def lock(data_dir: Path):
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    with open(Path(data_dir) / ".lock", "a+") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise CoDevError("다른 공동개발 실행이 진행 중입니다") from None
        yield


def is_running(data_dir: Path) -> bool:
    try:
        with open(Path(data_dir) / ".lock", "r") as f:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return False


def public_status(data_dir: Path | None = None, limit: int = 10) -> dict:
    """웹·텔레그램에 내보낼 상태 (JSON 안전, 비밀 가림). 파일을 만들지 않는다."""
    d = _data(data_dir)
    tasks = backlog.load(d, create=False)
    s = lambda v, n=300: ctx.scrub(str(v or ""))[:n]  # noqa: E731
    cycles = []
    for p in sorted((d / "cycles").glob("*.json"))[-limit:]:          # 오래된 것부터 (화면이 끝에서 고른다)
        r = load_json(p, {}) or {}
        g = r.get("gate")
        cycles.append({
            "id": s(r.get("id")), "task_id": s(r.get("task_id")), "title": s(r.get("title")), "status": s(r.get("status")),
            "debate": [{"who": s(x.get("who")), "verdict": s(x.get("verdict")), "text": s(x.get("text"), 1000)}
                       for x in r.get("debate") or []],
            "diff_summary": s(r.get("diff_summary"), 2000),
            "gate": None if not g else {"passed": bool(g.get("passed")), "reasons": [s(x) for x in g.get("reasons") or []],
                                        "tests": " / ".join(f"{k} {v}" for k, v in (g.get("tests") or {}).items()) or "실행 안 함"},
            "ts": s(r.get("ts"))})
    return {"running": is_running(d), "stop_requested": stop_flag(d).exists(),
            "backlog": [{k: s(t.get(k)) for k in ("id", "title", "priority", "status")} for t in tasks],
            "progress": {"done": sum(t["status"] == "DONE" for t in tasks), "total": len(tasks)}, "recent_cycles": cycles}


def status_text(data_dir: Path | None = None) -> str:
    st = public_status(data_dir, limit=3)
    nxt = next((t for t in st["backlog"] if t["status"] == "TODO"), None)
    lines = [f"주인님, 공동개발 {'진행 중' if st['running'] else '대기'}{' (중지 요청됨)' if st['stop_requested'] else ''}입니다.",
             f"진척 {st['progress']['done']}/{st['progress']['total']} | 다음: {nxt['id'] + ' ' + nxt['title'] if nxt else '없음'}"]
    lines += [f"- {c['ts'][5:16]} {c['task_id']} {c['status']}" for c in st["recent_cycles"]]
    return "\n".join(lines)


# ------------------------------------------------------------------ 명령
def run(cfg: Config, cycles: int = 5, execute: bool = True, allow_core: bool = False) -> list[dict]:
    done = []
    with lock(cfg.data):
        stop_flag(cfg.data).unlink(missing_ok=True)   # 사용자가 다시 실행하면 이전 중지 요청은 해제
        box = cfg.sandbox(cfg)
        can_test = box.usable()
        if execute and not can_test:
            raise CoDevError("sandbox-exec 를 쓸 수 없어 run 을 거부합니다. debate 만 가능합니다.")
        for _ in range(cycles):
            if stop_flag(cfg.data).exists():
                print("중지 요청이 있어 멈춥니다.")
                break
            if backlog.next_task(cfg.data) is None:
                print("남은 작업이 없습니다.")
                break
            reason = cfg.quota()
            if reason:
                print(f"일시 정지: {reason}")
                break
            ensure_worktree(cfg)
            rec = cycle(cfg, box, can_test, execute, allow_core)
            done.append(rec)
            print(f"[{rec['status']}] {rec['task_id']} {rec['title']} {rec.get('reason', '')}")
            if rec["status"] == "error":
                break
    return done


def rollback(cfg: Config, allow_core: bool = False) -> str:
    with lock(cfg.data):
        commits = codev_commits(cfg)
        if not commits:
            return "되돌릴 co-dev 커밋이 없습니다."
        ensure_worktree(cfg)
        sha, subject = commits[0]
        files = wt_git(cfg, "diff-tree", "-r", "-z", "--no-commit-id", "--name-only", sha).split("\0")
        core = [f for f in files if f and _match(f, CORE)]
        if core and not allow_core:
            return f"핵심 파일을 되돌리려면 --allow-core 가 필요합니다: {', '.join(core)}"
        wt_git(cfg, "revert", "--no-edit", sha)
        task = re.match(r"co-dev\((T\d+)\)", subject)
        if task and any(t["id"] == task[1] and t.get("commit") == sha for t in backlog.load(cfg.data)):
            backlog.reopen(task[1], cfg.data)
        return f"되돌렸습니다: {subject}"


def main(argv=None, cfg: Config | None = None) -> int:
    ap = argparse.ArgumentParser(description="Gemini x Claude Code 공동개발 루프")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("debate")
    r = sub.add_parser("run")
    r.add_argument("--cycles", type=int, default=5)
    r.add_argument("--allow-core", action="store_true")
    sub.add_parser("status")
    sub.add_parser("stop")
    sub.add_parser("rollback").add_argument("--allow-core", action="store_true")
    a = ap.parse_args(argv)
    allow_core = getattr(a, "allow_core", False)
    if allow_core and not sys.stdin.isatty():
        print("--allow-core 는 사용자가 터미널에서 직접 입력해야 합니다.")
        return 2
    if a.cmd == "status":
        print(status_text(cfg.data if cfg else None))
        return 0
    if a.cmd == "stop":
        print(request_stop(cfg.data if cfg else None))
        return 0
    load_env()
    cfg = cfg or Config()
    try:
        if a.cmd == "rollback":
            print(rollback(cfg, allow_core))
            return 0
        if a.cmd == "debate":
            recs = run(cfg, 1, execute=False)
            for rec in recs:
                for d in rec["debate"]:
                    print(f"--- {d['who']} {d['verdict']}\n{d['text']}")
        else:
            recs = run(cfg, a.cycles, allow_core=allow_core)
    except CoDevError as e:
        print(f"중단: {e}")
        return 1
    return 1 if any(r["status"] == "error" for r in recs) else 0


if __name__ == "__main__":
    raise SystemExit(main())
