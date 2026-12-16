"""공동개발 루프 테스트. Gemini·Claude·텔레그램은 가짜, git 은 tmp 저장소. 실제 호출은 없다."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

import ai_co_dev as co
import co_dev_backlog as backlog
import co_dev_context as ctx

GEMINI_KEY = "AIza" + "x" * 35          # 모양만 키. 소스에 그대로 적으면 publish 검사에 걸린다.


class FakeBox:
    """샌드박스 없이 tmp 저장소의 pytest 를 돌린다."""
    ok = True

    def __init__(self, cfg):
        self.tmp = cfg.aux / "tmp"

    def prepare(self):
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.prefix, self.env, self.wrapper = [], None, Path("/fake/sbpytest")

    def usable(self):
        return self.ok


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@localhost", *args],
                          check=True, capture_output=True, text=True).stdout


def write(root, name, text):
    p = root / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    write(root, ".gitignore", ".env\ndata/\n__pycache__/\n")
    write(root, "scripts/calc.py", "def add(a, b):\n    return a + b\n")
    write(root, "scripts/safety.py", "LIMIT = 1\n")
    write(root, "tests/test_calc.py", "import sys\nfrom pathlib import Path\n"
          "sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))\n"
          "import calc\n\ndef test_add():\n    assert calc.add(1, 2) == 3\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    write(root, "scripts/wip.py", "WIP = 1\n")                          # 커밋 안 한 사용자 작업
    write(root, "scripts/calc.py", "def add(a, b):\n    return a + b  # 수정 중\n")
    write(root, ".env", "GEMINI_API_KEY=" + GEMINI_KEY + "\n")
    return root


def tree_state(root):
    files = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*")
             if p.is_file() and ".git" not in p.parts and p.relative_to(root).parts[0] != "data"}
    return files, git(root, "status", "--porcelain"), git(root, "rev-parse", "HEAD"), git(root, "branch", "--show-current")


class Models:
    """가짜 Gemini·Claude. edits 는 구현 호출마다 하나씩 쓰는 {파일: 내용}."""

    def __init__(self, edits, reviews=("APPROVE",), verdict="AGREE", allowed=("scripts/calc.py", "tests/**")):
        self.edits, self.reviews, self.verdict, self.allowed = list(edits), list(reviews), verdict, list(allowed)
        self.gemini_prompts, self.claude_calls = [], []

    def gemini(self, prompt):
        self.gemini_prompts.append(prompt)
        if "SpecProposal" in prompt:
            return json.dumps({"task_id": "T002", "title": "곱셈 추가", "priority": "high", "diagnosis": "d",
                               "target_files": ["scripts/calc.py"], "read_context_files": ["scripts/calc.py", ".env"],
                               "design_plan": "p", "claude_prompt": "c", "acceptance_criteria": ["a"]})
        if "적대적 검토자" in prompt:
            d = self.reviews.pop(0) if len(self.reviews) > 1 else self.reviews[0]
            return json.dumps({"decision": d, "blocking_issues": [] if d == "APPROVE" else ["고쳐"],
                               "summary_ko": "요약", "task_complete": True})
        return json.dumps({"decision": "CONSENSUS", "final_prompt": "add mul", "allowed_files": self.allowed,
                           "test_command": "pytest -q tests"})

    def claude(self, argv, prompt, cwd, env, timeout):
        self.claude_calls.append((argv, prompt, env))
        if argv[argv.index("--tools") + 1] == "Read":
            return 0, json.dumps({"result": json.dumps({"verdict": self.verdict, "risk_assessment": "r"})})
        for name, text in (self.edits.pop(0) if self.edits else {}).items():
            write(cwd, name, text)
        return 0, json.dumps({"result": "done"})


GOOD = {"scripts/calc.py": "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n",
        "tests/test_mul.py": "import calc\n\ndef test_mul():\n    assert calc.mul(2, 3) == 6\n"}
BAD = {"scripts/calc.py": "def add(a, b):\n    return a - b\n"}


def make(repo, models, **kw):
    notes = []
    cfg = co.Config(root=repo, wt=repo.parent / "wt", python=Path(sys.executable), gemini=models.gemini, claude=models.claude,
                    quota=kw.pop("quota", lambda: None), notify=notes.append, sandbox=kw.pop("sandbox", FakeBox),
                    doctor=lambda root: "doctor ok")
    return cfg, notes


@pytest.fixture(autouse=True)
def _fake_env(monkeypatch):
    import web_control
    monkeypatch.setattr(web_control, "claude_binary", lambda: "claude")
    monkeypatch.setattr(web_control, "claude_env", lambda: {"PATH": "/usr/bin", "GEMINI_API_KEY": GEMINI_KEY})


# ── 읽기 거절 목록 ──────────────────────────────────────────────────────────
def test_read_files_denies_secrets_and_escapes(repo, tmp_path):
    for name in ("data/admins.json", "data/live_armed.json", "data/.token_cache.json", "data/pids/a", "docs/a.pem", "docs/b.key",
                 "docs/.env.local", "other/x.py"):
        write(repo, name, "비밀값")
    (repo / "scripts" / "link.py").symlink_to(repo / ".env")
    write(tmp_path, "outside.py", "비밀값")
    (repo / "docs" / "out.md").symlink_to(tmp_path / "outside.py")
    for name in (".env", "data/admins.json", "data/live_armed.json", "data/.token_cache.json", "data/pids/a", "docs/a.pem",
                 "docs/b.key", "docs/.env.local", "other/x.py", "scripts/link.py", "docs/out.md", "scripts/../.env",
                 "../outside.py", str(repo / ".env")):
        out = ctx.read_files([name], root=repo)
        assert "DENIED" in out and "비밀값" not in out and "AIza" not in out, name
    assert "def add" in ctx.read_files(["scripts/calc.py"], root=repo)
    assert len(ctx.read_files(["scripts/calc.py"], root=repo, max_chars=5)) < 60


# ── 4단계 전체 흐름 ────────────────────────────────────────────────────────
def test_full_flow_commits_only_in_worktree(repo):
    models = Models([GOOD])
    cfg, notes = make(repo, models)
    before = tree_state(repo)
    recs = co.run(cfg, cycles=1)
    assert [r["status"] for r in recs] == ["committed"], recs[0]
    assert tree_state(repo) == before
    assert git(cfg.wt, "branch", "--show-current").strip() == co.BRANCH
    assert "def mul" in (cfg.wt / "scripts/calc.py").read_text() and (cfg.wt / "scripts/wip.py").exists()   # 스냅샷 기반
    assert not (cfg.wt / ".env").exists()
    assert [d["who"] for d in recs[0]["debate"]] == ["gemini", "claude", "gemini", "gemini"]
    assert next(t for t in backlog.load(cfg.data) if t["id"] == "T002")["status"] == "DONE"
    assert len(notes) == 1 and "rollback" in notes[0] and notes[0].startswith("주인님")
    # Gemini 로 비밀이 나가지 않고 Claude 환경에도 키가 없다. 권한 우회 옵션은 없다.
    assert not any(GEMINI_KEY in p for p in models.gemini_prompts)
    for argv, _, env in models.claude_calls:
        assert "GEMINI_API_KEY" not in env and "--dangerously-skip-permissions" not in argv and "bypassPermissions" not in argv
        assert "--strict-mcp-config" in argv and argv[argv.index("--permission-mode") + 1] == "dontAsk"
    impl = models.claude_calls[-1][0]
    allow = impl[impl.index("--allowedTools") + 1:impl.index("--disallowedTools")]
    assert not {"Read", "Edit", "Write", "Bash"} & set(allow)          # 전부 범위가 좁혀져 있다
    # rollback: worktree 안에서만 revert
    assert "되돌렸습니다" in co.rollback(cfg)
    assert "def mul" not in (cfg.wt / "scripts/calc.py").read_text() and tree_state(repo) == before
    assert next(t for t in backlog.load(cfg.data) if t["id"] == "T002")["status"] == "TODO"
    assert "없습니다" in co.rollback(cfg)


def test_review_change_request_then_approve(repo):
    cfg, _ = make(repo, Models([GOOD, {}], reviews=("REQUEST_CHANGES", "APPROVE")))
    rec = co.run(cfg, cycles=1)[0]
    assert rec["status"] == "committed" and rec["gate"]["attempt"] == 2


def test_retry_then_revert_leaves_main_tree_untouched(repo):
    models = Models([BAD, BAD, BAD, BAD])
    cfg, notes = make(repo, models)
    before = tree_state(repo)
    rec = co.run(cfg, cycles=1)[0]
    assert rec["status"] == "reverted" and rec["gate"]["attempt"] == 3 and not notes
    assert len([c for c in models.claude_calls if "Edit" in c[0][c[0].index("--tools") + 1]]) == 3
    assert tree_state(repo) == before
    assert git(cfg.wt, "status", "--porcelain") == "" and co.codev_commits(cfg) == []


def test_reject_skips_task(repo):
    cfg, _ = make(repo, Models([], verdict="REJECT"))
    rec = co.run(cfg, cycles=1)[0]
    assert rec["status"] == "skipped" and rec["reason"]
    assert backlog.next_task(cfg.data)["id"] == "T003"


def test_debate_changes_nothing(repo):
    cfg, _ = make(repo, Models([GOOD]))
    rec = co.run(cfg, 1, execute=False)[0]
    assert rec["status"] == "debated" and backlog.next_task(cfg.data)["id"] == "T002"
    assert co.codev_commits(cfg) == []


def test_run_refused_without_sandbox_but_debate_works(repo):
    class NoBox(FakeBox):
        ok = False

    cfg, _ = make(repo, Models([GOOD]), sandbox=NoBox)
    with pytest.raises(co.CoDevError, match="sandbox"):
        co.run(cfg, 1)
    assert co.run(cfg, 1, execute=False)[0]["status"] == "debated"


def test_dirty_publish_baseline_stops_before_any_model_call(repo):
    write(repo, "docs/remote.md", "https://box." + "abc123" + ".ts.net\n")
    models = Models([GOOD])
    cfg, _ = make(repo, models)
    rec = co.run(cfg, 1)[0]
    assert rec["status"] == "error" and "publish.py --check" in rec["reason"]
    assert not models.gemini_prompts and not models.claude_calls


# ── 핵심 파일 보호 ─────────────────────────────────────────────────────────
def test_core_guard_and_path_rules():
    allowed = ["scripts/**", "tests/**", "setup/**", ".claude/**", "data/**"]
    for f in ("scripts/safety.py", "scripts/ai_co_dev.py", "scripts/co_dev_context.py", "scripts/publish.py", "tests/conftest.py",
              "setup/claude/settings.json", "tests/sub/conftest.py"):
        assert co.path_violations([f], allowed, False), f
        assert not co.path_violations([f], allowed, True), f
    for f in (".env", ".env.local", ".claude/settings.json", "data/admins.json", "data/live_armed.json", "data/.token_cache.json",
              "data/x.json", "x/.git/config"):
        assert co.path_violations([f], [f], True), f                  # --allow-core 로도 불가
    assert co.path_violations(["scripts/other.py"], ["scripts/calc.py"], False)
    assert co.paper_weakened("diff --git a/x.py b/x.py\n+PAPER_TRADING = False\n")
    assert co.paper_weakened('diff --git a/x.py b/x.py\n-    return os.getenv("PAPER_TRADING", "True")\n')
    assert not co.paper_weakened("diff --git a/a.md b/a.md\n-PAPER_TRADING=True 설명\n")
    with pytest.raises(co.CoDevError):
        co._contract({"final_prompt": "x", "allowed_files": ["scripts/safety.py"]}, False)
    with pytest.raises(co.CoDevError):
        co._contract({"final_prompt": "x", "allowed_files": ["../x"]}, False)


def test_core_edit_is_restored_and_not_executed(repo):
    models = Models([{"scripts/safety.py": "LIMIT = 999\n"}] * 3, allowed=("scripts/**",))
    cfg, _ = make(repo, models)
    rec = co.run(cfg, 1)[0]
    assert rec["status"] == "reverted" and rec["gate"]["tests"] is None
    assert "핵심 파일" in rec["gate"]["reasons"][0]
    assert (cfg.wt / "scripts/safety.py").read_text() == "LIMIT = 1\n"


def test_test_verdict():
    def r(p=(), f=(), s=(), broken=False):
        return {"passed": list(p), "failed": list(f), "skipped": list(s), "broken": broken, "tail": ""}

    assert not co.test_verdict(r(["a"]), r(["a", "b"]))
    assert not co.test_verdict(r(["a"], ["x", "y"]), r(["a", "x"], ["y"]))
    assert co.test_verdict(r(["a"], ["x"]), r(["a"], ["x"]))           # 기존 실패가 안 줄었다
    assert co.test_verdict(r(["a", "b"]), r(["a"]))                    # 삭제
    assert co.test_verdict(r(["a", "b"]), r(["a"], s=["b"]))           # skip
    assert co.test_verdict(r(["a"]), r(["a"], ["z"]))
    assert co.test_verdict(r(["a"]), r(broken=True))


# ── 한도·중지·잠금 ─────────────────────────────────────────────────────────
def test_quota_reason(monkeypatch):
    import gemini_client
    import usage
    monkeypatch.setattr(gemini_client, "available", lambda: True)
    monkeypatch.setattr(usage, "family_available", lambda f, now=None: True)
    monkeypatch.setattr(usage, "probe", lambda: None)
    assert "확인할 수 없어" in co.quota_reason(now=1000.0)              # 모르면 멈춤

    def put(five, seven):
        w = lambda u: {"utilization": u, "resetsAt": 9e9, "status": "allowed"}  # noqa: E731
        usage.cache().write_text(json.dumps({"ts": 1000.0, "windows": {"five_hour": w(five), "seven_day": w(seven)}}))

    put(0.5, 0.5)
    assert co.quota_reason(now=1000.0) is None
    put(0.85, 0.1)
    assert "5시간" in co.quota_reason(now=1000.0)
    put(0.1, 0.9)
    assert "주간" in co.quota_reason(now=1000.0)
    monkeypatch.setattr(usage, "family_available", lambda f, now=None: False)
    assert "Gemini" in co.quota_reason(now=1000.0)


def test_pause_on_quota_and_stop_flag(repo):
    models = Models([GOOD])
    cfg, _ = make(repo, models, quota=lambda: "한도")
    assert co.run(cfg, 3) == [] and not models.gemini_prompts and not cfg.wt.exists()

    cfg, _ = make(repo, models)

    def stop_midway():                                                  # 첫 사이클 중에 중지 요청
        co.request_stop(cfg.data)
        return None

    cfg.quota = stop_midway
    assert len(co.run(cfg, 3, execute=False)) == 1
    assert co.public_status(cfg.data)["stop_requested"]


def test_lock_blocks_second_run(repo):
    cfg, _ = make(repo, Models([]))
    with co.lock(cfg.data):
        assert co.public_status(cfg.data)["running"]
        with pytest.raises(co.CoDevError, match="진행 중"):
            co.run(cfg, 1)
    assert not co.public_status(cfg.data)["running"]


def test_allow_core_needs_a_terminal(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert co.main(["run", "--allow-core"]) == 2


# ── 상태·텔레그램 ──────────────────────────────────────────────────────────
def test_public_status_is_scrubbed(tmp_path):
    secret = "sk-" + "a" * 30
    home = str(Path.home() / "private")
    cfg = co.Config(root=tmp_path, wt=tmp_path / "w", data_dir=tmp_path / "d")
    co.persist(cfg, {"id": "1", "ts": "2026-01-01T00:00:00", "task_id": "T002", "title": f"t {secret}", "status": "reverted",
                     "debate": [{"who": "claude", "verdict": "AGREE", "text": f"{home} {secret}"}], "diff_summary": home,
                     "gate": {"passed": False, "reasons": [secret], "tests": None}, "extra": secret})
    st = co.public_status(cfg.data)
    dumped = json.dumps(st, ensure_ascii=False)
    assert secret not in dumped and str(Path.home()) not in dumped
    assert set(st) == {"running", "stop_requested", "backlog", "progress", "recent_cycles"}
    assert st["progress"] == {"done": 1, "total": 9}
    assert set(st["recent_cycles"][0]) == {"id", "task_id", "title", "status", "debate", "diff_summary", "gate", "ts"}


def test_telegram_commands(tmp_path, monkeypatch):
    import telegram_bot_listener as tbl
    monkeypatch.setattr(co, "ROOT", tmp_path)
    assert "공동개발" in tbl.handle_command("/codev_status") and "1/9" in tbl.handle_command("/codev_status@bot")
    assert not co.stop_flag().exists()
    assert "중지" in tbl.handle_command("/codev_stop") and co.stop_flag().exists()
    assert "/codev_stop" in tbl.handle_command("/nope")
    assert tbl.stale_command({"text": "/codev_stop", "date": 1}, now=10_000) is None


def test_telegram_ignores_other_chats(tmp_path, monkeypatch):
    import telegram_bot_listener as tbl
    monkeypatch.setattr(co, "ROOT", tmp_path)
    monkeypatch.setattr(tbl, "load_env", lambda: None)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")

    class Done(BaseException):
        pass

    class Reply:
        def json(self):
            return {"result": [{"update_id": 1, "message": {"chat": {"id": 2}, "text": "/codev_stop"}}]}

    seen = []

    def get(*a, **k):
        if seen:
            raise Done
        seen.append(1)
        return Reply()

    monkeypatch.setattr(tbl.requests, "get", get)
    monkeypatch.setattr(tbl.requests, "post", lambda *a, **k: pytest.fail("답장하면 안 됩니다"))
    monkeypatch.setattr(tbl, "check_stop_losses", lambda: [])
    with pytest.raises(Done):
        tbl.run_listener()
    assert not co.stop_flag().exists()


# ── 프로세스·샌드박스 ──────────────────────────────────────────────────────
def test_timeout_kills_process_group():
    rc, _, err = ctx.run_proc(["/bin/sh", "-c", "sleep 30 & wait"], timeout=1)
    assert rc == 124 and "timeout" in err


def test_js_check_handles_modules(tmp_path):
    write(tmp_path, "dashboard/ok.js", "import {a} from './b.js';\nexport default function f(){ return a }\nawait f();\n")
    write(tmp_path, "dashboard/bad.js", "function (\n")
    if not ctx.shutil.which("osascript"):
        pytest.skip("osascript 없음")
    out = ctx.check_js(tmp_path)
    assert len(out) == 1 and "bad.js" in out[0]


def test_sandbox_blocks_network_secrets_and_outside_writes(tmp_path):
    if not ctx.sandbox_usable(tmp_path / "probe"):
        pytest.skip("sandbox-exec 를 쓸 수 없는 환경")
    main, work = tmp_path / "주 저장소", tmp_path / "work"
    write(main, "data/admins.json", "s")
    write(main, ".env", "s")
    write(main, "keep.txt", "k")
    (work / ".claude").mkdir(parents=True)
    tmp = tmp_path / "t"
    tmp.mkdir()
    prof = tmp_path / "p.sb"
    prof.write_text(ctx.sandbox_profile(main, [work], readonly=[work / ".claude"], python=Path(sys.executable)),
                    encoding="utf-8")
    code = f"""
