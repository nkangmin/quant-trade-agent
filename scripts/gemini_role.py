"""읽기 전용 분석 역할(01~04, 10, 12)을 Gemini 상위 모델(격리된 agy)로 돌린다. 실패하면 0 이 아닌 코드로 끝나고, 조율자가 Claude 하위 에이전트를 부른다.

  python scripts/gemini_role.py 01 --symbols NVDA,AAPL
  python scripts/gemini_role.py 12
끄기(Claude 만 사용): data/gemini_roles.off 파일을 만들거나 환경변수 GEMINI_ROLES=0.
주문·수량은 만들지 않는다. 결과는 오늘 debate_log.json 의 자기 번호 칸에만 쓴다.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import anip  # noqa: E402
import antigravity_team  # noqa: E402
import common  # noqa: E402
import llm_router  # noqa: E402
import log_step  # noqa: E402
import usage  # noqa: E402

ALLOWED = frozenset({"01", "02", "03", "04", "10", "12"})     # 여기에 없는 역할(00·11·18·19 포함)은 이 경로로 돌릴 수 없다
MAX_SYMBOLS = 6
_BELIEF_KEYS = ("symbol", "horizon_bars", "expected_return_bps", "return_std_bps", "tail_left_5pct_bps", "p_up",
                "epistemic_uncertainty", "regime_posterior", "signal_lineage", "falsification_trigger")
_FILES = (("today_market.md", 3000), ("ta_report.md", 6000), ("news_digest.md", 4000), ("lessons_learned.json", 3000))


def enabled() -> bool:
    return not common.solo_claude() and os.environ.get("GEMINI_ROLES", "1") != "0" and not (common.DATA / "gemini_roles.off").exists()


def _read(name: str) -> str:
    try:
        return (common.DATA / name).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def build_prompt(agent_id: str, symbols: list[str]) -> str:
    md = next((common.ROOT / ".claude" / "agents").glob(f"{agent_id}_*.md")).read_text(encoding="utf-8")
    parts = [md.split("---", 2)[-1],
             "당신은 파일을 읽거나 도구를 쓰지 않는다. 필요한 자료는 모두 아래에 있다. 명령·파일 접근 없이 JSON 한 개만 답한다."]
    for name in ("mode_playbook.md", "mode_brief.md"):
        parts.append(f"## data/{name}\n{_read(name)[:6000]}")
    for name, limit in _FILES:
        parts.append(f"## data/{name}\n{llm_router.sanitize_untrusted(_read(name)[:limit], limit)}")
    if agent_id in ("10", "12"):       # 앞 단계 JSON (조율자가 Claude 에이전트에게 넘기는 것)
        import cognitive_round
        steps = cognitive_round.fresh_steps(log_step.DEBATE, common.DATA / "anip_pre.json")
        prev = {k: v for k, v in steps.items() if k < agent_id and k != "11"}
        if prev:
            parts.append("## 앞 단계 JSON\n" + llm_router.sanitize_untrusted(json.dumps(prev, ensure_ascii=False, indent=1), 12000))
    if agent_id == "12":
        parts.append("## data/anip_bus/latest.json\n" + llm_router.sanitize_untrusted(_read("anip_bus/latest.json"), 8000))
        parts.append('답 형식: {"agent":"12","defense_weights":{"SGOV":0.0,"GLD":0.0,"TLT":0.0},"hedge_trigger":"<=80자","reason":"<=150자"}')
    else:
        parts.append(f"대상 종목: {', '.join(symbols)}. 답 형식(위 스키마보다 우선): "
                     '{"beliefs":[종목마다 ANIP 객체 하나]} 각 객체의 필드는 ' + ", ".join(_BELIEF_KEYS)
                     + ". regime_posterior 는 BULL/SIDEWAYS/VOLATILE/CRASH 합 1. model_family 는 gemini 다."
                     + (' 실적 D-2 이내 종목 객체에는 "earnings_flag":true.' if agent_id == "01" else ""))
    return "\n\n".join(parts)


def parse_reply(agent_id: str, text: str, symbols: list[str]) -> dict:
    """스키마를 검사해 저장할 단계 객체를 만든다. 어긋나면 ValueError."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("JSON 이 없음")
    raw = json.loads(m.group(0))
    stamp = {"model_family": "gemini", "model_id": f"gemini:{antigravity_team.TOP_MODEL}"}
    if agent_id == "12":
        w = raw.get("defense_weights")
        # 국면 상한(common.REGIME_CAPS)은 주식 비중 상한이다: 키를 안전자산으로만 제한하면 방어안이 상한을 넘길 수 없다
        if not isinstance(w, dict) or set(w) != set(common.SAFE_ASSETS):
            raise ValueError("defense_weights 형식")
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1 for v in w.values()) or sum(w.values()) > 1.001:
            raise ValueError("defense_weights 범위")
        if not all(isinstance(raw.get(k), str) and raw[k] for k in ("hedge_trigger", "reason")):
            raise ValueError("hedge_trigger/reason 누락")
        return {"agent": "12", **stamp, "defense_weights": w, "hedge_trigger": raw["hedge_trigger"][:80], "reason": raw["reason"][:150]}
    rows = raw.get("beliefs")
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("beliefs 배열이 아님")
    if sorted(str(r.get("symbol", "")).upper() for r in rows) != sorted(symbols):
        raise ValueError("종목이 요청과 다름")
    out, flagged = [], []
    for r in rows:
        b = {k: r[k] for k in _BELIEF_KEYS if k in r}
        b.update(stamp, agent_id=agent_id, symbol=str(r["symbol"]).upper())
        if isinstance(b.get("signal_lineage"), list):         # 6종목이 저장 한도를 넘지 않게 자른다
            b["signal_lineage"] = [str(x)[:40] for x in b["signal_lineage"][:3]]
        if isinstance(b.get("falsification_trigger"), str):
            b["falsification_trigger"] = b["falsification_trigger"][:80]
        anip.validate_belief(b)                       # AnipError 는 ValueError
        out.append(b)
        if r.get("earnings_flag") is True:
            flagged.append(b["symbol"])
    return {"anip": out, **({"earnings_flag": flagged} if flagged else {})}


