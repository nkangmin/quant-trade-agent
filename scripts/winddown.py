"""Claude 토큰이 3% 미만으로 남았을 때의 하루 마무리 (토큰을 쓰지 않는 코드만으로 처리).

  python scripts/winddown.py        한도를 확인한다. 부족하면 마무리하고 종료코드 10, 여유가 있으면 0.

원칙
- 에이전트의 토론과 매매를 멈춘다. 신규 매수는 없다.
- 보유분: 분석(코드)만 하고 매매하지 않는다. 손절과 손실 차단기는 보호 장치라 유지한다.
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
import usage  # noqa: E402
from client_comms import compose, disclaimer, header, money, pct, section, status_tag  # noqa: E402
from common import DATA, load_json  # noqa: E402
from safety import NY, notify  # noqa: E402

EXIT_LOW = 10


def reason(pos: dict, price: float, today=None) -> str | None:
    """마무리 중에 팔아도 되는 이유는 손절뿐이다(당일 강제 정리 없음)."""
    stop = float(pos.get("stop_loss") or 0)
    return "손절" if stop and price <= stop else None


def analysis_lines(state: dict) -> list[str]:
    out = []
    for t, p in (state.get("positions") or {}).items():
        px = float((state.get("last_prices") or {}).get(t) or p["avg_price"])
        stop = float(p.get("stop_loss") or 0)
        ta = load_json(DATA / "ta" / f"{t}.json", {}) or {}
        gap = f"손절선까지 {pct((px / stop - 1) * 100, digits=1)}" if stop else "손절선 없음"
        out.append(f"{t} {p['qty']:g}주 {pct((px / p['avg_price'] - 1) * 100)} · {gap} · 차트점수 {ta.get('score', '-')} → 분석만 하고 매매하지 않음")
    return out


def message(hit: dict, sold: list[dict], state: dict, now: float) -> str:
    done = [f"{status_tag('체결')} {x['ticker']} @ {money(x['price'])} · 손익 {money(x['pnl'], signed=True)} ({x['why']})" for x in sold]
    return compose(
        header("쿼터 보전 및 마감 통지", paper=common.is_paper(), pod=f"{modes.PODS[modes.get_pod()]['ko']} pod"),
        "주인님, Claude 사용 한도가 3% 미만으로 남아 금일 운용을 마감합니다.",
        section("위험·자본 보전", f"에이전트 토론과 신규 매수 {status_tag('중지')}",
                "보유분은 손절선에 닿으면 손실을 막기 위해 매도합니다", "추가 결제는 하지 않았습니다"),
        section("사용 한도", f"{usage.WINDOW_KO.get(hit['window'], hit['window'])} {hit['utilization']:.0%} 사용",
                f"초기화 예정 {usage.when_kst(hit['resetsAt'])} KST"),
        section(f"금회 청산 {len(sold)}건", *(done or ["없습니다"])),
        section("계속 보유 (코드 분석, 토큰 미사용)", *(analysis_lines(state) or ["없습니다 (전액 현금)"])),
        disclaimer())


def sell_pass(now: datetime | None = None, client=None, close_flatten: bool = False) -> list[dict]:
    import session
    held = list((common.load_state().get("positions") or {}))
    if not held or not common.is_paper():
        return []
    if client is None:
        from toss_api_client import TossClient
        client = TossClient(cooldown=0.3)
    return session.run_exits(session.fetch_prices(held, client), {}, now or datetime.now(NY), winddown=True, close_flatten=close_flatten)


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
    now = datetime.now(NY)       # 장 마감 뒤·주말에는 손실 정리 체결을 만들지 않는다
    sold = sell_pass(now=now, close_flatten=now.weekday() < 5 and now <= session.close_time(now.date()))
    state = common.load_state()
    text = message(hit, sold, state, time.time())
    notify(text)
    session._script("send_telegram.py", "--journal-only", timeout=120)
    print("토큰 3% 미만: 오늘 투자를 마무리했습니다. 에이전트를 더 부르지 말고 끝내세요.")
    return EXIT_LOW


if __name__ == "__main__":
    raise SystemExit(main())
