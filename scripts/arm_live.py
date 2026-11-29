"""오늘의 실전 자동 집행을 '무장(arm)' 한다. 사용자가 금액과 모드를 확인하고 승인한 뒤에만 실행한다.

  python scripts/arm_live.py --mode beast --confirm "ARM beast 300"
  python scripts/arm_live.py --disarm

조건: PAPER_TRADING=False, .env 에 LIVE_AUTONOMOUS=True, LIVE_MAX_CAPITAL_USD > 0.
--confirm 문구는 "ARM <모드> <투입금 정수>" 와 정확히 같아야 한다 (돈 액수를 눈으로 확인하게 하는 장치).
무장은 당일 17:00(뉴욕) 에 자동 만료되고, 모드가 바뀌면 무효가 된다.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import modes  # noqa: E402
from common import is_paper, load_env  # noqa: E402
from safety import LiveLimits, arm, disarm, notify  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode")
    ap.add_argument("--confirm")
    ap.add_argument("--disarm", action="store_true")
    a = ap.parse_args(argv)
    load_env()
    if a.disarm:
        disarm()
        print("무장을 해제했습니다. 자동 집행이 꺼졌습니다.")
        notify("🔒 [실전 자동 집행] 무장 해제")
        return 0
    mode = modes.normalize(a.mode) if a.mode else modes.get_mode()
    if not mode:
        print("알 수 없는 모드입니다.")
        return 2
    if is_paper():
        print("PAPER_TRADING=True 입니다. 모의투자에는 무장이 필요 없습니다.")
        return 2
    import os
    if os.getenv("LIVE_AUTONOMOUS", "").strip().lower() not in ("true", "1", "yes"):
        print("자동 집행이 꺼져 있습니다. 쓰려면 .env 에 LIVE_AUTONOMOUS=True 를 직접 넣으세요.")
        return 2
    lim = LiveLimits.from_env(mode)
    if lim.capital <= 0:
        print("LIVE_MAX_CAPITAL_USD 가 없습니다. 잃어도 되는 금액으로 먼저 설정하세요.")
        return 2
    c = modes.MODES[mode]
    expected = f"ARM {mode} {int(lim.capital)}"
    if a.confirm != expected:
        print(f"{c['ko']}로 오늘 실전 자동 집행을 시작합니다.")
        print(f"- 투입금 상한 ${lim.capital:,.0f} (이 모드 배분 {modes.alloc(mode) * 100:.0f}%, 종목당 {c['max_single_weight'] * 100:.0f}%)")
        print(f"- 주문당 ${lim.max_order_usd:,.0f}, 하루 {lim.max_orders_per_day}건, 하루 손실 -{lim.daily_loss_pct:g}% 넘으면 신규 매수 차단")
        print(f'동의하면 다음 문구로 다시 실행: --confirm "{expected}"')
        return 3
    rec = arm(mode, lim.capital)
    print(f"무장 완료: {rec['mode']} / 투입금 ${rec['capital']:,.0f} / {rec['expires_at']} 까지")
    notify(f"🔓 [실전 자동 집행] {c['ko']} 무장 — 투입금 ${lim.capital:,.0f}, 오늘 장 마감까지. 중지: 텔레그램 /pause 또는 /panic_sell")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
