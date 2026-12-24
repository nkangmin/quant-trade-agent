"""V3 점검·리허설 도구.

  python scripts/doctor_v3.py check                 읽기 전용 점검 (PASS/WARN/ACTION)
  python scripts/doctor_v3.py rehearsal [--live-llm] 격리된 임시 data 로 모의 리허설, 리포트를 data/reports/rehearsal_daily.* 로 생성
  python scripts/doctor_v3.py setup-help            주인님이 실행할 명령 안내

비밀은 존재 여부(boolean)만 다룬다. 값은 읽어도 출력·저장하지 않는다. 텔레그램 전송 없음.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

ROOT = common.ROOT
PASS, WARN, ACTION = "PASS", "WARN", "ACTION"
JXA = """function run(argv){ ObjC.import('Foundation'); var out=[];
  argv.forEach(function(p){ var s=$.NSString.stringWithContentsOfFileEncodingError(p,4,$());
    if(!s||s.isNil()){out.push(p+': READ_FAIL');return;}
    try{ new Function(ObjC.unwrap(s)); out.push(p+': OK'); }catch(e){ out.push(p+': '+e); } });
  return out.join('\\n'); }"""
PROTECTED = ["portfolio_state.json", "portfolio_state_live.json", "scorecard.json", "telemetry.json",
             "telemetry_history.jsonl", "anip_brief.json", "anip_bus/latest.json", "anip_bus/history.jsonl",
             "calibration_report.json", "calibration_state.json", "trade_log.jsonl", "integrity.json", "proposal.json",
             "pod_allocation.json"]
NA = "자료 없음"                # institutional_report.NA_MISSING
NA_PREOP = "미집계(운영 전)"    # institutional_report.NA_PREOP
# 리포트에서 값이 채워져 있어야 할 항목: (표시 이름, 마크다운 표의 항목 라벨 조각)
REQUIRED_ITEMS = [("VIX", "VIX"), ("RMT(흡수비)", "흡수비"), ("RMT(유효 순위)", "유효 순위"),
                  ("순열 엔트로피", "순열 엔트로피"), ("전달 엔트로피", "Transfer Entropy"),
                  ("국면 사후확률", "HMM 국면 확률")]


def _row(level, name, detail=""):
    return (level, name, detail)


# ------------------------------------------------------------------ check 판정 함수
def check_venv(root: Path = ROOT):
    ok = (root / ".venv" / "bin" / "python").exists()
    return _row(PASS if ok else ACTION, ".venv 가상환경", "있음" if ok else "없음: python -m venv .venv 후 pip install -r requirements.txt")


def check_scipy(importer=None):
    try:
        (importer or __import__)("scipy")
        return _row(PASS, "scipy", "설치됨")
    except Exception:  # noqa: BLE001
        return _row(ACTION, "scipy", "없음: .venv/bin/pip install scipy")


def missing_allow(src: dict, dst: dict) -> list:
    a = (src.get("permissions") or {}).get("allow") or []
    b = set((dst.get("permissions") or {}).get("allow") or [])
    return [x for x in a if x not in b]


def check_settings_sync(root: Path = ROOT):
    src_p, dst_p = root / "setup/claude/settings.json", root / ".claude/settings.json"
    src = common.load_json(src_p, None)
    if src is None:
        return _row(WARN, "settings 동기화", "setup/claude/settings.json 을 읽지 못함")
    dst = common.load_json(dst_p, None)
    if dst is None:
        return _row(ACTION, "settings 동기화", ".claude/settings.json 없음: python setup/apply_claude_config.py")
    miss = missing_allow(src, dst)
    if not miss:
        return _row(PASS, "settings 동기화", "allow 규칙 누락 없음")
    shown = "; ".join(miss[:8]) + (f" 외 {len(miss) - 8}건" if len(miss) > 8 else "")
    return _row(ACTION, "settings 동기화", f"allow 누락 {len(miss)}건 ({shown}): python setup/apply_claude_config.py")


def check_env_keys(env=None):
    """존재 여부만 본다. 값은 절대 반환하지 않는다."""
    env = os.environ if env is None else env
    has = lambda k: bool((env.get(k) or "").strip())  # noqa: E731
    rows = [_row(PASS if has("GEMINI_API_KEY") else WARN, "GEMINI_API_KEY",
                 "있음" if has("GEMINI_API_KEY") else "없음: python scripts/doctor_v3.py setup-help")]
    names = [k for k in ("GEMINI_MODEL_PRO", "GEMINI_MODEL_FLASH") if has(k)]
    rows.append(_row(PASS if names else WARN, "GEMINI_MODEL_*", ("설정됨: " + ", ".join(names)) if names else "미설정(기본 모델 사용)"))
    for pre in ("TOSS_", "TELEGRAM_"):
        ks = sorted(k for k in env if k.startswith(pre))
        okk = [k for k in ks if has(k)]
        rows.append(_row(PASS if okk else WARN, f"{pre}* 키", f"{len(okk)}개 설정됨" if okk else "없음"))
    return rows


def check_services(status_fn=None, names=None):
    try:
        if status_fn is None:
            import services
            status_fn, names = services.status, list(services.SERVICES)
    except Exception as e:  # noqa: BLE001
        return [_row(WARN, "서비스", f"상태 조회 실패({type(e).__name__})")]
    rows = []
    for n in names:
        try:
            pid = status_fn(n)
        except Exception:  # noqa: BLE001
            pid = None
        rows.append(_row(PASS if pid else WARN, f"서비스 {n}", f"실행 중(pid {pid})" if pid else "꺼져 있음: python scripts/services.py start"))
    return rows


def check_integrity(path: Path | None = None):
    path = path or common.DATA / "integrity.json"
    d = common.load_json(path, None)
    if not isinstance(d, dict):
        return _row(WARN, "integrity.json", "없음 또는 읽기 실패")
    bad = d.get("ok") is False or d.get("status") in ("FAIL", "BAD", "TAMPERED") or bool(d.get("tampered") or d.get("mismatch"))
    return _row(ACTION if bad else PASS, "integrity.json", "이상 징후 있음: 내용 확인 필요" if bad else "존재, 이상 없음")


def check_telemetry(path: Path | None = None, now: float | None = None, max_age_h: float = 36.0):
    path = path or common.DATA / "telemetry.json"
    if not path.exists():
        return _row(ACTION, "telemetry.json", "없음: python scripts/doctor_v3.py rehearsal 또는 telemetry.refresh()")
    age = ((now if now is not None else time.time()) - path.stat().st_mtime) / 3600
    if age > max_age_h:
        return _row(WARN, "telemetry.json", f"{age:.0f}시간 전 갱신 (오래됨)")
    return _row(PASS, "telemetry.json", f"{age:.1f}시간 전 갱신")


def check_forward_chain(path: Path | None = None, now=None):
    try:
        from datetime import datetime, timedelta
        import forward_tracker as ft
        import scorecard
        rows = ft.verify(path or common.DATA / "research" / "forward_ledger.jsonl")
        day = ft.completed_date(now or datetime.now(ft.NY))
        last = date.fromisoformat(rows[-1]["date"]) if rows else date.fromisoformat(ft.START) - timedelta(days=1)
        lag = sum(scorecard.trading_day(datetime.combine(last + timedelta(days=i), datetime.min.time(), ft.NY))
                  for i in range(1, (day - last).days + 1))
    except Exception as e:      # noqa: BLE001
        return _row(ACTION, "forward_ledger", f"사슬 검사 실패: {e}")
    detail = f"해시 사슬 정상 {len(rows)}건"
    if lag:
        return _row(ACTION if lag >= 3 else WARN, "forward_ledger",
                    f"{detail}, 기록 지연 {lag}거래일(마지막 {rows[-1]['date'] if rows else '없음'}): 시세 받기·거절 사유 확인")
    return _row(PASS, "forward_ledger", detail)


def check_calendar(checker=None):
    try:
        if checker is None:
            import nyse_calendar_check
            checker = nyse_calendar_check.check
        found = checker()
    except Exception as e:      # noqa: BLE001
        return _row(ACTION, "NYSE 달력", f"검사 실패: {e}")
    return _row(ACTION if found else PASS, "NYSE 달력", "; ".join(found[:3]) or "휴장·조기폐장 표 일치")


def check_js(root: Path = ROOT, runner=None):
    files = sorted((root / "dashboard").glob("*.js"))
    if not files:
        return _row(WARN, "JS 문법", "dashboard/*.js 없음")
    out = (runner or _js_parse)(files)
    if out is None:
        return _row(WARN, "JS 문법", "osascript/jsc 없어 건너뜀")
    bad = [l for l in out if not l.endswith(": OK")]
    return _row(ACTION if bad else PASS, "JS 문법", f"{len(files)}개 파일 " + ("; ".join(bad[:3]) if bad else "OK"))


def _js_parse(paths):
    osa = shutil.which("osascript")
    if not osa:
        return None
    with tempfile.TemporaryDirectory() as td:
        s = Path(td) / "chk.js"
        s.write_text(JXA, encoding="utf-8")
        try:
            r = subprocess.run([osa, "-l", "JavaScript", str(s), *map(str, paths)], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return None
    return r.stdout.strip().splitlines() or [r.stderr.strip() or "no output"]


def run_check(root: Path = ROOT) -> list:
    common.load_env()
    rows = [check_venv(root), check_scipy(), check_settings_sync(root)]
    rows += check_env_keys()
    rows += check_services()
    rows += [check_integrity(), check_telemetry(), check_js(root), check_forward_chain(), check_calendar()]
    return rows


def format_rows(rows) -> str:
    mark = {PASS: "[PASS]  ", WARN: "[WARN]  ", ACTION: "[ACTION]"}
    lines = [f"{mark[l]} {n}" + (f" - {d}" if d else "") for l, n, d in rows]
    c = {k: sum(1 for r in rows if r[0] == k) for k in (PASS, WARN, ACTION)}
    lines.append(f"요약: PASS {c[PASS]} / WARN {c[WARN]} / ACTION {c[ACTION]}")
    return "\n".join(lines)


# ------------------------------------------------------------------ rehearsal
def _hash(p: Path) -> str | None:
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return None


def snapshot(data_dir: Path, names=PROTECTED) -> dict:
    return {n: _hash(data_dir / n) for n in names}


def diff_snapshots(before: dict, after: dict) -> list:
    return [k for k in before if before[k] != after.get(k)]


def make_sandbox(real: Path, tmp: Path, max_file_mb: float = 20.0) -> Path:
    """실제 data 의 최상위 파일과 anip_bus 를 임시 디렉터리로 복사하고 charts 는 읽기용으로 연결한다."""
    sb = tmp / "data"
    sb.mkdir(parents=True, exist_ok=True)
    for p in real.iterdir():
        try:
            if p.is_file() and p.stat().st_size <= max_file_mb * 1e6 and not p.name.startswith("."):
                shutil.copy2(p, sb / p.name)
            elif p.is_dir() and p.name == "anip_bus":
                shutil.copytree(p, sb / p.name)
            elif p.is_dir() and p.name == "charts":
                os.symlink(p, sb / "charts")
        except OSError:
            continue
    return sb


@contextmanager
def redirect_data(sb: Path):
    """common.DATA 와 institutional_report.DATA 를 임시 data 로 돌린다."""
    import institutional_report as ir
    old = (common.DATA, ir.DATA)
    common.DATA, ir.DATA = sb, sb
    try:
        yield
    finally:
        common.DATA, ir.DATA = old


def missing_items(md_text: str) -> list:
    """리포트 마크다운에서 항목 라벨이 있는 표 행의 값이 '자료 없음' 인 항목(또는 행 자체가 없는 항목)의 이름을 모은다."""
    rows = [l for l in md_text.splitlines() if l.lstrip().startswith("|")]
    out = []
    for name, frag in REQUIRED_ITEMS:
        hit = [l for l in rows if len(l.split("|")) > 2 and frag in l.split("|")[1]]
        if not hit:
            out.append((name, "항목 없음"))
        elif any(NA in l.split("|", 2)[2] for l in hit):
            out.append((name, NA))
    return out


def api_check(base: str = "http://127.0.0.1:8501", fetch=None) -> list:
    rows = []
    for ep in ("/api/telemetry", "/api/reports"):
        try:
            if fetch is None:
                import urllib.request
                with urllib.request.urlopen(base + ep, timeout=3) as r:  # 로컬 대시보드만
                    body = r.read().decode("utf-8", "replace")
            else:
                body = fetch(base + ep)
            json.loads(body)
            rows.append(_row(PASS, f"대시보드 {ep}", "유효한 JSON"))
        except ValueError:
            rows.append(_row(ACTION, f"대시보드 {ep}", "응답이 JSON 이 아님"))
        except Exception as e:  # noqa: BLE001
            rows.append(_row(WARN, f"대시보드 {ep}", f"대시보드 미실행 또는 접근 불가({type(e).__name__})"))
    return rows


def run_rehearsal(live_llm: bool = False, real_data: Path | None = None, out_dir: Path | None = None,
                  symbols: list | None = None, fetch=None, today: str | None = None) -> dict:
    import anip_bus  # noqa: F401  (common.DATA 를 동적으로 참조)
    import calibrate_outcomes
    import cognitive_round
    import institutional_report as ir
    import telemetry
    real = Path(real_data) if real_data else common.DATA
    out_dir = Path(out_dir) if out_dir else real / "reports"
    today = today or date.today().isoformat()
    before = snapshot(real)
    syms = symbols
    if syms is None:
        try:
            syms = cognitive_round.default_symbols()
        except Exception:  # noqa: BLE001
            syms = []
        if not syms:
            ch = real / "charts"
            syms = [p.stem for p in sorted(ch.glob("*.json"))][:8] if ch.is_dir() else []
    steps, files = [], {}
    with tempfile.TemporaryDirectory(prefix="rehearsal_") as td:
        sb = make_sandbox(real, Path(td))
        with redirect_data(sb):
            for name, fn in (
                ("cognitive_round", lambda: cognitive_round.run_round_symbols(syms, use_llm=live_llm)),
                ("telemetry.refresh", lambda: telemetry.refresh()),
                ("calibrate_outcomes", lambda: calibrate_outcomes.run()),
                ("institutional_report", lambda: ir._build_daily_report(today, "paper", False, None, Path(td) / "rep")),
            ):
                try:
                    fn()
                    steps.append(_row(PASS, name, "LLM 사용" if (live_llm and name == "cognitive_round") else "완료" if name != "cognitive_round" else "--no-llm"))
                except Exception as e:  # noqa: BLE001
                    steps.append(_row(ACTION, name, f"실패({type(e).__name__}): {str(e)[:80]}"))
            out_dir.mkdir(parents=True, exist_ok=True)
            for p in (Path(td) / "rep").glob(f"{today}_daily.*"):
                dst = out_dir / f"rehearsal_daily{p.suffix}"
                shutil.copyfile(p, dst)
                files[p.suffix[1:]] = dst
    after = snapshot(real)
    changed = diff_snapshots(before, after)
    steps.append(_row(ACTION if changed else PASS, "보호 파일 해시 불변", ("변경됨: " + ", ".join(changed)) if changed else f"{len(before)}개 파일 전후 동일"))
    steps.append(_row(PASS if len(files) == 3 else ACTION, "리허설 리포트", ", ".join(str(v) for v in files.values()) or "생성 안 됨"))
    miss, na_missing = [], None
    if "md" in files:
        text = files["md"].read_text(encoding="utf-8")
        na_missing = text.count(NA)
        steps.append(_row(WARN if na_missing else PASS, f"리포트 '{NA}' 개수", f"{na_missing}건 ('{NA_PREOP}' {text.count(NA_PREOP)}건은 별도)"))
        miss = missing_items(text)
        have = {n for n, _ in miss}
        for name, _ in REQUIRED_ITEMS:
            steps.append(_row(WARN, f"리포트 항목 {name}", dict(miss)[name]) if name in have else _row(PASS, f"리포트 항목 {name}", "값 있음"))
    steps += api_check(fetch=fetch)
    return {"rows": steps, "changed": changed, "missing": miss, "na_missing": na_missing, "files": files}


SETUP_HELP = """주인님, 아래 3가지를 터미널에서 순서대로 실행해 주세요.

