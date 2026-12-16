"""알파 팩토리: 가설의 생명주기를 기록하고 관문마다 걸러낸다. PAPER 전용, 주문·실전 경로 없음.

proposed → specified → lookahead_tested → gauntlet → shadow → scorecard → promoted_paper, 실패는 rejected(reason, stage).
- 모든 가설은 data/research/hypotheses.json 에 영구 보존한다(기각 포함, 삭제 없음, 같은 문장 재제안 차단).
- LLM 이 만든 코드는 문자열로 저장만 한다. exec/eval 하지 않는다. 검증은 호출자가 넘긴 callable 로 한다.
- DSL 가설(alpha_dsl 의 JSON AST)은 코드 실행 없이 해석해 검증하며, 생존해도 shadow 까지만 간다.
- 통과하지 못하면 이유와 단계를 적어 둔다. 통과가 수익을 보장하지 않는다(표본 60거래일 미만이면 승격 불가).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alpha_dsl  # noqa: E402
import common  # noqa: E402
import experiments  # noqa: E402

STAGES = ("proposed", "specified", "lookahead_tested", "gauntlet", "shadow", "scorecard", "promoted_paper")
SOURCES = ("gemini", "claude", "human", "evolve")
MIN_SHADOW_DAYS = 60


class DuplicateHypothesis(ValueError):
    pass


def path() -> Path:
    return common.DATA / "research" / "hypotheses.json"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(s, limit=400) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(s or "")).strip()[:limit]


def _norm(s: str) -> str:
    return re.sub(r"\W+", "", str(s).lower())


def load() -> list[dict]:
    d = common.load_json(path(), [])
    return d if isinstance(d, list) else []


def _save(hs: list[dict]) -> None:
    old = {h["id"] for h in load()}
    if not old <= {h["id"] for h in hs}:
        raise ValueError("가설은 삭제할 수 없다")
    common.save_json(path(), hs)


def get(hid: str) -> dict | None:
    return next((h for h in load() if h["id"] == hid), None)


def _upsert(h: dict) -> dict:
    hs = load()
    for i, x in enumerate(hs):
        if x["id"] == h["id"]:
            hs[i] = h
            break
    else:
        hs.append(h)
    _save(hs)
    return h


def _move(h: dict, status: str, **info) -> dict:
    h["status"] = status
    h.setdefault("history", []).append({"ts": _now(), "status": status, **info})
    return _upsert(h)


def _advance(h: dict, to: str) -> dict:
    cur = h.get("status")
    if cur not in STAGES or STAGES.index(to) != STAGES.index(cur) + 1:
        raise ValueError(f"허용되지 않는 전이: {cur} -> {to}")
    if "dsl" in h and STAGES.index(to) > STAGES.index("shadow"):
        raise ValueError("DSL 가설은 shadow 까지만 승격할 수 있다")
    return _move(h, to)


def register_spec(h: dict, code_or_spec, by: str = "human") -> dict:
    """사람·외부가 만든 명세를 저장하고 proposed -> specified 로 전이(공개 API). 코드는 저장만 하며 실행하지 않는다."""
    spec = dict(code_or_spec) if isinstance(code_or_spec, dict) else {"code": str(code_or_spec)[:20000]}
    h["spec"] = {**(h.get("spec") or {}), **spec, "executed": False, "by": _clean(by, 60)}
    return _advance(h, "specified")


def register_presets(defs: dict, code: str, by: str, common_spec: dict | None = None, log=print) -> dict:
    """사전 등록(데이터를 보기 전에 호출): defs {라벨: {statement, name, mechanism, spec}} → {라벨: 가설 id}.
    새 가설은 proposed → specified 로 전이하고, 같은 문장이 이미 있으면 그 가설을 재사용한다(상태 유지).
    라벨(예: H0010)과 장부 id 가 다를 수 있으므로 호출자는 id 를 써야 한다."""
    ids = {}
    for label, d in defs.items():
        try:
            h = propose(d["statement"], "human")
        except DuplicateHypothesis:
            h = next(x for x in load() if _norm(x["statement"]) == _norm(d["statement"]))
            log(f"{label} 이미 등록: {h['id']} ({h.get('status')})")
        if h.get("status") == "proposed":
            h["name"], h["mechanism"] = _clean(d.get("name"), 120), _clean(d.get("mechanism"), 300)
            register_spec(h, {**(d.get("spec") or {}), **(common_spec or {}), "code": code, "label": label}, by)
        if h["id"] != label:
            log(f"주의: 라벨 {label} 의 장부 id 는 {h['id']}")
        ids[label] = h["id"]
    return ids


def reject(h: dict, reason: str, stage: str) -> dict:
    h["reason"], h["stage"] = _clean(reason, 300), stage
    return _move(h, "rejected", reason=h["reason"], stage=stage)


def propose(statement: str | None, source: str, router=None) -> dict | None:
    """새 가설. statement 가 비면 router(task, prompt)->{ok,text} 로 'hypothesis' 작업을 불러 문장을 받는다. 같은 문장은 DuplicateHypothesis."""
    if source not in SOURCES:
        raise ValueError(f"source: {source!r}")
    if not statement:
        res = (router or _route)("hypothesis", "검증 가능한 한 문장짜리 알파 가설 하나. 룩어헤드 없이 관측 가능한 데이터만 사용.")
        if not res or not res.get("ok"):
            return None
        statement = res.get("text")
    statement = _clean(statement)
    if not statement:
        raise ValueError("빈 가설")
    key = _norm(statement)
    hs = load()
    if any(_norm(h["statement"]) == key for h in hs):
        raise DuplicateHypothesis("이미 제안된 가설(기각 포함)")
    h = {"id": f"H{len(hs) + 1:04d}", "ts": _now(), "source": source, "statement": statement, "spec": {}, "status": "proposed",
         "history": [{"ts": _now(), "status": "proposed"}]}
    return _upsert(h)


def _route(task, prompt):
    import llm_router
    return llm_router.route(task, prompt)


def formalize(h: dict, router=None) -> dict:
    """route('formalize') 결과 = 후보 코드 문자열. 저장만 하고 실행하지 않는다. 실패하면 상태 유지."""
    res = (router or _route)("formalize", f"가설을 인과적(미래 비참조) signal(x)->배열 함수 코드로 옮겨라.\n가설: {h['statement']}")
    if not res or not res.get("ok") or not str(res.get("text", "")).strip():
        return h
    h["spec"] = {**(h.get("spec") or {}), "code": str(res["text"])[:20000], "executed": False, "by": f"{res.get('family')}:{res.get('tier')}"}
    return _advance(h, "specified")


def lookahead_test(signal_fn, prices, h: dict | None = None, n_cuts: int = 8, min_len: int = 20) -> dict:
    """인과성: 여러 t 에서 f(x[:t]) == f(x)[:t]. 미래를 보는 신호는 달라진다. h 를 주면 상태를 전이/기각한다."""
    x = np.asarray(prices, dtype=float)
    bad, err = [], ""
    try:
        full = np.asarray(signal_fn(x), dtype=float)
        if len(full) != len(x):
            err = "출력 길이가 입력과 다름"
        else:
            lo = min(min_len, len(x) - 1)
            for t in sorted({int(v) for v in np.linspace(lo, len(x) - 1, n_cuts)}):
                part = np.asarray(signal_fn(x[:t]), dtype=float)
                if len(part) != t or not np.allclose(part, full[:t], rtol=1e-9, atol=1e-12, equal_nan=True):
                    bad.append(t)
    except Exception as e:      # noqa: BLE001  신호 함수 오류는 곧 기각 사유
        err = f"신호 함수 오류: {type(e).__name__}"
    res = {"ok": not bad and not err, "violations": bad, "error": err}
    if h is not None:
        if res["ok"]:
            _advance(h, "lookahead_tested")
        else:
            reject(h, err or f"룩어헤드 의심: t={bad[:5]}", "lookahead_tested")
    return res


def run_gauntlet(h: dict, returns, turnover, perf_matrix, log_tried: int | None = None, **kw) -> dict:
    """validation_lab.gauntlet 호출. 시행 수는 experiments 장부에 남긴다. 실패하면 사유와 함께 기각."""
    from quant_core import validation_lab
    pm = np.asarray(perf_matrix, dtype=float)
    res = validation_lab.gauntlet(returns, turnover, perf_matrix, **kw)
    experiments.log(f"alpha_factory:{h['id']}", log_tried or (int(pm.shape[1]) if pm.ndim == 2 else 1), [h["id"]] if res["passed"] else [], h["statement"][:80])
    h["gauntlet"] = {"passed": res["passed"], "reasons": res["reasons"], "n_trials": res["n_trials"],
                     "cost_basis": res.get("cost_basis"), "sharpe_basis": res.get("sharpe_basis")}
    if res["passed"]:
        _advance(h, "gauntlet")
    else:
        reject(h, "; ".join(res["reasons"]), "gauntlet")
    return res


def to_shadow(h: dict) -> dict:
    return _advance(h, "shadow")


def _pick(d: dict, *keys):
    for k in keys:
        d = d.get(k) if isinstance(d, dict) else None
    return d


def check_scorecard(h: dict, shadow_summary: dict, benchmark: dict | None = None) -> dict:
    """그림자 성적이 QQQ 와 '규칙만' 을 모두 이겨야 한다. 표본 60거래일 미만이면 판정 보류('표본부족', 상태 유지).
    shadow_summary: {days, total} 또는 scorecard.summary() 형태. benchmark: {qqq, rules}."""
    s, b = shadow_summary or {}, benchmark or {}
    days = int(s.get("days") or 0)
    ret = s.get("total", _pick(s, "agents", "total"))
    qqq = b.get("qqq", _pick(s, "qqq", "total"))
    rules = b.get("rules", _pick(s, "rules", "total"))
    if days < MIN_SHADOW_DAYS:
        return {"ok": False, "reason": "표본부족", "days": days}
    if ret is None or qqq is None or rules is None:
        return {"ok": False, "reason": "비교 자료 부족", "days": days}
    ok = ret > qqq and ret > rules
    h["scorecard"] = {"days": days, "total": ret, "qqq": qqq, "rules": rules, "passed": ok}
    if ok:
        _advance(h, "scorecard")
        return {"ok": True, "reason": "", "days": days}
    reject(h, "QQQ 또는 규칙만 장부를 이기지 못함", "scorecard")
    return {"ok": False, "reason": "벤치마크 미달", "days": days}


def promote_paper(h: dict) -> dict:
    """상태만 바꾼다. 모의투자(PAPER) 전용이며 주문·실전 코드를 부르지 않는다."""
    h["paper_only"] = True
    return _advance(h, "promoted_paper")


def step(h: dict, router=None, signal_fn=None, prices=None, returns=None, turnover=None, perf_matrix=None,
         shadow_summary=None, benchmark=None, gauntlet_kw: dict | None = None) -> dict:
    """가능한 데까지 한 단계씩 전진한다. 재료가 없으면 거기서 멈춘다(상태는 보존)."""
    while h["status"] not in ("rejected", "promoted_paper"):
        st = h["status"]
        if st == "proposed":
            if router is None:
                break
            formalize(h, router)
            if h["status"] == "proposed":
                break
        elif st == "specified":
            if signal_fn is None or prices is None:
                break
            lookahead_test(signal_fn, prices, h)
        elif st == "lookahead_tested":
            if returns is None or turnover is None or perf_matrix is None:
                break
            run_gauntlet(h, returns, turnover, perf_matrix, **(gauntlet_kw or {}))
        elif st == "gauntlet":
            to_shadow(h)
        elif st == "shadow":
            if shadow_summary is None or not check_scorecard(h, shadow_summary, benchmark)["ok"] or h["status"] != "scorecard":
                break
        elif st == "scorecard":
            promote_paper(h)
    return h


# ---------------------------------------------------------------- 선언형 DSL (LLM·네트워크·코드 실행 없음)
MIN_BARS = 120
HOLDOUT_FRAC = 0.2
COST_BPS = 5.0


def _finite(v):
    """JSON 에 넣을 수 있는 float. NaN·inf·숫자 아님은 None."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _key(ast) -> str:
    try:
        text = json.dumps(ast, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        try:
            text = repr(ast)
        except RecursionError:
            text = "unprintable"
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def propose_dsl(ast, source: str = "human") -> dict:
    """AST 가설을 장부에 올린다. 한도·화이트리스트 위반도 기각 상태로 영구 기록한다. 같은 AST 는 DuplicateHypothesis."""
    key = _key(ast)
    try:
        text, err = alpha_dsl.formula(ast), ""
    except alpha_dsl.DSLError as e:
        text, err = "invalid", str(e)
    h = propose(f"DSL {key} {text}", source)
    try:      # 위반 AST 도 작고 직렬화 가능하면 원본을 남긴다
        stored = json.loads(json.dumps(ast, allow_nan=False))
        if err and len(json.dumps(stored)) > 4000:
            stored = None
    except (TypeError, ValueError, RecursionError):
        stored = None
    h["dsl"] = {"ast": stored, "formula": text[:2000], "hash": key}
    h["causal_ok"] = False
    return reject(h, err, "proposed") if err else _upsert(h)


def _market(data: dict) -> dict:
    """자료를 (T, 종목수) 배열로 맞춘다. 자료 문제는 가설 탓이 아니므로 장부를 건드리지 않고 ValueError."""
    out = {f: np.asarray(data[f], dtype=float) for f in alpha_dsl.FIELDS if f in data}
    out = {f: (a[:, None] if a.ndim == 1 else a) for f, a in out.items()}
    if "close" not in out or out["close"].ndim != 2 or len({a.shape for a in out.values()}) != 1:
        raise ValueError("close 가 필요하고 모든 필드의 모양이 같아야 한다")
    if len(out["close"]) < MIN_BARS:
        raise ValueError(f"표본 부족: {len(out['close'])} < {MIN_BARS}")
    return out


def _portfolio(signal: np.ndarray, data: dict, cost_bps: float) -> dict:
    """신호 → 롱 전용 비중(총 1 이하) → 다음 날 수익. 종목이 하나면 신호>0 일 때만 보유."""
    close = data["close"]
    ret = np.zeros_like(close)
    with np.errstate(all="ignore"):
        ret[1:] = close[1:] / close[:-1] - 1
    ret = np.where(np.isfinite(ret), ret, 0.0)
    s = np.where(np.isfinite(signal), signal, np.nan)
    if s.shape[1] == 1:
        w = np.where(s > 0, 1.0, 0.0)
    else:
        n = np.isfinite(s).sum(axis=1, keepdims=True)
        mean = np.nansum(s, axis=1, keepdims=True) / np.maximum(n, 1)
        w = np.where(np.isfinite(s), np.maximum(s - mean, 0.0), 0.0)
        total = w.sum(axis=1, keepdims=True)
        w = np.where(total > 1e-12, w / np.where(total > 1e-12, total, 1.0), 0.0)
    held = np.vstack([np.zeros((1, w.shape[1])), w[:-1]])      # t-1 비중이 t 수익을 받는다
    turnover = np.abs(np.diff(held, axis=0, prepend=np.zeros((1, w.shape[1])))).sum(axis=1)
    gross = (held * ret).sum(axis=1)
    return {"gross": gross, "net": gross - turnover * cost_bps / 1e4, "turnover": turnover, "bench": ret.mean(axis=1)}


def compile_and_test_dsl(h: dict, data: dict, peers=(), n_trials: int | None = None, cost_bps: float = COST_BPS,
                         gauntlet_kw: dict | None = None) -> dict:
    """proposed 상태의 DSL 가설을 계산 → 인과성 검사 → gauntlet → (통과 시) shadow. peers: 같은 라운드의 순수익 열(PBO용)."""
    from quant_core import validation_lab
    if "dsl" not in h or h.get("status") != "proposed":
        raise ValueError("proposed 상태의 DSL 가설만 검증한다")
    d = _market(data)
    ast = h["dsl"]["ast"]
    register_spec(h, {"dsl_ast": ast}, "alpha_dsl")

    def signal_fn(idx):
        return alpha_dsl.evaluate(ast, {f: a[: len(idx)] for f, a in d.items()})

    index = np.arange(len(d["close"]))
    look = lookahead_test(signal_fn, index, min_len=MIN_BARS // 2)
    h["causal_ok"] = look["ok"]
    if not look["ok"]:
        return reject(h, look["error"] or f"룩어헤드 의심: t={look['violations'][:5]}", "lookahead_tested")
    _advance(h, "lookahead_tested")
    try:
        p = _portfolio(signal_fn(index), d, cost_bps)
        excess = p["net"] - p["bench"]                        # 동일비중 보유를 이겨야 한다
        matrix = np.column_stack([p["net"], p["bench"], *peers])
        guard = validation_lab.HoldoutGuard(len(index), HOLDOUT_FRAC,
                                            common.DATA / "research" / "dsl_holdout" / f"{h['id']}.json")
        dev = guard.dev_idx
        h["scores"] = {"dev_sharpe": _finite(validation_lab.sharpe(excess[dev])),       # 진화의 부모 선택은 개발구간만
                       "turnover": _finite(p["turnover"][dev].mean())}
        if n_trials is None:
            n_trials = int(experiments.summary()["tried"]) + 1
        kw = {"cost_bps": cost_bps, **(gauntlet_kw or {}), "gross_returns": p["gross"], "guard": guard,
              "excess_matrix": excess[:, None], "n_trials": max(int(n_trials), matrix.shape[1])}
        res = run_gauntlet(h, p["net"], p["turnover"], matrix, log_tried=1, **kw)
    except Exception as e:      # noqa: BLE001  검증 오류도 실패로 영구 기록
        return reject(h, f"검증 오류: {type(e).__name__}", "gauntlet")
    for name, c in (res.get("checks") or {}).items():
        h["scores"][name] = _finite(c.get("value"))
    if res["passed"]:
        return to_shadow(h)
    return _upsert(h)


def evolve_round(data: dict, seed: int = 0, n_candidates: int = 8, cost_bps: float = COST_BPS,
                 gauntlet_kw: dict | None = None) -> dict:
    """결정적 진화 1회: 개발구간 점수가 높은 AST 를 변이·교배하고 나머지는 무작위. 같은 장부·seed 면 같은 결과."""
    d = _market(data)
    rng = np.random.default_rng(seed)
    hs = load()
    seen = {h["dsl"].get("hash") for h in hs if isinstance(h.get("dsl"), dict)}
    ranked = sorted((h for h in hs if h.get("causal_ok") and isinstance(h.get("dsl"), dict) and h["dsl"].get("ast")
                     and _finite((h.get("scores") or {}).get("dev_sharpe")) is not None),
                    key=lambda h: (-h["scores"]["dev_sharpe"], h["id"]))
    parents = [h["dsl"]["ast"] for h in ranked[:4]]
    asts = []
    for _ in range(max(0, n_candidates) * 20):
        if len(asts) >= n_candidates:
            break
        r = rng.random()
        if parents and r < 0.7:
            a = parents[int(rng.integers(len(parents)))]
            other = parents[int(rng.integers(len(parents)))] if r < 0.25 else None
            ast = alpha_dsl.mutate(a, rng, other)
        else:
            ast = alpha_dsl.random_ast(rng, 4)
        key = _key(ast)
        if key not in seen and "op" in ast:
            seen.add(key)
            asts.append(ast)

    usable = [a for a in asts if set(alpha_dsl.validate(a)["fields"]) <= set(d)]
    nets = {_key(a): _portfolio(alpha_dsl.evaluate(a, d), d, cost_bps)["net"] for a in usable}
    n_trials = int(experiments.summary()["tried"]) + len(usable)
    out = {"seed": int(seed), "tested": 0, "shadow": [], "failed": [], "skipped": len(asts) - len(usable)}
    for ast in usable:
        h = propose_dsl(ast, "evolve")
        compile_and_test_dsl(h, d, peers=[v for k, v in nets.items() if k != _key(ast)], n_trials=n_trials,
                             cost_bps=cost_bps, gauntlet_kw=gauntlet_kw)
        out["tested"] += 1
        out["shadow" if h["status"] == "shadow" else "failed"].append(h["id"])
    return out


def dsl_stats() -> dict:
    """DSL 가설 요약(JSON 안전). 장부가 없으면 빈 값."""
    items = []
    for h in load():
        dsl = h.get("dsl") if isinstance(h, dict) else None
        if not isinstance(dsl, dict):
            continue
        items.append({"id": str(h.get("id", "")), "formula": str(dsl.get("formula", "")), "ast": dsl.get("ast"),
                      "causal_ok": bool(h.get("causal_ok")), "status": str(h.get("status", "")),
                      "scores": {str(k): _finite(v) for k, v in (h.get("scores") or {}).items()},
                      "ts": str(h.get("ts", ""))})
    return {"total": len(items), "shadow": sum(i["status"] == "shadow" for i in items),
            "failed": sum(i["status"] == "rejected" for i in items), "items": items}


def load_cached(symbols: list[str], folder: Path | None = None) -> dict:
    """저장해 둔 일봉(market_data/daily)만 읽어 공통 날짜로 맞춘다. 네트워크를 쓰지 않는다."""
    import pandas as pd
    import market_data
    frames = []
    for s in symbols:
        try:
            frames.append(market_data.read(s, folder)[list(alpha_dsl.FIELDS)])
        except (OSError, KeyError, ValueError):
            continue
    if not frames:
        raise ValueError("저장된 일봉이 없다")
    joined = pd.concat(frames, axis=1, join="inner", keys=range(len(frames))).sort_index()
    return {f: joined.xs(f, axis=1, level=1).to_numpy(dtype=float) for f in alpha_dsl.FIELDS}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="알파 팩토리(PAPER 연구 전용)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ev = sub.add_parser("evolve", help="DSL 진화 1회(저장된 일봉만 사용)")
    ev.add_argument("--seed", type=int, help="기본값: 지금까지의 DSL 가설 수")
    ev.add_argument("--n", type=int, default=8)
    ev.add_argument("--symbols", nargs="+", default=common.UNIVERSE)
    a = ap.parse_args(argv)
    try:
        data = load_cached(a.symbols)
        seed = dsl_stats()["total"] if a.seed is None else a.seed
        res = evolve_round(data, seed=seed, n_candidates=a.n)
    except ValueError as e:
        print(f"evolve 실패: {e}", file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
