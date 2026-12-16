"""보유 종목 점검표(≤900자): 보유일, 손절·목표까지 거리, 모드별 청산 신호. 11번(할당자)이 SELL 제안의 근거로 읽는다.

청산 신호: 목표가 도달 / 모드 최대 보유일 초과 / 손절가 3% 이내 / 손절가 없음(비정상)
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import modes  # noqa: E402
import risk_policy  # noqa: E402
from common import load_json, load_state, DATA  # noqa: E402


def review(state: dict, prices: dict, today: date | None = None) -> list[str]:
    today = today or date.today()
    out = []
    for t, p in (state.get("positions") or {}).items():
        if t in modes.SAFE_ASSETS:
            continue
        px = float(prices.get(t) or (state.get("last_prices") or {}).get(t) or p["avg_price"])
        avg = float(p["avg_price"])
        m = modes.position_mode(p)
        mc = modes.MODES[m]
        try:
            days = (today - date.fromisoformat(p["opened"])).days
        except (KeyError, ValueError, TypeError):
            days = None
        flags = []
        sl, tg = p.get("stop_loss"), p.get("target")
        if tg and px >= float(tg):
            flags.append("목표 도달→매도 검토")
        limit = mc["max_hold_days"]               # 0 = 당일, None = 무제한
        if limit is not None and days is not None and days > limit:
            flags.append(f"보유 {limit}일 초과→정리" if limit else "당일 보유 원칙 초과→정리")
        if sl and px <= float(sl) * 1.03:
            flags.append("손절 3% 이내")
        if not sl:
            flags.append("손절가 없음!")
        line = f"{t}[{mc['ko']}] {p['qty']:g}주 평단{avg:.2f} 현재{px:.2f}({(px / avg - 1) * 100:+.1f}%)"
        if days is not None:
            line += f" {days}일째"
        if sl:
            line += f" 손절{float(sl):.2f}"
        if tg:
            line += f" 목표{float(tg):.2f}"
        out.append(line + (" ⚑" + ",".join(flags) if flags else ""))
    return out


def budget_line(state: dict, prices: dict) -> str:
    b = risk_policy.budget(state, prices)
    return (f"오늘 {b['day_return']:+.2%} (목표 +{b['target']:.0%}, 손실 한도 -{b['limit']:.0%}) · 남은 손실 예산 ${b['left']:,.2f}\n"
            f"새 매수 수량 상한 = ${b['left']:,.2f} ÷ (진입가 - 손절가 + 진입가×{risk_policy.ROUND_TRIP_COST:.1%})")


def main() -> int:
    meta = load_json(DATA / "market_meta.json", {}) or {}
    state = load_state()
    lines = review(state, meta.get("prices") or {})
    print("\n".join(lines)[:900] if lines else "보유 종목 없음(방어자산 제외)")
    print(budget_line(state, meta.get("prices") or {}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