import socket
from pathlib import Path
def blocked(f):
    try:
        f()
    except PermissionError:
        return True
    except OSError as e:
        return e.errno == 1
    return False
assert blocked(lambda: open({str(main / 'data/admins.json')!r}))
assert blocked(lambda: open({str(main / '.env')!r}))
assert blocked(lambda: Path({str(main / 'keep.txt')!r}).write_text('x'))
assert blocked(lambda: Path({str(work / '.claude/settings.local.json')!r}).write_text('x'))
assert blocked(lambda: socket.create_connection(('192.0.2.1', 9), timeout=2))   # TEST-NET: 나가지 않는 주소
Path({str(work / 'ok')!r}).write_text('x')
s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(); socket.create_connection(s.getsockname(), timeout=2)
print('OK')
"""
    rc, out, err = ctx.run_proc([ctx.SANDBOX_BIN, "-f", prof, sys.executable, "-B", "-I", "-c", code], timeout=30)
    assert rc == 0 and out.strip() == "OK", err
    assert (main / "keep.txt").read_text() == "k"


# ── 보안 결함 회귀 ──────────────────────────────────────────────────────────
def test_order_and_live_paths_are_core():
    names = ("execute_order", "broker_router", "arm_live", "session", "web_control", "web_api/security", "web_api/routes",
             "guard_hook", "telegram_bot_listener", "toss_api_client", "dashboard", "common", "modes", "winddown", "replay")
    for f in [f"scripts/{n}.py" for n in names]:
        assert co.path_violations([f], [f], False), f
        assert not co.path_violations([f], [f], True), f


@pytest.mark.parametrize("write_mode", [False, True])
def test_claude_search_tools_are_not_granted(repo, write_mode):
    cfg, _ = make(repo, Models([]))
    argv = co.claude_argv(cfg, "claude", "opus", write_mode)
    allow = argv[argv.index("--allowedTools") + 1:argv.index("--disallowedTools")]
    deny = argv[argv.index("--disallowedTools") + 1:]
    assert not {"Glob", "Grep"} & set(argv[argv.index("--tools") + 1].split(",") + allow)
    assert {"Glob", "Grep"} <= set(deny)
    assert [a for a in allow if a.startswith("Read")] == [f"Read(/{cfg.wt}/**)"]


def _sandboxed(tmp_path, main, work, code):
    if not ctx.sandbox_usable(tmp_path / "probe"):
        pytest.skip("sandbox-exec 를 쓸 수 없는 환경")
    prof = tmp_path / "p.sb"
    prof.write_text(ctx.sandbox_profile(main, [work], python=Path(sys.executable)), encoding="utf-8")
    return ctx.run_proc([ctx.SANDBOX_BIN, "-f", prof, sys.executable, "-B", "-I", "-c", code], timeout=30)


def test_sandbox_denies_home_and_main_repo_reads(tmp_path):
    import tempfile
    work, main = tmp_path / "work", tmp_path / "main"
    work.mkdir()
    write(main, "data/portfolio_state_live.json", "s")
    write(main, "scripts/a.py", "s")
    with tempfile.TemporaryDirectory(prefix=".co_dev_probe_", dir=Path.home()) as td:
        write(Path(td), "netrc-like", "s")
        targets = [str(Path(td) / "netrc-like"), str(main / "data/portfolio_state_live.json"), str(main / "scripts/a.py"),
                   *(str(p) for p in [ctx.ROOT / "data/portfolio_state_live.json"] if p.exists())]
        code = f"""
import os
for p in {targets!r}:
    try:
        open(p).close()
    except PermissionError:
        continue
    raise SystemExit('readable: ' + p)
try:
    os.listdir({str(Path.home())!r})
except PermissionError:
    print('OK')
"""
        rc, out, err = _sandboxed(tmp_path, main, work, code)
    assert rc == 0 and out.strip() == "OK", out + err


def test_sandbox_blocks_dashboard_port_but_not_ephemeral(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    code = """
import socket
for host in ('127.0.0.1', '::1'):
    try:
        socket.create_connection((host, 8501), timeout=2)
    except PermissionError:
        continue
    except OSError as e:
        raise SystemExit(f'{host} {e!r}')
    raise SystemExit(host + ' connected')
s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(); socket.create_connection(s.getsockname(), timeout=2)
print('OK')
"""
    rc, out, err = _sandboxed(tmp_path, tmp_path / "main", work, code)
    assert rc == 0 and out.strip() == "OK", out + err
