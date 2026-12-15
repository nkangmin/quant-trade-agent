"""dashboard/*.js 문법 검사. node 없이 macOS 의 JavaScriptCore(jsc) 또는 osascript(JXA)로 파싱만 한다(실행 안 함)."""
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "dashboard"
JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Resources/jsc")
# new Function(...) 은 소스를 파싱만 하고 본문을 실행하지 않는다.
JXA = """function run(argv){ ObjC.import('Foundation'); var out=[];
  argv.forEach(function(p){ var s=$.NSString.stringWithContentsOfFileEncodingError(p,4,$());
    if(!s||s.isNil()){out.push(p+': READ_FAIL');return;}
    try{ new Function(ObjC.unwrap(s)); out.push(p+': OK'); }catch(e){ out.push(p+': '+e); } });
  return out.join('\\n'); }"""


def _check(paths, tmp_path):
    jsc = str(JSC) if JSC.exists() else shutil.which("jsc")
    if jsc:
        res = []
        for p in paths:
            w = tmp_path / "w.js"
            w.write_text("var __s = readFile(%r); try { new Function(__s); print('OK'); } catch (e) { print(String(e)); }"
                         % str(p), encoding="utf-8")
            r = subprocess.run([jsc, str(w)], capture_output=True, text=True, timeout=30)
            res.append(f"{p}: {r.stdout.strip() or r.stderr.strip()}")
        return res
    osa = shutil.which("osascript")
    if osa:
        s = tmp_path / "chk.js"
        s.write_text(JXA, encoding="utf-8")
        r = subprocess.run([osa, "-l", "JavaScript", str(s), *map(str, paths)], capture_output=True, text=True, timeout=60)
        return r.stdout.strip().splitlines() or [r.stderr.strip()]
    return None


def test_dashboard_js_syntax(tmp_path):
    files = sorted(WEB.glob("*.js"))
    assert files
    out = _check(files, tmp_path)
    if out is None:
        pytest.skip("jsc 와 osascript 가 모두 없어 JS 문법 검사를 건너뜀")
    bad = [l for l in out if not l.endswith(": OK")]
    assert not bad, "\n".join(bad)


def test_checker_detects_error(tmp_path):
    f = tmp_path / "bad.js"
    f.write_text("var a = ;", encoding="utf-8")
    out = _check([f], tmp_path)
    if out is None:
        pytest.skip("jsc 와 osascript 가 모두 없음")
    assert any("SyntaxError" in l for l in out)
