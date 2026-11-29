"""Claude 토큰이 3% 미만으로 남았을 때의 하루 마무리 (토큰을 쓰지 않는 코드만으로 처리).

  python scripts/winddown.py        한도를 확인한다. 부족하면 마무리하고 종료코드 10, 여유가 있으면 0.

원칙
- 에이전트의 토론과 매매를 멈춘다. 신규 매수는 없다.
- 단타(야수) 보유분: 왕복 비용을 빼고 손해가 아닐 때만 판다. 손실 중이면 들고 가며 손절선은 계속 지킨다(무손실은 보장할 수 없다).
- 스윙·장기 보유분: 분석(코드)만 하고 매매하지 않는다. 손절과 손실 차단기는 보호 장치라 유지한다.
- 텔레그램 안내와 매매일지를 보내고 그날 투자를 끝낸다. 결제·추가 구매는 하지 않는다.
"""
from __future__ import annotations

import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import modes  # noqa: E402
import risk_policy  # noqa: E402
import usage  # noqa: E402
from common import DATA, load_json  # noqa: E402
from safety import NY, notify  # noqa: E402

EXIT_LOW = 10


def is_short(pos: dict) -> bool:
    return modes.position_mode(pos) == "beast"


def reason(pos: dict, price: float) -> str | None:
    """마무리 중에 팔아도 되는 이유. 손절은 모든 종목, 무손실 정리는 단타만."""
    stop, avg = float(pos.get("stop_loss") or 0), float(pos.get("avg_price") or 0)
    if stop and price <= stop:
        return "손절"
    if is_short(pos) and avg and price >= avg * (1 + risk_policy.ROUND_TRIP_COST):
        return "토큰 한도 마무리: 손실 없는 단타 정리"
    return None


def analysis_lines(state: dict) -> list[str]:
    out = []
    for t, p in (state.get("positions") or {}).items():
        px = float((state.get("last_prices") or {}).get(t) or p["avg_price"])
        stop = float(p.get("stop_loss") or 0)
        ta = load_json(DATA / "ta" / f"{t}.json", {}) or {}
        gap = f"손절선까지 {px / stop - 1:+.1%}" if stop else "손절선 없음"
        how = "손실 중이라 팔지 않고 손절선만 감시" if is_short(p) else "분석만 하고 매매하지 않음"
        out.append(f"▸ {t} {p['qty']:g}주 {px / p['avg_price'] - 1:+.2%} · {gap} · 차트점수 {ta.get('score', '-')} → {how}")
    return out


def message(hit: dict, sold: list[dict], state: dict, now: float) -> str:
    out = ["⏹️ 주인님, Claude 토큰이 3% 미만으로 남아 오늘 투자를 마무리합니다.",
           f"{usage.WINDOW_KO.get(hit['window'], hit['window'])} {hit['utilization']:.0%} 사용 · 충전 예정 {usage.when_kst(hit['resetsAt'])} (한국시간)",
           "에이전트의 토론과 매매를 멈췄습니다. 추가 결제는 하지 않았습니다.", "",
           f"■ 지금 정리한 단타 {len(sold)}건"]
    out += [f"▸ {x['ticker']} @ ${x['price']:,.2f} 손익 {x['pnl']:+.2f}$ ({x['why']})" for x in sold] or ["없습니다"]
    out += ["", "■ 계속 보유 (코드 분석, 토큰 미사용)"] + (analysis_lines(state) or ["없습니다 (전액 현금)"])
    out += ["", "손실 중인 종목은 손해를 보고 팔지 않았습니다. 다만 손절선에 닿으면 손실을 막기 위해 매도합니다."]
    return "\n".join(out)


def sell_pass(now: datetime | None = None, client=None) -> list[dict]:
    import session
    held = list((common.load_state().get("positions") or {}))
    if not held or not common.is_paper():
        return []
    if client is None:
        from toss_api_client import TossClient
        client = TossClient(cooldown=0.3)
    return session.run_exits(session.fetch_prices(held, client), {}, now or datetime.now(NY), winddown=True)


def main() -> int:
    common.load_env()
    import session
    if session.is_active():
        print("자동 세션이 실행 중이라 세션이 직접 처리합니다.")
        return 0
    hit = usage.check(time.time())
    if not hit:
        print("토큰 여유 있음: 진행")
        return 0
    sold = sell_pass()
    notify(message(hit, sold, common.load_state(), time.time()))
    session._script("send_telegram.py", "--journal-only", timeout=120)
    print("토큰 3% 미만: 오늘 투자를 마무리했습니다. 에이전트를 더 부르지 말고 끝내세요.")
    return EXIT_LOW


if __name__ == "__main__":
    raise SystemExit(main())