1) .claude 설정 적용 (허용 규칙 동기화)
   python setup/apply_claude_config.py

2) GEMINI_API_KEY 등록 후 연결 확인
   - 프로젝트 루트의 환경설정 파일(점으로 시작하는 env 파일)을 편집기로 열어 한 줄을 추가합니다.
       GEMINI_API_KEY=발급받은키
     (필요하면 GEMINI_MODEL_PRO=..., GEMINI_MODEL_FLASH=... 도 같은 방식으로 추가)
   - 키는 채팅·로그에 붙여넣지 마세요. 저장 후:
   python scripts/gemini_client.py --smoke

3) 서비스 시작 (대시보드·시세·뉴스·스케줄러·리스너)
   python scripts/services.py start

점검: python scripts/doctor_v3.py check
리허설(모의, 실제 데이터 불변): python scripts/doctor_v3.py rehearsal"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    r = sub.add_parser("rehearsal")
    r.add_argument("--live-llm", action="store_true", help="실제 LLM 호출(기본은 --no-llm)")
    sub.add_parser("setup-help")
    a = ap.parse_args(argv)
    if a.cmd == "check":
        print(format_rows(run_check()))
    elif a.cmd == "setup-help":
        print(SETUP_HELP)
    else:
        common.load_env()
        res = run_rehearsal(live_llm=a.live_llm)
        print(format_rows(res["rows"]))
        return 1 if res["changed"] else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
