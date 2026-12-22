"""scripts/*.py 정적 점검: 중복 정의·정의 없는 이름 호출 (handover.py 중복, winddown.py is_short 사고 재발 방지)."""
import ast
import builtins
import collections
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _trees():
    for p in sorted(SCRIPTS.glob("*.py")):
        yield p.name, ast.parse(p.read_text(encoding="utf-8"))


def test_no_duplicate_top_level_definitions():
    bad = {}
    for name, tree in _trees():
        c = collections.Counter(n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef)))
        dups = [k for k, v in c.items() if v > 1]
        if dups:
            bad[name] = dups
    assert not bad, bad


def test_called_bare_names_are_defined():
    """모듈에서 이름만으로 호출하는 함수는 정의·임포트·내장·인자·지역 대입 중 하나여야 한다."""
    bad = {}
    for name, tree in _trees():
        known = set(dir(builtins))
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                known.add(n.name)
            if isinstance(n, ast.arg):
                known.add(n.arg)
            if isinstance(n, ast.Import):
                known.update((a.asname or a.name).split(".")[0] for a in n.names)
            if isinstance(n, ast.ImportFrom):
                known.update(a.asname or a.name for a in n.names)
            if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                known.add(n.id)
            if isinstance(n, ast.ExceptHandler) and n.name:
                known.add(n.name)
            if isinstance(n, (ast.Global, ast.Nonlocal)):
                known.update(n.names)
        missing = sorted({n.func.id for n in ast.walk(tree)
                          if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id not in known})
        if missing:
            bad[name] = missing
    assert not bad, bad
