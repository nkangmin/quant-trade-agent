"""에이전트 대화·진행 기록 (대시보드 단체 대화방이 읽는다). 한 줄 명령으로 짧게 호출한다.

  python scripts/log_step.py say --agent 05 --text "TSLA 손절 4.1% 로 좁힙니다" [--to 06] [--ch trade]
  python scripts/log_step.py stage --text "차트분석 중"        (현재 단계 표시)
  python scripts/log_step.py reset                              (오늘 대화 초기화)
  python scripts/log_step.py step --agent 05 < 결과.json         (단계 결과 JSON 을 stdin 으로 저장)
  python scripts/log_step.py newcycle --text YFINANCE           (오늘 사이클 기록 비우기)

  python scripts/log_step.py order --role news-clerk --symbols NVDA,AAPL [--focus earnings]   (조율자 00 → 코덱스 백오피스 지시)

본문은 400자까지, 최근 400개만 유지한다. 외부 텍스트를 그대로 옮기지 말고 에이전트 자신의 판단을 쓴다.
"""
from __future__ import annotations

import argparse
import json
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA, save_json  # noqa: E402

CHAT = DATA / "chat_log.json"
STAGE = DATA / "run_status.json"
KEEP, MAXLEN = 400, 400
EXTERNAL_IDS = ("GM-P", "GM-F", "AG-C", "AG-T", "CX-1", "CX-2")     # 시연(max_id>=25)에서만 발언


def _load(path: Path) -> list:
    try:
        v = json.loads(path.read_text(encoding="utf-8"))
        return v if isinstance(v, list) else []
    except (OSError, ValueError):
        return []


def say(agent: str, text: str, to: str | None = None, ch: str = "trade", path: Path | None = None,
        max_id: int = 20) -> dict:          # 21~25(감시·서류)는 시연처럼 명시할 때만
    agent = str(agent).zfill(2)
    ok = (agent.isdigit() and 0 <= int(agent) <= max_id) or (max_id >= 25 and agent in EXTERNAL_IDS)
    if not ok or ch not in ("trade", "dev"):
        raise ValueError("agent 는 00~20, ch 는 trade/dev")
    p = path or CHAT
    rows = _load(p)
    rec = {"ts": datetime.now().isoformat(timespec="seconds"), "agent": agent, "ch": ch, "to": to, "text": " ".join(text.split())[:MAXLEN]}
    if path is None:                                  # 실제 대화방에만 실행 ID 를 붙인다 (시험용 경로 제외)
        try:
            import run_state
            rid = run_state.load().get("run_id")
            if rid:
                rec["run_id"] = rid
        except Exception:
            pass
    rows.append(rec)
    save_json(p, rows[-KEEP:])
    return rec


DEBATE = DATA / "debate_log.json"
STEP_KEYS = {f"{i:02d}" for i in range(0, 21)}


@contextmanager
def debate_lock(path: Path):
    """debate_log 를 읽고 고쳐 쓰는 동안 다른 프로세스가 끼어들지 못하게 한다(동시에 도는 역할·초기화)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "w") as lock:
        try:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        except ImportError:       # Windows
            pass
        yield


def new_cycle(data_source: str | None = None, path: Path | None = None) -> None:
    """오늘 투자 사이클의 단계 기록을 비운다(개발 점검 기록은 보존)."""
    p = path or DEBATE
    with debate_lock(p):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            d = d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            d = {}
        d["trade_mode"] = {"date": datetime.now().date().isoformat(), "data_source": data_source, "steps": {}}
        save_json(p, d)


def record_step(key: str, obj: dict, path: Path | None = None) -> None:
    """에이전트 단계 결과(JSON 객체)를 오늘 사이클 기록에 저장한다."""
    key = str(key).zfill(2)
    if key not in STEP_KEYS or not isinstance(obj, dict) or len(json.dumps(obj, ensure_ascii=False)) > 6000:
        raise ValueError("단계 번호는 00~20, 내용은 6,000자 이하 JSON 객체")
    p = path or DEBATE
    with debate_lock(p):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            d = d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            d = {}
        tm = d.setdefault("trade_mode", {"date": datetime.now().date().isoformat(), "steps": {}})
        tm.setdefault("steps", {})[key] = obj
        tm.setdefault("times", {})[key] = datetime.now().isoformat(timespec="seconds")
        save_json(p, d)


def stage(text: str, path: Path | None = None) -> None:
    save_json(path or STAGE, {"ts": datetime.now().isoformat(timespec="seconds"), "stage": " ".join(text.split())[:80]})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["say", "stage", "reset", "step", "newcycle", "order"])
    ap.add_argument("--role")
    ap.add_argument("--symbols", default="")
    ap.add_argument("--focus", default="general")
    ap.add_argument("--agent")
    ap.add_argument("--text", default="")
    ap.add_argument("--to")
    ap.add_argument("--ch", default="trade")
    a = ap.parse_args(argv)
    if a.cmd == "say":
        say(a.agent, a.text, a.to, a.ch)
    elif a.cmd == "step":
        try:
            record_step(a.agent, json.loads(a.text or sys.stdin.read()))
        except ValueError as e:
            print(f"저장 실패: {e}")
            return 2
    elif a.cmd == "order":
        import antigravity_team
        try:
            o = antigravity_team.save_order(a.role, a.symbols.split(","), a.focus)
        except ValueError as e:
            print(f"지시 거절: {e}")
            return 2
        say("00", f"코덱스 {o['role']} 에게 지시: {', '.join(o['symbols'])} ({o['focus']})")
        print("지시 저장")
    elif a.cmd == "newcycle":
        new_cycle(a.text or None)
    elif a.cmd == "stage":
        stage(a.text)
    else:
        save_json(CHAT, [])
        stage("새 사이클 준비")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
