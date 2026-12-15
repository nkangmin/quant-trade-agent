"""장 시작(뉴욕 09:30)부터 5분만 모의로 재현한다. 1분봉으로 차트·장부를 갱신하고 호가창은 봉 기반 '추정'으로 채운다.
실제 과거 호가는 수집되지 않았으므로 화면에 추정임을 표시한다. 모의 장부(가상)만 쓰며 실전 주문은 없다."""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA, save_json  # noqa: E402

NOTE = "추정 호가: 실제 과거 호가는 없어 1분봉(종가·고저·거래량)으로 만든 예시입니다. 실제 체결 근거가 아닙니다."


def estimate_book(bar, levels: int = 10) -> dict:
    """봉 하나로 만든 호가 추정. 스프레드는 봉 범위의 일부(최소 1틱), 잔량은 바깥으로 갈수록 늘고 총량은 봉 거래량 비례."""
    last, rng, vol = float(bar["close"]), float(bar["high"] - bar["low"]), float(bar["volume"])
    tick = 0.01
    spread = max(tick, round(rng * 0.05 / tick) * tick)
    bid0, ask0 = round(last - spread / 2, 2), round(last + spread / 2, 2)
    base = max(1.0, vol / (levels * 12))
    asks = [{"price": round(ask0 + i * tick, 2), "volume": round(base * (1 + 0.15 * i))} for i in range(levels)]
    bids = [{"price": round(bid0 - i * tick, 2), "volume": round(base * (1 + 0.15 * i))} for i in range(levels)]
    return {"asks": asks, "bids": bids, "spread": round(ask0 - bid0, 2), "estimated": True, "note": NOTE}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("day")
    ap.add_argument("--symbol", default="AMZN")
    ap.add_argument("--delay", type=float, default=60.0, help="1분봉 하나를 보여주는 초 (5분이면 60)")
    ap.add_argument("--send", action="store_true", help="끝나면 상세 보고(글+엑셀)를 텔레그램으로 보낸다")
    a = ap.parse_args(argv)
    import market_feed
    import blind_replay as br
    sym = a.symbol.upper()
    intra = market_feed.download([sym], "1m", "7d")[sym]
    daily = market_feed.download([sym], "1d", "2y")
    idx = intra.index.tz_convert("America/New_York")
    intra = intra.copy(); intra.index = idx
    day = intra[intra.index.strftime("%Y-%m-%d") == a.day]
    day = day[(day.index.strftime("%H:%M") >= "09:30") & (day.index.strftime("%H:%M") < "09:35")]
    if len(day) < 5:
        print(f"{a.day} {sym} 09:30~09:35 1분봉 {len(day)}개뿐이라 재현할 수 없습니다.")
        return 1
    scr = br.Screen(a.day, daily, a.delay)
    scr.open(sym)
    try:
        return _run(a, scr, day, sym)
    except BaseException as e:
        import run_state
        run_state.finish("cancelled" if isinstance(e, KeyboardInterrupt) else "failed", error=f"{type(e).__name__}: {e}")
        raise


def _run(a, scr, day, sym) -> int:
    log: list[str] = []
    fills: list[dict] = []
    for k in range(1, 6):
        bars = day.iloc[:k]
        bar = bars.iloc[-1]
        at = f"{bars.index[-1]:%H:%M}"
        if k == 2:
            import open5_report as rep
            px = float(bar["close"]); stop = round(px * (1 - rep.STOP_PCT), 2); target = round(px * (1 + rep.TARGET_PCT), 2)
            qty = round(rep.ALLOC * scr.state["cash_usd"] / px, 2)
            scr.order = {"ticker": sym, "side": "BUY", "qty": qty, "limit_price": px, "stop_loss": stop, "target": target}
            scr.risk = rep.risk_check(sym, scr.order, 1000.0, scr.state)       # 18: 승인돼야만 19 가 체결한다
            if scr.risk.get("verdict") == "APPROVED":
                scr.fill("BUY", qty, px, int(bars.index[-1].timestamp()), stop, target, "연습 매수(5분 흐름 확인용, 전략 성과 아님)")
                scr.bought = True; scr.qty, scr.px = qty, px
                fills.append({"at": at, "side": "BUY", "qty": qty, "px": px, "stop": stop, "target": target, "note": "연습 매수(둘째 봉 규칙, 18 승인)"})
                log.append(f"- {at} [18 검증] APPROVED")
                log.append(f"- {at} [19 집행] 연습 매수 {sym} {qty}주 @ {px:.2f} · 손절 {stop} · 목표 {target}")
            else:
                log.append(f"- {at} [18 검증] VETO — 주문하지 않음: " + " / ".join(scr.risk.get("violations", []))[:120])
        if k == 5 and getattr(scr, "bought", False):
            px = float(bar["close"])
            scr.fill("SELL", scr.qty, px, int(bars.index[-1].timestamp()), 0, 0, "5분 종료 정리")
            log.append(f"- {at} [19 집행] 매도 {sym} {scr.qty}주 @ {px:.2f} (5분 종료)")
            fills.append({"at": at, "side": "SELL", "qty": scr.qty, "px": px, "stop": 0, "target": 0, "note": "5분 종료 정리"})
        scr.frame(day.iloc[:k], log, at)
        kst = bars.index[-1].tz_convert(timezone(timedelta(hours=9)))
        book = estimate_book(bar)
        book.update({"symbol": sym, "ts": kst.isoformat()})
        save_json(DATA / "orderbook" / f"{sym}.json", book)
        q = DATA / "toss" / f"{sym}.quote.json"
        import json
        qd = json.loads(q.read_text())
        qd["trades"] = [{"ts": f"{x.tz_convert(timezone(timedelta(hours=9))):%Y-%m-%dT%H:%M:%S}", "price": float(r["close"]), "volume": float(r["volume"])}
                        for x, r in list(day.iloc[:k].iterrows())[::-1]]
        save_json(q, qd)
        print(f"{at} 종가 {bar['close']:.2f} 거래량 {bar['volume']:.0f}", flush=True)
        import time
        time.sleep(a.delay)
    import run_state
    run_state.finish("completed")
    if a.send:
        import open5_report
        ind = open5_report.analyze(day)
        risk = getattr(scr, "risk", None) or {"verdict": "UNKNOWN", "violations": ["검증 기록 없음"]}
        res = open5_report.send(a.day, sym, fills, ind, risk, DATA / "journal")
        print("텔레그램 발송:", res, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
