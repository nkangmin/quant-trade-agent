"""거래 기억: 끝난 거래의 결과를 종목별 한 줄로 요약해 다음 판단 때 보여준다 (TradingAgents·FinMem 의 기억 방식에서 착안).

글을 에이전트에게 쓰게 하지 않고 매매일지에서 코드가 만든다. 후보 종목의 줄만 붙으므로 토큰이 거의 늘지 않는다.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trade_journal  # noqa: E402

BOOK = "모의"          # 과거 재생·연습 거래는 기억하지 않는다


def history(symbol: str, rows: list[dict] | None = None) -> list[dict]:
    if rows is None:
        rows = [r for d in trade_journal.dates() for r in trade_journal.load(d)]
    return [r for r in rows if r.get("ticker") == symbol and r.get("side") == "SELL" and r.get("realized_pnl") is not None
            and r.get("book", BOOK) == BOOK and r.get("status", "체결") == "체결"]


def line(symbol: str, rows: list[dict] | None = None) -> str:
    done = history(symbol, rows)
    if not done:
        return ""
    pnl = [float(r["realized_pnl"]) for r in done]
    why = str(done[-1].get("reason") or "")[:30]
    return f"과거 {len(pnl)}회 청산 {sum(p > 0 for p in pnl)}승, 합계 {sum(pnl):+.2f}$, 직전 {pnl[-1]:+.2f}$({why})"
