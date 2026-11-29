"""전 에이전트가 한 사이클을 도는 과거 재현 (사이트 실시간). 가상 자금, 한 종목, 당일 매수·매도.

  python scripts/full_cycle.py random --countdown 90

순서: 00 개회 → 안티그래비티 번역 → 01~04 분석 → 05·06 토론 → 07~10 투표 → 12 헤지 → 11 종목 결정 → 18 리스크 → 00 정리
→ 장중 재생(02·06·11 매수 심사, 19 집행, 21 감시) → 20 보고. 13~17 은 '개발 회의' 칸에서 따로 점검한다.
가리는 방법은 blind_replay 와 같다: 도구 없는 새 에이전트에게 그 시각까지의 자료만 준다. 뉴스는 개장 전에 나온 제목만.
코덱스·서류직원 22~25(웹을 검색해 미래가 새어 나간다)는 재현에서 뺀다.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blind_replay as br  # noqa: E402
import intraday  # noqa: E402
import log_step  # noqa: E402
import modes  # noqa: E402
import translator  # noqa: E402
import worklog  # noqa: E402
from common import DATA, ROOT, save_json  # noqa: E402
from safety import NY  # noqa: E402

JSON_RULE = '이번 답은 {"say": "한국어 2~3문장"} 형식의 JSON 객체 하나만 낸다. 위의 다른 출력 형식은 쓰지 않는다.'
TASKS = {
    "01": "후보들의 펀더멘털 단서(자료에 있는 것만)를 평가하라. 없는 사실은 만들지 마라.",
    "02": "후보들의 추세·VWAP·시가 15분 흐름을 차트 관점에서 비교하라.",
    "03": "QQQ 흐름으로 오늘 위험자산 선호를 판단하라.",
    "04": "개장 전 뉴스 제목으로 후보별 분위기를 평가하라.",
    "05": "분석 결과를 근거로 가장 살 만한 후보를 강하게 주장하라.",
    "06": "05 의 주장을 반박하고 잃을 수 있는 시나리오를 말하라.",
    "07": "가치 관점에서 찬반을 말하라.", "08": "거시·자산배분 관점에서 찬반을 말하라.",
    "09": "성장 관점에서 찬반을 말하라.", "10": "역발상 관점에서 찬반을 말하라.",
    "12": "하방을 막을 방법(현금 비중·손절)을 제안하라.",
    "18": "한 번 손절 시 손실이 자산의 0.5% 이내인지, 막아야 할 위험이 있는지 판정하라.",
}
DEV_TASKS = {
    "13": "저장된 과거 검증 요약을 보고 무엇이 확인됐고 안 됐는지 말하라.",
    "14": "그 검증의 과최적화·편향 위험을 비판하라.",
    "15": "테스트 결과 요약을 보고 남은 확인 항목을 말하라.",
    "16": "자료의 안전장치 목록을 보고 보안·주문 안전의 빈틈을 말하라.",
    "17": "이번 사이클에서 토큰을 아낄 방법을 말하라.",
}


def agent_file(agent_id: str) -> tuple[str, str]:
    """(모델, 지침 본문). 최상위 모델은 사용 크레딧이 필요해 조율자는 opus 로 돈다."""
    path = next((ROOT / ".claude" / "agents").glob(f"{agent_id}_*.md"))
    head, body = path.read_text(encoding="utf-8").split("---", 2)[1:]
    m = re.search(r"^model:\s*(\w+)", head, re.M)
    return (m.group(1) if m else "sonnet"), body.strip()


def call(agent_id: str, task: str, payload: dict, runner=subprocess.run) -> str:
    """도구 없는 새 프로세스. 실제 에이전트 지침을 시스템 지시로 쓴다."""
    import web_control
    model, body = agent_file(agent_id)
    br.SANDBOX.mkdir(parents=True, exist_ok=True)
    prompt = (f"{task}\n자료는 지금 시점까지의 것만 있다. 미래는 모른다. 파일은 읽을 수 없다.\n"
              f"자료: {json.dumps(payload, ensure_ascii=False)}\n{JSON_RULE}")
    cmd = [web_control.claude_binary(), "-p", prompt, "--model", model, "--tools", "", "--strict-mcp-config",
           "--append-system-prompt", body]
    try:
        r = runner(cmd, cwd=str(br.SANDBOX), env=web_control.claude_env(), capture_output=True, text=True, timeout=240,
                   stdin=subprocess.DEVNULL)
        m = re.search(r"\{.*\}", r.stdout or "", re.S)
        return " ".join(str(json.loads(m.group(0)).get("say", "")).split())[:380] if m else ""
    except (subprocess.SubprocessError, OSError, ValueError):
        return ""


class Room:
    """대화방에 바로 올리고, 재현 기록(log)에도 남긴다."""

    def __init__(self, post=True):
        self.log: list[str] = []
        self.post = post

    def say(self, agent_id: str, name: str, text: str, ch: str = "trade", at: str = "09:45") -> None:
        text = text or "(응답 없음)"
        if ch == "trade":
            self.log.append(f"{at} [{agent_id} {name}] {text}")
        if self.post:
            log_step.say(agent_id, f"[{at}] {text}", ch=ch)

    def stage(self, text: str) -> None:
        if self.post:
            log_step.stage(text)
            worklog.add(text)


def translate_news(titles: list[str], runner=subprocess.run, exe: str | None = None) -> dict[str, str]:
    """안티그래비티(번역 서기)에게 개장 전 뉴스 제목만 보낸다."""
    return translator.translate_titles(titles, runner, exe)[0]


def preopen_news(day: str, symbols: list[str], fetch=None) -> dict[str, list[str]]:
    """개장(뉴욕 09:30) 전에 나온 제목만."""
    import replay
    date_ = datetime.strptime(day, "%Y-%m-%d").date()
    cutoff = datetime.combine(date_, datetime.min.time(), NY).replace(hour=9, minute=30).timestamp()
    out = {}
    for s in symbols:
        try:
            items = replay.items_before((fetch or replay.google_news)(f"{s} stock", date_), cutoff)
        except Exception:  # noqa: BLE001
            items = []
        out[s] = [i["title"][:140] for i in sorted(items, key=lambda x: -x["ts"])[:3]]
    return out


def dev_payload() -> dict:
    load = lambda n: json.loads((DATA / n).read_text()) if (DATA / n).exists() else {}   # noqa: E731
    return {"단타검증": {"통과": load("backtest_intraday.json").get("passed")}, "스윙검증": {"통과": load("backtest_swing.json").get("passed")},
            "장기검증": {"통과": load("backtest_long.json").get("passed")}, "테스트": "전체 통과(작업 현황 참고)",
            "안전장치": ["모의투자 기본", "실전은 --live 와 당일 무장 필요", "손절 필수", "당일 -2.5% 차단", "에이전트 도구 없음(재현)"]}


def meeting(cands: list[dict], qqq: list[str], news: dict, room: Room, ask=call) -> dict:
    """09:45 한 사이클. 결과: 고른 종목과 11 의 설명."""
    names = [c["symbol"] for c in cands]
    base = {"candidates": cands, "qqq_first_15m": qqq, "news_before_open": news, "mode": "단타(1번) + 스윙(2번) 안정 조건, 당일 청산"}
    notes: dict[str, str] = {}

    def group(ids: list[str], title: str, extra: dict) -> None:
        room.stage(title)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = pool.map(lambda i: (i, ask(i, TASKS[i], {**base, **extra})), ids)
            for i, text in results:
                notes[i] = text
                room.say(i, "토론", text)

    room.say("00", "총괄", ask("00", "투자팀 회의를 열고 오늘 각 팀이 답할 질문을 정하라. 직접 매매하지 않는다.", base))
    group(["01", "02", "03", "04"], "1단계: 분석팀 01~04", {})
    group(["05"], "2단계: 강세 05", {"analysis": notes})
    group(["06"], "2단계: 약세 06", {"analysis": notes})
    group(["07", "08", "09", "10"], "3단계: 대가 투표 07~10", {"debate": {k: notes.get(k) for k in ("05", "06")}})
    group(["12"], "4단계: 헤지 12", {"opinions": notes})
    room.stage("5단계: 종목 결정 11")
    pick = ask("11", f"후보 {', '.join(names)} 중 한 종목을 고르고 이유를 말하라. 반드시 첫 단어로 종목코드를 적어라.", {**base, "opinions": notes})
    found = [s for s in names if re.search(rf"\b{s}\b", pick)]
    symbol = min(found, key=lambda s: re.search(rf"\b{s}\b", pick).start()) if found else names[0]
    room.say("11", "결정", pick or f"{symbol}: 응답이 없어 거래량 1위를 선택")
    group(["18"], "6단계: 리스크 18", {"picked": symbol, "plan": "당일 매수·매도, 손절 필수, 최대 비중 15%", "decision_11": pick})
    room.say("00", "총괄", ask("00", f"회의를 정리하라. 고른 종목은 {symbol} 이다. 한도를 늘리지 마라.", {"opinions": notes, "decision": pick}))
    return {"symbol": symbol, "reason": pick, "notes": notes}


def dev_meeting(room: Room, ask=call) -> None:
    payload = dev_payload()
    with ThreadPoolExecutor(max_workers=3) as pool:
        for i, text in pool.map(lambda i: (i, ask(i, DEV_TASKS[i], payload)), list(DEV_TASKS)):
            room.say(i, "개발", text, ch="dev")


def report_head(out: dict) -> str:
    """보고 첫머리는 에이전트에게 맡기지 않고 코드가 붙인다."""
    return "【가상 자금 모의투자·실거래 아님】" + ("【연습 규칙 강제 매수: 심사는 사지 말자였음】" if out.get("forced") else "")


def report_facts(out: dict) -> dict:
    return {"거래 성격": report_head(out), "종목": out.get("symbol"), "매수가(USD)": out.get("buy"), "매도가(USD)": out.get("sell"),
            "매도 이유": out.get("why"), "손익(USD, 수수료 포함)": out.get("pnl")}


def run(day: str, intra: dict, daily: dict, room: Room, screen=None, ask=call, entry_ask=br.ask, news_fetch=None,
        translate=translate_news) -> dict:
    cands, stable = br.shortlist(intra, daily, day)
    if not cands:
        return {"day": day, "traded": False, "reason": "후보 자료 없음", "log": room.log}
    brief = [{k: (round(v, 4) if isinstance(v, float) else v) for k, v in c.items()} for c in cands]
    day_key = datetime.strptime(day, "%Y-%m-%d").date()
    qqq = br.bars_text(br.upto(dict(intraday.sessions(intra["QQQ"]))[day_key], 2), 3)
    room.stage("안티그래비티: 개장 전 뉴스 번역")
    news = preopen_news(day, [c["symbol"] for c in cands], news_fetch)
    titles = [t for v in news.values() for t in v][:15]
    ko = translate(titles)
    for t in titles[:5]:
        if t in ko:
            owner = next(s for s, v in news.items() if t in v)
            room.say("04", "안티그래비티 번역", f"[안티그래비티 번역] {owner}: {ko[t]}", at="09:30")
    if not ko:
        room.say("04", "안티그래비티 번역", "[안티그래비티] 번역할 개장 전 뉴스가 없거나 응답이 없습니다.", at="09:30")
    result = meeting(brief, qqq, news, room, ask)
    dev = ThreadPoolExecutor(max_workers=1)
    dev_job = dev.submit(dev_meeting, room, ask)              # 개발 점검은 뒤에서 같이 돈다
    symbol = result["symbol"]
    head = list(room.log)

    def entry(role, task, payload):                           # 종목은 회의에서 이미 정했다
        if "한 종목을 골라라" in task:
            return {"symbol": symbol, "reason": "회의에서 결정"}
        return entry_ask(role, task, payload)

    def watch(sym, bars, log, pos):
        if screen:
            screen.watch(sym, bars, head + [x for x in log if "11 선정" not in x], pos)

    room.stage(f"장중 재생: {symbol}")
    if screen:
        screen.open(symbol)
        screen.said = len(head)
    out = br.run_day(day, intra, daily, agent=entry, practice=True, watch=watch)
    out["log"] = head + [x for x in out["log"] if "11 선정" not in x]
    summary = report_facts(out)
    said = ask("20", "오늘 결과를 주인님께 보고체로 짧게 정리하라. '거래 성격'을 첫 문장에 그대로 밝혀라.", summary) or "보고 응답 없음"
    out["log"].append(f"16:00 [20 보고] {report_head(out)} {said}")
    dev_job.result(timeout=600)
    out["meeting"] = result["notes"]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("day", help="YYYY-MM-DD 또는 random")
    ap.add_argument("--delay", type=float, default=3.0)
    ap.add_argument("--countdown", type=int, default=0)
    a = ap.parse_args(argv)
    import market_feed
    symbols = sorted({s for m in ("beast", "scalp") for s in modes.universe_for(m)
                      if modes.is_risk_asset(s) and s not in modes.INDEX_ETFS and s not in modes.LEVERAGED and s != "QQQ"})
    intra = market_feed.download(symbols + ["QQQ"], "5m", "60d")
    daily = market_feed.download(symbols + ["QQQ"], "1d", "2y")
    day = br.random_day([str(d) for d, _ in intraday.sessions(intra["QQQ"])]) if a.day == "random" else a.day
    screen = br.Screen(day, daily, delay=a.delay)
    import replay
    screen.prepare()
    save_json(replay.FLAG, {"cutoff_kst": f"{day} 연습", "ts": 0, "ny_day": day, "sim_time": f"{day} (뉴욕) 회의 준비"})
    room = Room()
    for left in range(a.countdown, 0, -15):
        room.stage(f"전 에이전트 사이클이 {left}초 뒤 시작됩니다")
        time.sleep(min(15, left))
    room.stage(f"{day} 전 에이전트 사이클 시작")
    result = run(day, intra, daily, room, screen)
    folder = DATA / "replay_blind"
    folder.mkdir(parents=True, exist_ok=True)
    save_json(folder / f"{day}.json", result)
    (folder / f"{day}.md").write_text(br.report(result), encoding="utf-8")
    if result.get("symbol"):
        screen.finish(result, intra)
    worklog.add(f"{day} {result.get('symbol', '-')} 전 에이전트 사이클 완료 · 손익 {result.get('pnl', 0):+.2f}$", "done")
    print(br.report(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
