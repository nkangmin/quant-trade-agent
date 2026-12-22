"""대시보드에서 보고 있는 종목의 토스 실시간 데이터 수집기 (읽기 전용 시세만; 주문 불가).

  python scripts/live_feed.py            반복 실행
  python scripts/live_feed.py --once AAPL

산출물: data/toss/<SYM>.json (1분봉 + 일봉), data/toss/<SYM>.quote.json (현재가 + 최근 체결), data/orderbook/<SYM>.json, data/microstructure/<SYM>.json
토스 /api/v1/candles 는 1m, 1d 만 제공한다. 다른 봉 단위는 대시보드가 합쳐서 만든다.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import market_feed  # noqa: E402
import microstructure  # noqa: E402
import run_state  # noqa: E402
from common import DATA, load_env, load_json, save_json  # noqa: E402

TOSS_DIR = DATA / "toss"
FOCUS = DATA / "focus.json"
SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,5}$")
WATCH_TTL = 600          # 마지막 클릭 후 이 시간 동안 갱신
MAX_WATCHED = 3          # 관리자 2명이 서로 다른 종목을 봐도 갱신되게
KEEP = {"m1": 6000, "d1": 2000}
TARGET_PAGES = {"m1": 25, "d1": 8}   # 처음 채울 과거 분량 (페이지당 200봉)
INTERVAL = {"m1": "1m", "d1": "1d"}


def replaying() -> bool:
    return run_state.replay_running(DATA)


def failure_reason(error: str) -> str | None:
    """수집 오류 → 화면에 보일 사유(원문은 싣지 않는다). 잠깐 쉬면 되는 429 는 None."""
    if "HTTP 429" in error:
        return None
    if "HTTP 403" in error:
        return "토스 API 접근 거부(HTTP 403): 토스증권 Open API 의 '허용 IP'에 이 PC의 공인 IP를 등록해야 합니다."
    if "HTTP 401" in error:
        return "토스 API 인증 실패(HTTP 401): API 키를 확인하세요."
    return "토스 시세 서버에서 데이터를 받지 못했습니다."


def write_status(reason: str | None) -> None:
    save_json(DATA / "live_status.json", {"ok": reason is None, "reason": reason, "at": time.time()})


def watched_symbols(focus_path: Path | None = None, state_path: Path | None = None, now: float | None = None) -> list[str]:
    """최근 클릭한 종목(최대 3개). 없으면 첫 번째 보유 종목."""
    now = now or time.time()
    f = load_json(focus_path or FOCUS, {}) or {}
    recent = {s: t for s, t in (f.get("recent") or {}).items() if isinstance(t, (int, float)) and now - t < WATCH_TTL}
    syms = sorted(recent, key=lambda s: -recent[s])
    if isinstance(f.get("symbol"), str) and f["symbol"] not in syms:
        syms.insert(0, f["symbol"])
    if not syms:
        st = load_json(state_path or (DATA / "portfolio_state.json"), {}) or {}
        syms = list((st.get("positions") or {}).keys())[:1]
    st = load_json(state_path or (DATA / "portfolio_state.json"), {}) or {}
    held = [s for s in (st.get("positions") or {}) if s not in syms]
    return [s for s in syms[:MAX_WATCHED] + held[:5] if SYMBOL_RE.match(s)]          # 보유 종목은 항상 감시


def parse_candles(rows) -> list[list]:
    out = []
    for r in rows or []:
        try:
            t = int(datetime.fromisoformat(r["timestamp"]).timestamp())
            out.append([t] + [float(r[k]) for k in ("openPrice", "highPrice", "lowPrice", "closePrice", "volume")])
        except (KeyError, TypeError, ValueError):
            continue
    return out


def merge(old: list, new: list, keep: int, daily: bool = False) -> list:
    """같은 시각(일봉은 같은 날짜)의 봉은 새 값으로 덮어쓴다(진행 중인 봉)."""
    key = (lambda r: int(r[0]) // 86400) if daily else (lambda r: r[0])
    by_t = {key(r): r for r in sorted(old)}
    by_t.update({key(r): r for r in sorted(new)})
    return [by_t[t] for t in sorted(by_t)][-keep:]


def update_symbol(client, symbol: str, toss_dir: Path | None = None) -> dict:
    """한 번 호출에: 최신 1분봉, (오래됐으면) 최신 일봉, 과거 분량 1페이지 채우기."""
    d = toss_dir or TOSS_DIR
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{symbol}.json"
    j = load_json(path, None) or {"symbol": symbol, "m1": [], "d1": [], "cursor": {}, "pages": {}, "d1_at": 0}

    def page(key, before=None, check_gap=False):
        params = {"symbol": symbol, "interval": INTERVAL[key], "count": 200}
        if before:
            params["before"] = before
        r = client.request("GET", "/api/v1/candles", params=params)
        rows = parse_candles(r.get("candles"))
        if check_gap and j[key] and rows and min(x[0] for x in rows) > j[key][-1][0]:
            j["pages"][key] = 0      # 오래 꺼져 있었으면 빈 구간이 생기므로 과거를 다시 채운다
        j[key] = merge(j[key], rows, KEEP[key], daily=key == "d1")
        return r.get("nextBefore")

    def latest(key):
        cur = page(key, check_gap=True)
        if not j["pages"].get(key):
            j["pages"][key], j["cursor"][key] = 1, cur

    latest("m1")
    if time.time() - j.get("d1_at", 0) > 60:
        latest("d1")
        j["d1_at"] = time.time()
    for key in ("d1", "m1"):          # 과거 채우기는 한 번에 한 페이지만
        if j["pages"].get(key, 0) < TARGET_PAGES[key] and j["cursor"].get(key):
            j["cursor"][key] = page(key, j["cursor"][key])
            j["pages"][key] += 1
            break
    j["asof"] = datetime.now().isoformat(timespec="seconds")
    save_json(path, j)
    return j


def update_quote(client, symbol: str, toss_dir: Path | None = None) -> None:
    """호가·현재가·최근 체결. 가장 자주 부르므로 작은 파일(data/toss/<SYM>.quote.json)에 따로 쓴다."""
    d = toss_dir or TOSS_DIR
    d.mkdir(parents=True, exist_ok=True)
    q = {}
    px = client.request("GET", "/api/v1/prices", params={"symbols": symbol})
    if px:
        q["price"] = {"last": float(px[0]["lastPrice"]), "ts": px[0].get("timestamp")}
    trades = []
    for t in (client.request("GET", "/api/v1/trades", params={"symbol": symbol, "count": 30}) or [])[:30]:
        try:
            trades.append({"price": float(t["price"]), "volume": float(t["volume"]), "ts": str(t["timestamp"])})
        except (KeyError, TypeError, ValueError):
            continue
    q["trades"] = trades
    q["asof"] = datetime.now().isoformat(timespec="seconds")
    save_json(d / f"{symbol}.quote.json", q)


def cycle(client, symbols: list[str], candles: bool = True, sleep=time.sleep) -> str | None:
    """돌려주는 값: 실패 사유(정상이면 None)."""
    reason = None
    for s in symbols:
        res = market_feed.refresh_orderbook(client, [s]).get(s, "")
        if res.startswith("fail:"):
            reason = failure_reason(res)
        try:
            update_quote(client, s)
            if candles:
                update_symbol(client, s)
        except Exception as e:  # noqa: BLE001
            reason = failure_reason(str(e)) or reason
            if getattr(e, "status", None) == 429:   # 다른 수집기와 겹쳐 한도를 넘으면 잠시 쉰다
                sleep(2)
            else:
                print(f"{s} 시세 오류: {str(e)[:120]}", flush=True)
        microstructure.update(s, DATA)
    return reason


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", metavar="SYMBOL")
    a = ap.parse_args(argv)
    load_env()
    from toss_api_client import TossClient
    # 토스 시세 한도(초당 15회)보다 충분히 낮게: 호출 간 0.25초 = 초당 최대 4회
    try:
        client = TossClient(cooldown=0.25)
    except Exception:  # noqa: BLE001
        write_status("토스 API 키가 설정되지 않았습니다.")
        raise
    if a.once:
        cycle(client, [a.once.upper()])
        return 0
    last_candles, last_others = {}, 0.0
    while True:
        if replaying():                        # 과거 재현 화면이 떠 있으면 같은 차트 파일을 덮어쓰지 않는다
            time.sleep(2)
            continue
        try:
            syms = watched_symbols()
            for i, sym in enumerate(syms):
                if i and time.time() - last_others < 6:      # 지금 보는 종목은 약 1초, 나머지는 6초 간격
                    break
                due = time.time() - last_candles.get(sym, 0) >= 3
                if due:
                    last_candles[sym] = time.time()
                reason = cycle(client, [sym], candles=due)
                if not i:
                    write_status(reason)
                    if reason:                  # 막혀 있으면 천천히 다시 시도한다(풀리면 재시작 없이 복구)
                        time.sleep(10)
                        break
            if time.time() - last_others >= 6:
                last_others = time.time()
        except Exception as e:  # noqa: BLE001
            print("수집 오류:", str(e)[:120], flush=True)
        time.sleep(0.4)


if __name__ == "__main__":
    raise SystemExit(main())
