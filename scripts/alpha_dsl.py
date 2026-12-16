"""선언형 알파 DSL: JSON AST 를 화이트리스트 연산자 표로만 해석한다. 코드 실행(eval/exec/compile/getattr 분기) 없음.

노드는 셋 중 하나이며 다른 키는 거부한다.
  {"field": "open|high|low|close|volume"}
  {"const": 숫자}
  {"op": 이름, "args": [노드...], "window": 정수(창 연산자만)}
한도: 깊이 8, 노드 40, 창 1..504. 모든 연산은 인과적이다(t 의 값은 t 이하 자료만 쓴다).
자료는 {필드: (T,) 또는 (T,종목수) 배열}. cs_* 는 같은 시점의 종목 간 연산이다.
"""
from __future__ import annotations

import copy
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import quant  # noqa: E402
from quant_core import physics_econophysics as physics  # noqa: E402
from quant_core import stat_econometrics as econ  # noqa: E402

FIELDS = ("open", "high", "low", "close", "volume")
MAX_DEPTH = 8
MAX_NODES = 40
MIN_WINDOW, MAX_WINDOW = 1, 504
MAX_CONST = 1e9


class DSLError(ValueError):
    pass


def _like(values, ref: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame(np.asarray(values, dtype=float), index=ref.index, columns=ref.columns)


def _per_column(x: pd.DataFrame, fn) -> pd.DataFrame:
    return _like(np.column_stack([fn(x.iloc[:, j].to_numpy(), j) for j in range(x.shape[1])]), x)


# ---- 시계열 연산자 (x, window, data)
def _ts_mean(x, w, d):
    return x.rolling(w).mean()


def _ts_std(x, w, d):
    return x.rolling(w).std()


def _ts_max(x, w, d):
    return x.rolling(w).max()


def _ts_min(x, w, d):
    return x.rolling(w).min()


def _ts_delta(x, w, d):
    return x - x.shift(w)


def _ts_ret(x, w, d):
    return x / x.shift(w) - 1


def _ts_ema(x, w, d):
    return x.ewm(span=w, adjust=False, min_periods=w).mean()


def _ts_rank(x, w, d):
    """창 안에서 x_t 의 백분위(0~1)."""
    def one(v, _):
        out = np.full(len(v), np.nan)
        if len(v) < w:
            return out
        win = np.lib.stride_tricks.sliding_window_view(v, w)
        last = win[:, -1:]
        rank = (win < last).sum(1) + 0.5 * ((win == last).sum(1) - 1)
        out[w - 1:] = np.where(np.isnan(win).any(1), np.nan, rank / (w - 1) if w > 1 else 0.5)
        return out
    return _per_column(x, one)


def _ts_corr(x, y, w, d):
    return x.rolling(w).corr(y).clip(-1, 1)


def _ou_sscore(x, w, d):
    return _per_column(x, lambda v, _: physics.ou_sscore(v, w))


def _kalman_vel(x, w, d):
    """국소추세 칼만의 속도. 창이 클수록 느리다(q = 1/w^2). 중간 결측은 직전 값으로 채운다."""
    def one(v, _):
        out = np.full(len(v), np.nan)
        s = pd.Series(v).ffill().to_numpy()
        seen = np.flatnonzero(np.isfinite(s))
        if len(seen):
            i = seen[0]
            out[i:] = physics.kalman_trend(s[i:], q=1.0 / w ** 2, r=1.0)[:, 1]
        return out
    return _per_column(x, one)


def _perm_entropy(x, w, d):
    complete = x.notna().astype(float).rolling(w + 2).sum() == w + 2
    return quant.permutation_entropy(x, w).where(complete)


def _yang_zhang(w, d):
    if w < 2:
        return _like(np.full(d["close"].shape, np.nan), d["close"])
    return _per_column(d["close"], lambda c, j: econ.yang_zhang(
        d["open"].iloc[:, j].to_numpy(), d["high"].iloc[:, j].to_numpy(), d["low"].iloc[:, j].to_numpy(), c, w))


def _amihud(w, d):
    close = d["close"]
    return quant.amihud(close / close.shift(1) - 1, close * d["volume"], w)


# ---- 단면·원소 연산자 (..., data)
def _cs_rank(x, d):
    n = x.notna().sum(axis=1)
    out = x.rank(axis=1).sub(1).div((n - 1).where(n > 1), axis=0)
    return out.mask(x.notna() & (n == 1).to_numpy()[:, None], 0.5)


def _cs_demean(x, d):
    return x.sub(x.mean(axis=1), axis=0)


def _cs_zscore(x, d):
    sd = x.std(axis=1, ddof=0)
    return _cs_demean(x, d).div(sd.where(sd > 1e-12), axis=0)


def _compare(a, b, truth):
    return _like(truth, a).where(a.notna() & b.notna())


def _where(c, a, b, d):
    return a.where(c > 0, b).where(c.notna())


def _clip(x, lo, hi, d):
    return _like(np.minimum(np.maximum(x.to_numpy(), lo.to_numpy()), hi.to_numpy()), x)


# 화이트리스트: 이름 -> (인자 수, 창 필요, 필요한 필드, 함수). 여기 없는 이름은 실행할 길이 없다.
def _op(arity, fn, window=False, fields=()):
    return (arity, window, fields, fn)


OPERATORS = {
    "ts_mean": _op(1, _ts_mean, True), "ts_std": _op(1, _ts_std, True), "ts_rank": _op(1, _ts_rank, True),
    "ts_delta": _op(1, _ts_delta, True), "ts_ret": _op(1, _ts_ret, True), "ts_ema": _op(1, _ts_ema, True),
    "ts_max": _op(1, _ts_max, True), "ts_min": _op(1, _ts_min, True), "ts_corr": _op(2, _ts_corr, True),
    "yang_zhang_vol": _op(0, _yang_zhang, True, ("open", "high", "low", "close")),
    "ou_sscore": _op(1, _ou_sscore, True), "kalman_vel": _op(1, _kalman_vel, True),
    "perm_entropy": _op(1, _perm_entropy, True),
    "amihud": _op(0, _amihud, True, ("close", "volume")),
    "cs_rank": _op(1, _cs_rank), "cs_zscore": _op(1, _cs_zscore), "cs_demean": _op(1, _cs_demean),
    "add": _op(2, lambda a, b, d: a + b), "sub": _op(2, lambda a, b, d: a - b),
    "mul": _op(2, lambda a, b, d: a * b), "div": _op(2, lambda a, b, d: a / b.where(b.abs() > 1e-12)),
    "neg": _op(1, lambda a, d: -a), "abs": _op(1, lambda a, d: a.abs()), "tanh": _op(1, lambda a, d: np.tanh(a)),
    "clip": _op(3, _clip), "where": _op(3, _where),
    "gt": _op(2, lambda a, b, d: _compare(a, b, a > b)), "lt": _op(2, lambda a, b, d: _compare(a, b, a < b)),
}


def validate(ast) -> dict:
    """한도·화이트리스트 검사. 통과하면 {nodes, depth, fields}, 아니면 DSLError."""
    count, deepest, fields = 0, 0, set()

    def walk(node, depth):
        nonlocal count, deepest
        if depth > MAX_DEPTH:
            raise DSLError(f"깊이 {MAX_DEPTH} 초과")
        count += 1
        deepest = max(deepest, depth)
        if count > MAX_NODES:
            raise DSLError(f"노드 {MAX_NODES} 초과")
        if type(node) is not dict:
            raise DSLError("노드는 객체여야 한다")
        keys = set(node)
        if keys == {"field"}:
            if type(node["field"]) is not str or node["field"] not in FIELDS:
                raise DSLError("허용되지 않는 필드")
            fields.add(node["field"])
            return
        if keys == {"const"}:
            v = node["const"]
            if type(v) not in (int, float) or not -MAX_CONST <= v <= MAX_CONST:
                raise DSLError("상수는 유한한 숫자여야 한다")
            return
        name = node.get("op")
        if type(name) is not str or name not in OPERATORS:
            raise DSLError("허용되지 않는 연산자")
        arity, windowed, need, _ = OPERATORS[name]
        expected = {"op"} | ({"args"} if arity else set()) | ({"window"} if windowed else set())
        if keys - {"args"} != expected - {"args"} or (arity and "args" not in keys):
            raise DSLError(f"{name}: 키가 맞지 않는다")
        args = node.get("args", [])
        if type(args) is not list or len(args) != arity:
            raise DSLError(f"{name}: 인자 {arity}개 필요")
        if windowed:
            w = node["window"]
            if type(w) is not int or not MIN_WINDOW <= w <= MAX_WINDOW:
                raise DSLError(f"{name}: window 는 {MIN_WINDOW}..{MAX_WINDOW} 정수")
        fields.update(need)
        for a in args:
            walk(a, depth + 1)

    walk(ast, 1)
    return {"nodes": count, "depth": deepest, "fields": sorted(fields)}


def formula(ast) -> str:
    validate(ast)

    def text(n):
        if "field" in n:
            return n["field"]
        if "const" in n:
            return repr(n["const"])
        parts = [text(a) for a in n.get("args", [])] + ([str(n["window"])] if "window" in n else [])
        return f"{n['op']}({', '.join(parts)})"

    return text(ast)


def evaluate(ast, data: dict) -> np.ndarray:
    """AST 를 계산한다. 입력이 1차원이면 1차원, 2차원이면 (T, 종목수) 를 돌려준다. 계산 불가 값은 NaN."""
    need = validate(ast)["fields"]
    missing = [f for f in need if f not in data]
    if missing or not data:
        raise DSLError(f"자료에 필드가 없다: {missing}")
    arrays = {f: np.asarray(data[f], dtype=float) for f in FIELDS if f in data}
    if not arrays:
        raise DSLError("자료에 필드가 없다")
    shape = next(iter(arrays.values())).shape
    if len(shape) not in (1, 2) or any(a.shape != shape for a in arrays.values()):
        raise DSLError("필드의 모양이 서로 다르다")
    frames = {f: pd.DataFrame(np.where(np.isfinite(a), a, np.nan).reshape(shape[0], -1)) for f, a in arrays.items()}
    ref = next(iter(frames.values()))

    def run(n):
        if "field" in n:
            return frames[n["field"]]
        if "const" in n:
            return _like(np.full(ref.shape, float(n["const"])), ref)
        _, windowed, _, fn = OPERATORS[n["op"]]
        args = [run(a) for a in n.get("args", [])] + ([n["window"]] if windowed else [])
        out = fn(*args, frames)
        return out.where(np.isfinite(out))

    with np.errstate(all="ignore"):
        return run(ast).to_numpy(dtype=float).reshape(shape)


# ---- 결정적 생성·변이 (rng 는 numpy Generator)
_WINDOWS = (2, 3, 5, 10, 20, 40, 60, 120, 252)
_SERIES_OPS = ("ts_mean", "ts_std", "ts_rank", "ts_delta", "ts_ret", "ts_ema", "ts_max", "ts_min",
               "ou_sscore", "kalman_vel", "perm_entropy")
_UNARY = ("cs_rank", "cs_zscore", "cs_demean", "neg", "abs", "tanh")
_BINARY = ("add", "sub", "mul", "div", "gt", "lt")


def _pick(rng, seq):
    return seq[int(rng.integers(len(seq)))]


def random_ast(rng, depth: int = 3) -> dict:
    r = rng.random()
    if depth <= 1 or r < 0.15:
        return {"field": _pick(rng, FIELDS)}
    if r < 0.55:
        return {"op": _pick(rng, _SERIES_OPS), "args": [random_ast(rng, depth - 1)], "window": _pick(rng, _WINDOWS)}
    if r < 0.70:
        return {"op": _pick(rng, _UNARY), "args": [random_ast(rng, depth - 1)]}
    if r < 0.82:
        return {"op": _pick(rng, _BINARY), "args": [random_ast(rng, depth - 1), random_ast(rng, depth - 1)]}
    if r < 0.90:
        return {"op": "ts_corr", "args": [random_ast(rng, depth - 1), random_ast(rng, depth - 1)],
                "window": _pick(rng, _WINDOWS)}
    return {"op": _pick(rng, ("yang_zhang_vol", "amihud")), "window": _pick(rng, _WINDOWS)}


def _nodes(ast) -> list[dict]:
    out, stack = [], [ast]
    while stack:
        n = stack.pop()
        out.append(n)
        stack.extend(n.get("args", []))
    return out


def mutate(ast: dict, rng, other: dict | None = None) -> dict:
    """노드 하나를 바꾼다(창 변경·감싸기·부분 교체). other 를 주면 그 부분 트리를 접붙인다. 한도를 넘으면 새 무작위 식."""
    child = copy.deepcopy(ast)
    target = _pick(rng, _nodes(child))
    r = rng.random()
    if other is not None:
        new = copy.deepcopy(_pick(rng, _nodes(other)))
    elif "window" in target and r < 0.5:
        new = {**target, "window": _pick(rng, _WINDOWS)}
    elif r < 0.75:
        new = {"op": _pick(rng, _UNARY), "args": [dict(target)]}
    else:
        new = random_ast(rng, 3)
    target.clear()
    target.update(new)
    try:
        validate(child)
    except DSLError:
        return random_ast(rng, 3)
    return child
