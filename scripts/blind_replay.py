"""지난 하루를 결과를 모른 채 5분 봉씩 진행하는 모의투자 (한 종목, 당일 매수·당일 매도, 1번+2번 혼합).

  python scripts/blind_replay.py 2026-11-27

가리는 방법
- 판단 시점마다 그때까지 끝난 봉만 잘라서 준다. 전일까지의 일봉만 지표에 쓴다.
- 에이전트는 파일·도구가 없는 새 프로세스라 잘라 준 숫자 말고는 아무것도 볼 수 없다. 날짜도 알려주지 않는다.
- 종목 선별·매수 신호·수량·손절·청산 규칙은 실행 전에 코드에 고정돼 있다. 체결은 판단 다음 봉 시가(미끄러짐·수수료 포함).
안정 조건: 전일 종가가 50일선 위이고 60일 수익률이 QQQ 보다 강한 종목만.
1번(단타) 조건: 첫 15분 거래량 순, 15분 시가범위 돌파 또는 VWAP 눌림 후 회복, 지수(QQQ)가 VWAP 위.
실제 장부와 매매일지는 건드리지 않는다.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import execute_order  # noqa: E402
import fees  # noqa: E402
import intraday  # noqa: E402
import modes  # noqa: E402
import trade_journal  # noqa: E402
from common import DATA, save_json  # noqa: E402
from safety import NYSE_EARLY_CLOSE  # noqa: E402

CAPITAL = 1000.0
MAX_WEIGHT = 0.15          # 종목 상한
RISK_PCT = 0.005           # 손절 때 자산의 0.5% 이내
MIN_STOP, MAX_STOP, RR = 0.006, 0.05, 1.7
MAX_ASKS, REVIEW_EVERY = 3, 6       # 매수 심사 최대 3번, 보유 점검 30분마다
MODEL = "sonnet"
FORCE_AT = "11:30"                  # 연습 모드(--practice): 이때까지 못 샀으면 반드시 한 번 산다
SANDBOX = Path.home() / "Library" / "Caches" / "qta-blind"


def close_hhmm(day: str) -> tuple[str, str]:
    """(마지막 신규 매수 시각, 강제 청산 봉). 조기마감일은 13:00 에 끝난다 (미리 알 수 있는 달력 정보)."""
    early = day in NYSE_EARLY_CLOSE.get(int(day[:4]), set())
    return ("12:00", "12:50") if early else ("15:00", "15:50")


def upto(day_bars: pd.DataFrame, i: int) -> pd.DataFrame:
    """i 번째 봉까지(끝난 것만). 미래 봉은 이 함수 밖으로 나가지 않는다."""
    return day_bars.iloc[: i + 1]


def daily_view(daily: pd.DataFrame, bench: pd.DataFrame, day: str) -> dict | None:
    d = daily[daily.index.strftime("%Y-%m-%d") < day]
    b = bench[bench.index.strftime("%Y-%m-%d") < day]
    if len(d) < 200 or len(b) < 61:
        return None
    c = d["close"]
    return {"prev_close": float(c.iloc[-1]), "sma20": float(c.tail(20).mean()), "sma50": float(c.tail(50).mean()),
            "sma200": float(c.tail(200).mean()), "ret60": float(c.iloc[-1] / c.iloc[-61] - 1),
            "qqq_ret60": float(b["close"].iloc[-1] / b["close"].iloc[-61] - 1),
            "atr_pct": float(((d["high"] - d["low"]) / c).tail(14).mean())}


def shortlist(intra: dict, daily: dict, day: str) -> tuple[list[dict], bool]:
    """09:45 시점 후보 5개. 2번 조건을 통과한 종목이 없으면 조건을 풀고 그 사실을 표시한다."""
    rows = []
    for s, bars in intra.items():
        if s == "QQQ" or s not in daily:
            continue
        days = intraday.sessions(bars)
        today = [k for k, (d, _) in enumerate(days) if str(d) == day]
        view = daily_view(daily[s], daily["QQQ"], day)
        if not today or not view or today[0] < 5:
            continue
        k = today[0]
        first = [g["volume"].iloc[:3].sum() for _, g in days[max(0, k - 14):k]]
        g = upto(days[k][1], 2)                                   # 09:30~09:45 만
        rows.append({"symbol": s, "rvol15": round(float(g["volume"].sum() / max(np.mean(first), 1)), 2),
                     "gap": round(float(g["open"].iloc[0] / view["prev_close"] - 1), 4),
                     "move15": round(float(g["close"].iloc[-1] / g["open"].iloc[0] - 1), 4),
                     "above_vwap": bool(g["close"].iloc[-1] > intraday.vwap(g).iloc[-1]),
                     "stable": view["prev_close"] > view["sma50"] and view["ret60"] > view["qqq_ret60"], **view})
    stable = [r for r in rows if r["stable"]]
    pool = stable or rows
    return sorted(pool, key=lambda r: -r["rvol15"])[:5], bool(stable)


def ask(role: str, task: str, payload: dict, runner=subprocess.run, exe: str | None = None,
        model: str = MODEL, timeout: float = 240) -> dict:
    """도구 없는 새 에이전트에게 잘라 낸 숫자만 보여주고 JSON 답을 받는다."""
    import web_control
    SANDBOX.mkdir(parents=True, exist_ok=True)
    prompt = (f"{task}\n자료는 지금 시점까지의 것만 있다. 미래는 모른다. 설명은 짧게 한국어로.\n"
              f"자료: {json.dumps(payload, ensure_ascii=False)}\n답은 JSON 객체 하나만.")
    cmd = [exe or web_control.claude_binary(), "-p", prompt, "--model", model, "--tools", "", "--strict-mcp-config",
           "--append-system-prompt", role]
    try:
        r = runner(cmd, cwd=str(SANDBOX), env=web_control.claude_env(), capture_output=True, text=True, timeout=timeout,
                   stdin=subprocess.DEVNULL)
        m = re.search(r"\{.*\}", r.stdout or "", re.S)
        return json.loads(m.group(0)) if m else {}
    except (subprocess.SubprocessError, OSError, ValueError):
        return {}


def bars_text(g: pd.DataFrame, last: int = 14) -> list[str]:
    v = intraday.vwap(g)
    return [f"{t:%H:%M} O{r.open:.2f} H{r.high:.2f} L{r.low:.2f} C{r.close:.2f} V{int(r.volume)} VWAP{v.loc[t]:.2f}"
            for t, r in g.tail(last).iterrows()]


def trigger(g: pd.DataFrame, q: pd.DataFrame) -> tuple[str, float] | None:
    """(신호 이름, 손절가). 지금 봉이 신호를 냈을 때만."""
    if len(g) < 4 or q["close"].iloc[-1] <= intraday.vwap(q).iloc[-1]:
        return None
    c, o, low, vw = g["close"], g["open"], g["low"], intraday.vwap(g)
    high15, low15 = float(g["high"].iloc[:3].max()), float(g["low"].iloc[:3].min())
    if c.iloc[-1] > high15 and c.iloc[-2] <= high15 and c.iloc[-1] > vw.iloc[-1]:
        return "15분 시가범위 돌파", low15
    if len(g) >= 7 and (c.iloc[-6:-1] > vw.iloc[-6:-1]).sum() >= 3 and low.iloc[-1] <= vw.iloc[-1] * 1.001 \
            and c.iloc[-1] > vw.iloc[-1] and c.iloc[-1] > o.iloc[-1]:
        return "VWAP 눌림 후 회복", float(low.iloc[-2:].min())
    return None


def plan_order(price: float, stop: float) -> dict:
    stop = min(max(stop, price * (1 - MAX_STOP)), price * (1 - MIN_STOP))
    qty = min(CAPITAL * RISK_PCT / (price - stop), CAPITAL * MAX_WEIGHT / price)
    return {"qty": float(int(qty * 100) / 100), "stop": round(stop, 2), "target": round(price + RR * (price - stop), 2)}


def run_day(day: str, intra: dict, daily: dict, agent=ask, practice: bool = False, watch=None) -> dict:
    log: list[str] = []
    say = lambda t, who, text: log.append(f"{t} [{who}] {text}")   # noqa: E731
    last_entry, flatten = close_hhmm(day)
    cands, stable = shortlist(intra, daily, day)
    if not cands:
        return {"day": day, "traded": False, "reason": "후보 자료 없음", "log": log}
    if not stable:
        say("09:45", "코드", "2번 안정 조건(50일선 위·QQQ보다 강함)을 통과한 종목이 없어 조건을 풀었다")
    brief = [{k: (round(v, 4) if isinstance(v, float) else v) for k, v in c.items()} for c in cands]
    pick = agent("너는 포트폴리오 결정자(11)다. 당일 매수·당일 매도할 한 종목을 고른다. 안정성도 함께 본다.",
                 '후보 중 한 종목을 골라라. {"symbol": "...", "reason": "..."}', {"candidates": brief})
    symbol = pick.get("symbol") if pick.get("symbol") in [c["symbol"] for c in cands] else cands[0]["symbol"]
    view = next(c for c in cands if c["symbol"] == symbol)
    say("09:45", "11 선정", f"{symbol}: {pick.get('reason', '응답이 없어 거래량 1위를 선택')}")
    g_all = dict(intraday.sessions(intra[symbol]))[datetime.strptime(day, "%Y-%m-%d").date()]
    q_all = dict(intraday.sessions(intra["QQQ"]))[datetime.strptime(day, "%Y-%m-%d").date()]
    pos, pending, asks, result, forced = None, None, 0, None, False
    for i in range(len(g_all)):
        bar, t = g_all.iloc[i], f"{g_all.index[i]:%H:%M}"
        if watch:                                                # 실시간 화면: 지금까지의 봉·대화·보유만 넘긴다
            watch(symbol, upto(g_all, i), list(log), dict(pos) if pos else None)
        if pending:                                              # 앞 봉에서 정한 주문을 이번 봉 시가에 체결
            if pending["side"] == "BUY":
                px = fees.slipped("BUY", float(bar["open"]))
                plan = plan_order(px, pending["stop"])
                if float(bar["open"]) <= pending["stop"]:
                    say(t, "19 집행", "시가가 이미 손절선 아래라 매수 취소")
                else:
                    pos = {**plan, "entry": px, "time": t, "bars": 0, "fee": fees.fee("BUY", plan["qty"], px),
                           "ts": int(g_all.index[i].timestamp())}
                    say(t, "19 집행", f"매수 {symbol} {pos['qty']}주 @ {px:.2f} · 손절 {pos['stop']} · 목표 {pos['target']}")
            elif pos:
                result = (fees.slipped("SELL", float(bar["open"])), t, pending["why"])
            pending = None
            if result:
                break
        if pos:                                                  # 손절 우선
            if float(bar["low"]) <= pos["stop"]:
                result = (fees.slipped("SELL", min(float(bar["open"]), pos["stop"])), t, "손절")
            elif float(bar["high"]) >= pos["target"]:
                result = (fees.slipped("SELL", max(float(bar["open"]), pos["target"])), t, "목표 도달")
            elif t >= flatten:
                result = (fees.slipped("SELL", float(bar["close"])), t, "당일 마감 청산")
            if result:
                break
            pos["bars"] += 1
        if i < 2:
            continue
        if practice and pos is None and pending is None and t >= FORCE_AT and i < len(g_all) - 2:
            forced = True
            low = float(g_all["low"].iloc[max(0, i - 5):i + 1].min())
            pending = {"side": "BUY", "stop": min(low, float(bar["close"]) * 0.99)}
            say(t, "11 결정", "연습 규칙: 심사를 통과한 시점이 없어 매매 흐름을 보기 위해 매수한다 (실제 운용이라면 사지 않는다)")
            continue
        g, q = upto(g_all, i), upto(q_all, min(i, len(q_all) - 1))
        now = f"{(g_all.index[i] + timedelta(minutes=5)):%H:%M}"          # 이 봉이 끝난 시각
        facts = {"symbol": symbol, "daily": {k: view[k] for k in ("prev_close", "sma20", "sma50", "sma200", "ret60", "qqq_ret60", "atr_pct")},
                 "bars": bars_text(g), "opening_range": [float(g["high"].iloc[:3].max()), float(g["low"].iloc[:3].min())],
                 "qqq": bars_text(q, 6)}
        if pos is None and asks < MAX_ASKS and now <= last_entry:
            found = trigger(g, q)
            if not found:
                continue
            asks += 1
            plan = plan_order(float(g["close"].iloc[-1]), found[1])
            chart = agent("너는 차트 분석가(02)다.", '이 매수 신호를 평가하라. {"view": "...", "score": 0~10}', {**facts, "signal": found[0], "plan": plan})
            bear = agent("너는 약세 연구원(06)이다. 사지 말아야 할 이유를 찾는다.", '반대 근거를 말하라. {"objection": "...", "severity": 0~10}',
                         {**facts, "signal": found[0], "plan": plan})
            final = agent("너는 포트폴리오 결정자(11)다. 하루 손실을 먼저 지키고, 근거가 약하면 사지 않는다. 왕복 비용은 약 0.3%다.",
                          '지금 살지 정하라. {"action": "BUY" 또는 "WAIT", "reason": "..."}',
                          {**facts, "signal": found[0], "plan": plan, "chart_02": chart, "bear_06": bear})
            say(now, "02 차트", f"{found[0]} · {chart.get('view', '응답 없음')} (점수 {chart.get('score', '-')})")
            say(now, "06 반대", f"{bear.get('objection', '응답 없음')} (강도 {bear.get('severity', '-')})")
            say(now, "11 결정", f"{final.get('action', 'WAIT')} · {final.get('reason', '응답 없음: 사지 않음')}")
            if final.get("action") == "BUY" and plan["qty"] > 0:
                say(now, "18 리스크", f"손절 때 손실 약 ${plan['qty'] * (float(g['close'].iloc[-1]) - plan['stop']):.2f} (자산의 0.5% 이내) 승인")
                pending = {"side": "BUY", "stop": found[1]}
        elif pos and pos["bars"] and pos["bars"] % REVIEW_EVERY == 0:
            r = agent("너는 보유 종목 감시원(21)이다. 당일 안에 정리해야 한다.",
                      '{"action": "HOLD" 또는 "SELL", "new_stop": 숫자(올릴 때만, 아니면 null), "reason": "..."}',
                      {**facts, "position": {k: pos[k] for k in ("entry", "qty", "stop", "target")}, "now": now})
            say(now, "21 감시", f"{r.get('action', 'HOLD')} · {r.get('reason', '응답 없음: 유지')}")
            if r.get("action") == "SELL":
                pending = {"side": "SELL", "why": "감시원 청산 의견"}
            elif isinstance(r.get("new_stop"), (int, float)) and pos["stop"] < r["new_stop"] < float(g["close"].iloc[-1]):
                pos["stop"] = round(float(r["new_stop"]), 2)          # 손절은 올리는 것만 허용
                say(now, "18 리스크", f"손절을 {pos['stop']} 로 올림")
    out = {"day": day, "symbol": symbol, "stable_filter": stable, "candidates": brief, "asks": asks, "log": log,
           "traded": pos is not None, "forced": forced, "day_open": float(g_all["open"].iloc[0]), "day_close": float(g_all["close"].iloc[-1])}
    if pos:
        px, t, why = result or (fees.slipped("SELL", float(g_all["close"].iloc[-1])), f"{g_all.index[-1]:%H:%M}", "마지막 봉 청산")
        fee = pos["fee"] + fees.fee("SELL", pos["qty"], px)
        pnl = (px - pos["entry"]) * pos["qty"] - fee
        log.append(f"{t} [19 집행] 매도 {symbol} {pos['qty']}주 @ {px:.2f} ({why}) · 손익 ${pnl:+.2f} (수수료 ${fee:.2f} 포함)")
        sell_bar = g_all.index[[f"{x:%H:%M}" for x in g_all.index].index(t)]
        out.update(buy_ts=pos["ts"], sell_ts=int(sell_bar.timestamp()), stop=pos["stop"], target=pos["target"], buy_time=pos["time"], buy=pos["entry"], sell_time=t, sell=px, why=why, qty=pos["qty"], pnl=round(pnl, 2), fee=round(fee, 2),
                   account_return=pnl / CAPITAL, trade_return=pnl / (pos["entry"] * pos["qty"]))
    return out


def report(r: dict) -> str:
    lines = [f"# 블라인드 모의투자 {r['day']} (뉴욕) · 한 종목 · 당일 매매 · 1번+2번 혼합", ""]
    if r.get("traded"):
        lines += [f"- 종목 {r['symbol']} · 매수 {r['buy_time']} @ {r['buy']:.2f} → 매도 {r['sell_time']} @ {r['sell']:.2f} ({r['why']})",
                  f"- 수량 {r['qty']} · 손익 ${r['pnl']:+.2f} · 투입금 대비 {r['trade_return']:+.2%} · 계좌($1000) 대비 {r['account_return']:+.2%}"]
    else:
        lines += [f"- 매수하지 않음 ({r.get('reason') or '조건과 심사를 통과한 시점이 없었음'}) · 종목 {r.get('symbol', '-')}"]
    if "day_open" in r:
        lines.append(f"- 참고(끝나고 확인): {r['symbol']} 시가 {r['day_open']:.2f} → 종가 {r['day_close']:.2f} ({r['day_close'] / r['day_open'] - 1:+.2%})")
    lines += ["", "## 시간순 기록"] + [f"- {x}" for x in r["log"]]
    return "\n".join(lines) + "\n"


def random_day(days: list[str], pick=None) -> str:
    """내용을 보지 않고 날짜만 무작위로 고른다. 이미 요약을 본 최근 3일, 조기마감일, 지표가 모자란 앞부분은 뺀다."""
    ok = [d for d in days[15:-3] if d not in NYSE_EARLY_CLOSE.get(int(d[:4]), set())]
    return (pick or random.SystemRandom().choice)(ok)


def _row(ts, x) -> list:
    return [int(ts), float(x["open"]), float(x["high"]), float(x["low"]), float(x["close"]), float(x["volume"])]


def _say(line: str) -> None:
    import log_step
    m = re.match(r"(?:[-•]\s*)?(\d\d:\d\d) \[(\d\d)[^\]]*\] (.*)", line)
    if m:
        who, extra = ("04", "감시: ") if m.group(2) == "21" else (m.group(2), "")   # 감시원(21)은 04 이름으로 말한다
        import run_state
        run_state.agent(who, "RUNNING")
        log_step.say(who, f"[{m.group(1)}] {extra}{m.group(3)}")


class Screen:
    """사이트의 '과거 재현' 화면. 가상 장부·차트·대화·매매일지를 쓰며 실제 장부는 건드리지 않는다."""

    def __init__(self, day: str, daily: dict, delay: float = 0.0, sleep=time.sleep):
        self.day, self.daily, self.delay, self.sleep = day, daily, delay, sleep
        self.symbol, self.said, self.state, self.bought = None, 0, None, False
        self.flag_extra: dict = {}

    def prepare(self) -> None:
        """대화방과 가상 장부를 비운다. 종목이 정해지기 전(회의 중)에 한 번 부른다."""
        import common
        import log_step
        import replay
        import run_state
        run_state.start("replay", modes.MODE, None, [], market_time=f"{self.day} 뉴욕 장 시작 전")
        replay.archive_live(DATA / "replay" / "live_before")
        replay.reset_sim(self.day, CAPITAL)
        self.state = common.default_state(CAPITAL)
        log_step.save_json(log_step.CHAT, [])
        with log_step.debate_lock(log_step.DEBATE):      # 진행 중 표시("생각하는 중")가 남지 않게 단계 기록을 비운다
            log_step.save_json(log_step.DEBATE, {})
        save_json(DATA / "executions.json", {"executed": False, "results": []})

    def open(self, symbol: str) -> None:
        import ta_engine
        if self.state is None:
            self.prepare()
        self.symbol = symbol
        import run_state
        run_state.update(stage=f"{symbol} 재생 준비")
        d = self.daily[symbol]
        self.prior = d[d.index.strftime("%Y-%m-%d") < self.day]
        save_json(DATA / "ta" / f"{symbol}.json", ta_engine.analyze(self.prior, None, None, mode="scalp", symbol=symbol))

    def frame(self, bars, log: list[str], at: str) -> None:
        import common
        import log_step
        import replay
        sym = self.symbol
        rows = [_row(i.timestamp(), x) for i, x in bars.iterrows()]
        d1 = [_row(pd.Timestamp(i).timestamp() + 12 * 3600, x) for i, x in self.prior.tail(260).iterrows()]
        d1.append([int(pd.Timestamp(self.day).timestamp()) + 12 * 3600, rows[0][1], max(r[2] for r in rows),
                   min(r[3] for r in rows), rows[-1][4], sum(r[5] for r in rows)])
        last = rows[-1][4]
        save_json(DATA / "toss" / f"{sym}.json", {"symbol": sym, "asof": f"{self.day}T{at}:00", "m1": rows, "d1": d1,
                                                  "pages": {}, "cursor": {}})
        save_json(DATA / "toss" / f"{sym}.quote.json", {"price": {"last": last, "ts": f"{self.day}T{at}:00-05:00"}, "trades": []})
        save_json(replay.FLAG, {"cutoff_kst": f"{self.day} 연습", "ts": rows[-1][0], "ny_day": self.day, "symbol": sym,
                                "sim_time": f"{self.day} (뉴욕 {at}) {sym}", **self.flag_extra})
        for line in log[self.said:]:
            _say(line)
        self.said = len(log)
        self.state["last_prices"][sym] = last
        common.save_state(self.state, replay.SIM)
        import run_state
        run_state.update(stage=f"{sym} {at} 재생 중", market_time=f"{self.day} 뉴욕 {at}")
        log_step.stage(f"{self.day} {at} 재생 중 · 평가자산 ${common.equity(self.state, self.state['last_prices']):,.2f}")

    def fill(self, side: str, qty: float, px: float, ts: int, stop: float, target: float, reason: str) -> None:
        import common
        import replay
        order = {"ticker": self.symbol, "side": side, "qty": qty, "limit_price": px, "stop_loss": stop, "target": target, "reason": reason}
        res = execute_order.paper_fill(self.state, order, modes.MODE)
        replay._journal_fill(self.state, order, res, datetime.fromtimestamp(ts, replay.KST), modes.MODE)
        done = json.loads((DATA / "executions.json").read_text()).get("results", [])
        save_json(DATA / "executions.json", {"executed": True, "mode": "PAPER", "invest_mode": modes.MODE,
                                             "results": done + [{"ticker": self.symbol, "side": side, "ts": ts, **res}]})
        common.save_state(self.state, replay.SIM)

    def watch(self, symbol: str, bars, log: list[str], pos: dict | None) -> None:
        """run_day 가 봉마다 부른다."""
        if self.symbol is None:
            self.open(symbol)
        if pos and not self.bought:
            self.bought = True
            self.fill("BUY", pos["qty"], pos["entry"], pos["ts"], pos["stop"], pos["target"], "매수")
        elif pos:
            self.state["positions"][symbol]["stop_loss"] = pos["stop"]
        self.frame(bars, log, f"{bars.index[-1]:%H:%M}")
        if self.delay:
            self.sleep(self.delay)

    def finish(self, r: dict, intra: dict) -> None:
        import common
        import log_step
        import replay
        if self.symbol is None:
            self.open(r["symbol"])
        bars = dict(intraday.sessions(intra[r["symbol"]]))[datetime.strptime(self.day, "%Y-%m-%d").date()]
        if r.get("traded"):
            if not self.bought:
                self.bought = True
                self.fill("BUY", r["qty"], r["buy"], r["buy_ts"], r["stop"], r["target"], "연습 매수" if r.get("forced") else "심사 통과")
            self.fill("SELL", r["qty"], r["sell"], r["sell_ts"], r["stop"], r["target"], r["why"])
        self.frame(bars, r["log"], "16:00" if len(bars) > 60 else "13:00")
        equity = round(common.equity(self.state, self.state["last_prices"]), 2)
        self.state["history"] = [{"date": (datetime.strptime(self.day, "%Y-%m-%d") - timedelta(days=1)).date().isoformat(),
                                  "equity": CAPITAL}, {"date": self.day, "equity": equity}]
        common.save_state(self.state, replay.SIM)
        import run_state
        run_state.finish("completed")
        log_step.stage(f"{self.day} 매매 재생 완료 · 평가자산 ${equity:,.2f}")


def publish(r: dict, intra: dict, daily: dict) -> None:
    """끝난 결과를 한 번에 사이트에 올린다."""
    Screen(r["day"], daily).finish(r, intra)


def send(r: dict) -> str:
    """주인님께 보고서와 매매일지 엑셀을 보낸다."""
    import common
    import letter
    import replay
    import send_telegram as st
    common.load_env()
    day = r["day"]
    state = common.load_state(replay.SIM)
    head = ["[과거 시점 연습 매매 · 가상 자금]", f"무작위로 고른 {day} (뉴욕) · 종목 {r['symbol']} · 1번+2번 혼합"]
    if r.get("forced"):
        head.append("※ 심사에서는 사지 않기로 했으나, 매매 흐름을 보기 위한 연습 규칙으로 한 번 샀습니다.")
    text = "\n".join(head) + "\n\n" + letter.build(state, {"regime": "재현", "vix": "-"}, {"mode": modes.MODE, "start_equity": CAPITAL},
                                                    trade_journal.load(day), "연습 매매라 교훈으로 저장하지 않습니다.",
                                                    now=datetime.strptime(day, "%Y-%m-%d"), paper=True)
    n = st.send_telegram(text)
    return f"보고서 {n}개 메시지 · 매매일지 {st.send_journal(state, day)}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("day", help="YYYY-MM-DD 또는 random")
    ap.add_argument("--practice", action="store_true", help="반드시 한 번 매수 (흐름 확인용)")
    ap.add_argument("--publish", action="store_true", help="사이트에 올리기")
    ap.add_argument("--live", action="store_true", help="봉 단위로 사이트에 실시간 재생")
    ap.add_argument("--delay", type=float, default=4.0, help="--live 에서 봉 하나당 기다리는 초")
    ap.add_argument("--countdown", type=int, default=0, help="--live 시작 전 화면을 열어 둘 준비 시간(초)")
    ap.add_argument("--symbol", help="이 종목 하나만 후보로 재현 (예: AMZN)")
    ap.add_argument("--send", action="store_true", help="텔레그램 보고서·매매일지 (--publish 필요)")
    ap.add_argument("--saved", action="store_true", help="다시 매매하지 않고 저장된 결과를 올린다")
    a = ap.parse_args(argv)
    import market_feed
    symbols = sorted({s for s in modes.universe_for()
                      if modes.is_risk_asset(s) and s not in modes.INDEX_ETFS and s not in modes.LEVERAGED and s != "QQQ"})
    if a.symbol:
        sym = a.symbol.upper()
        if sym not in symbols:
            print(f"{sym} 은 재현 가능한 종목 목록에 없습니다.")
            return 1
        symbols = [sym]
    intra = market_feed.download(symbols + ["QQQ"], "5m", "60d")
    daily = market_feed.download(symbols + ["QQQ"], "1d", "2y")
    day = random_day([str(d) for d, _ in intraday.sessions(intra["QQQ"])]) if a.day == "random" else a.day
    import worklog
    screen = Screen(day, daily, delay=a.delay) if a.live and not a.saved else None
    if screen:
        import log_step
        for left in range(a.countdown, 0, -10):
            worklog.add(f"모의투자 재생이 {left}초 뒤 시작됩니다. 사이트를 열어 두세요")
            log_step.stage(f"모의투자 재생 {left}초 전")
            time.sleep(min(10, left))
        worklog.add(f"{day} 모의투자 실시간 재생 시작")
    try:
        result = json.loads((DATA / "replay_blind" / f"{day}.json").read_text()) if a.saved else \
            run_day(day, intra, daily, practice=a.practice, watch=screen.watch if screen else None)
    except BaseException as e:               # 중단·오류가 나도 '실행 중' 표시가 남지 않게 한다
        import run_state
        run_state.finish("cancelled" if isinstance(e, KeyboardInterrupt) else "failed", error=f"{type(e).__name__}: {e}")
        raise
    folder = DATA / "replay_blind"
    folder.mkdir(parents=True, exist_ok=True)
    save_json(folder / f"{day}.json", result)
    text = report(result)
    (folder / f"{day}.md").write_text(text, encoding="utf-8")
    print(text)
    if (a.publish or screen) and result.get("symbol"):
        if screen:
            screen.finish(result, intra)
            worklog.add(f"{day} {result['symbol']} 모의투자 재생 완료", "done")
        else:
            publish(result, intra, daily)
        print("사이트에 올렸습니다.")
        if a.send:
            print(send(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
