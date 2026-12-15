"""알파 팩토리: 가설의 생명주기를 기록하고 관문마다 걸러낸다. PAPER 전용, 주문·실전 경로 없음.

proposed → specified → lookahead_tested → gauntlet → shadow → scorecard → promoted_paper, 실패는 rejected(reason, stage).
- 모든 가설은 data/research/hypotheses.json 에 영구 보존한다(기각 포함, 삭제 없음, 같은 문장 재제안 차단).
- LLM 이 만든 코드는 문자열로 저장만 한다. exec/eval 하지 않는다. 검증은 호출자가 넘긴 callable 로 한다.
- 통과하지 못하면 이유와 단계를 적어 둔다. 통과가 수익을 보장하지 않는다(표본 60거래일 미만이면 승격 불가).
"""
from __future__ import annotations

import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import experiments  # noqa: E402

STAGES = ("proposed", "specified", "lookahead_tested", "gauntlet", "shadow", "scorecard", "promoted_paper")
SOURCES = ("gemini", "claude", "human")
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
    return _move(h, to)


def register_spec(h: dict, code_or_spec, by: str = "human") -> dict:
    """사람·외부가 만든 명세를 저장하고 proposed -> specified 로 전이(공개 API). 코드는 저장만 하며 실행하지 않는다."""
    spec = dict(code_or_spec) if isinstance(code_or_spec, dict) else {"code": str(code_or_spec)[:20000]}
    h["spec"] = {**(h.get("spec") or {}), **spec, "executed": False, "by": _clean(by, 60)}
    return _advance(h, "specified")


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


def run_gauntlet(h: dict, returns, turnover, perf_matrix, **kw) -> dict:
    """validation_lab.gauntlet 호출. 시행 수는 experiments 장부에 남긴다. 실패하면 사유와 함께 기각."""
    from quant_core import validation_lab
    pm = np.asarray(perf_matrix, dtype=float)
    res = validation_lab.gauntlet(returns, turnover, perf_matrix, **kw)
    experiments.log(f"alpha_factory:{h['id']}", int(pm.shape[1]) if pm.ndim == 2 else 1, [h["id"]] if res["passed"] else [], h["statement"][:80])
    h["gauntlet"] = {"passed": res["passed"], "reasons": res["reasons"], "n_trials": res["n_trials"]}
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
