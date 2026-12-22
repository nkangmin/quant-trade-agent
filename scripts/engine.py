"""pod 별 엔진 선택과 에이전트 편성. 코드가 후보를 먼저 고르고, 필요한 에이전트만 부른다.

  python scripts/engine.py plan [--round N]   data/engine_plan.md 를 쓴다

분봉: intraday.py(micro) · 스윙: engine_swing.py(event, 기본) · 장기: engine_long.py(macro)
분봉·스윙은 후보도 보유 종목도 없으면 에이전트를 부르지 않는다 (토큰 0).
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import modes  # noqa: E402
from common import load_json, save_json  # noqa: E402
from safety import NY  # noqa: E402

ENGINES = {"intraday": ("intraday.py", "분봉 엔진", "intraday_report.md"),
           "swing": ("engine_swing.py", "스윙 엔진", "engine_swing.md"),
           "long": ("engine_long.py", "장기 엔진", "engine_long.md")}
STYLE = {
    "intraday": "속도 우선. 토론하지 않는다. 차트·분봉·호가를 보고 02 가 판단하고 06 이 반대 근거를 한 번만 말한 뒤 11 이 바로 정한다.",
    "swing": "차트와 종목 흐름 우선. 05 와 06 은 한 번씩만 주고받는다. 며칠 안에 결론이 나지 않을 근거는 쓰지 않는다.",
    "long": "깊게 본다. 실적·거시·가치·성장·역발상까지 모두 토론하고 천천히 분할한다.",
}
POD_KIND = {"micro": "intraday", "event": "swing", "macro": "long"}
POD_STYLE = {
    "statarb": "페어 스프레드 되돌림만 본다. 싼 쪽 롱만 사고, '참고만' 신호는 주문하지 않는다.",
    "shield": "방어만 한다. 안전자산 외 신규 매수는 하지 않는다.",
    "omni": STYLE["long"],
}
STALE = 20 * 60


def kind(name: str | None = None) -> str:
    """엔진 종류. 종류 이름이면 그대로, 그 밖(옛 모드 이름·None)은 현재 pod 의 엔진."""
    return name if name in ENGINES else POD_KIND.get(modes.get_pod(common.DATA / "mode.json"), "swing")


def scan_args(name: str | None = None) -> list[str]:
    return [ENGINES[kind(name)][0], "scan"]


def candidates(name: str | None = None, now: float | None = None) -> list[str]:
    """엔진이 지금 살 만하다고 낸 종목. 자료가 없거나 오래되면 빈 목록."""
    now = now or time.time()
    name = kind(name)
    if name == "intraday":
        snap = load_json(common.DATA / "intraday_state.json", {}) or {}
        today = datetime.fromtimestamp(now, NY).date().isoformat()
        if now - float(snap.get("ts", 0)) > STALE or not snap.get("index_up"):
            return []
        return sorted(s for s, r in (snap.get("symbols") or {}).items()
                      if r.get("in_play") and r.get("above_vwap") and r.get("date") == today and s not in modes.LEVERAGED)
    path = common.DATA / ENGINES[name][2]
    try:
        if now - path.stat().st_mtime > 24 * 3600:
            return []
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    return re.findall(r"^- ([A-Z][A-Z.]{0,5}):", text, re.M)


def agents(name: str, round_no: int, found: list[str], holdings: list[str]) -> list[list[str]]:
    """부를 순서. 안쪽 목록은 동시에 부른다. 빈 목록이면 이번 라운드는 에이전트 없이 넘어간다."""
    watch = [["21"]] if holdings else []
    decide = [["11"], ["18"], ["19"]]
    if name == "intraday":
        return watch + ([["02"], ["06"]] + decide if found else ([["11"], ["18"], ["19"]] if holdings and round_no == 1 else []))
    if name == "swing":
        if not found and not holdings:
            return []
        first = [["02", "04"], ["05"], ["06"]] if round_no <= 1 else [["02"], ["06"]]
        return watch + first + decide
    if round_no <= 1:
        return watch + [["01", "02", "03", "04"], ["05"], ["06"], ["07", "08", "09", "10"], ["12"]] + decide
    return watch + [["04"], ["06"]] + decide


def pod_agents(pod: str, round_no: int, found: list[str], holdings: list[str]) -> list[list[str]]:
    """statarb 는 스윙 편성, omni 는 장기 편성, shield 는 방어 편성. statarb·shield 는 할 일이 없으면 부르지 않는다."""
    if pod == "statarb":
        return agents("swing", round_no, found, holdings)
    if pod == "shield":
        return ([["21"]] if holdings else []) + [["12"], ["11"], ["18"], ["19"]] if found or holdings else []
    return agents("long", round_no, found, holdings)


def violations(orders: list[dict], mode: str | None = None, now: float | None = None) -> list[str]:
    """스윙 pod(기본)는 엔진이 오늘 신호를 낸 종목만 산다 (검증을 통과한 방식 밖의 매수를 막는다)."""
    if modes.get_pod() != "event":
        return []
    ok = set(candidates("swing", now))
    return [f"{o.get('ticker')}: 스윙 엔진의 오늘 신호에 없는 종목입니다" for o in orders
            if str(o.get("side", "")).upper() == "BUY" and str(o.get("ticker")) not in ok]


def plan(mode: str | None = None, round_no: int = 1, now: float | None = None) -> dict:
    holdings = list(common.load_state().get("positions") or {})
    pod = modes.get_pod(common.DATA / "mode.json")
    if pod in POD_STYLE:
        import pod_engines                       # 순환 import 를 피해 여기서 부른다
        found = pod_engines.buys(pod_engines.scan(pod, now))
        steps = pod_agents(pod, round_no, found, holdings)
        title, name, report, style = modes.PODS[pod]["ko"], "pod 엔진", "pod_engine.md", POD_STYLE[pod]
    else:
        k = kind()
        _, name, report = ENGINES[k]
        title, style = modes.PODS[pod]["ko"], STYLE[k]
        found = candidates(k, now)
        steps = agents(k, round_no, found, holdings)
    lines = [f"# 이번 라운드 편성 · {title} · {name}", f"성향: {style}", f"엔진 보고서: data/{report}",
             f"후보: {', '.join(found) or '없음'}", f"보유: {', '.join(holdings) or '없음'}",
             "부를 에이전트(순서대로, 괄호 안은 동시에): " + (" → ".join(f"({', '.join(s)})" for s in steps) or "없음"),
             "여기 없는 에이전트는 부르지 않는다."]
    (common.DATA / "engine_plan.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    out = {"mode": modes.MODE, "pod": pod, "round": round_no, "candidates": found, "holdings": holdings, "steps": steps}
    save_json(common.DATA / "engine_state.json", out)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["plan"])
    ap.add_argument("--mode", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--round", type=int, default=1)
    a = ap.parse_args(argv)
    plan(round_no=a.round)
    print((common.DATA / "engine_plan.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