def run(agent_id: str, symbols: list[str], out: Path | None = None, caller=None) -> dict:
    if agent_id not in ALLOWED:
        raise PermissionError(f"허용되지 않은 역할: {agent_id}")
    if not enabled():
        raise RuntimeError("꺼져 있음")
    symbols = list(dict.fromkeys(s.strip().upper() for s in symbols if s.strip()))
    if agent_id != "12" and not (0 < len(symbols) <= MAX_SYMBOLS and all(re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", s) for s in symbols)):
        raise ValueError(f"--symbols 는 1~{MAX_SYMBOLS}개 티커")
    if not usage.family_available("gemini"):
        raise RuntimeError("gemini 쿨다운 중")
    try:
        text = (caller or llm_router._default_antigravity)(build_prompt(agent_id, symbols), "pro")
    except Exception as e:
        usage.record_call("gemini", "gemini:pro", False, llm_router._kind(e))
        raise RuntimeError(f"호출 실패({llm_router._kind(e)}): {str(e)[:80]}") from None
    try:
        step = parse_reply(agent_id, text, symbols)
        log_step.record_step(agent_id, step, out)
    except Exception:
        usage.record_call("gemini", "gemini:pro", False, "parse")
        raise
    usage.record_call("gemini", "gemini:pro", True)
    return step


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("agent_id")
    ap.add_argument("--symbols", default="")
    ap.add_argument("--out", help="시험용: debate_log.json 대신 쓸 경로")
    a = ap.parse_args(argv)
    try:
        step = run(a.agent_id, a.symbols.split(","), Path(a.out) if a.out else None)
    except Exception as e:      # noqa: BLE001 - 어떤 실패든 Claude 로 넘긴다
        print(f"gemini_role 실패: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
        return 2 if isinstance(e, PermissionError) else 1
    print(json.dumps(step, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
