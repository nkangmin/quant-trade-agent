"""주인님께 올리는 일일 운용 보고. 자산운용사의 정갈한 보고 형식을 쓰되 특정 회사의 이름·양식은 흉내 내지 않는다."""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import modes  # noqa: E402
import risk_policy  # noqa: E402
import trade_journal  # noqa: E402

STYLE_KO = {"beast": "단타", "scalp": "스윙", "long": "장기투자"}
LINE = "─" * 22


def exit_plan(pos: dict) -> str:
    """대략적인 매도 시기."""
    mode = modes.position_mode(pos)
    target = f"목표 ${float(pos['target']):,.2f} 도달 시" if pos.get("target") else "추세 이탈 시"
    if pos.get("horizon"):
        return f"{pos['horizon']} ({target})"
    if mode == "beast":
        return f"당일 마감 전 정리 ({target} 즉시)"
    if mode == "scalp":
        try:
            by = date.fromisoformat(pos["opened"]) + timedelta(days=modes.MODES["scalp"]["max_hold_days"])
            return f"늦어도 {by:%m-%d} ({target} 즉시)"
        except (KeyError, ValueError):
            return f"7일 이내 ({target})"
    return f"3~6개월 뒤 재평가 ({target})"


def _money(x: float) -> str:
    return f"{'+' if x >= 0 else '-'}${abs(x):,.2f}"


def build(state: dict, market: dict, session: dict, rows: list[dict], lesson: str = "", now: datetime | None = None) -> str:
    now = now or datetime.now()
    prices = {**state.get("last_prices", {}), **(market.get("prices") or {}), **state.get("last_prices", {})}
    equity = common.equity(state, prices)
    start = float(session.get("start_equity") or state.get("prev_equity") or equity) or 1
    initial = float(state.get("initial_capital") or equity) or 1
    done = [r for r in rows if r.get("status", "체결") == "체결"]
    buys, sells = [r for r in done if r.get("side") == "BUY"], [r for r in done if r.get("side") == "SELL"]
    realized = sum(r.get("realized_pnl") or 0 for r in sells)
    cost = sum(r.get("fee") or 0 for r in done)
    day = equity / start - 1
    mode = session.get("mode") or modes.get_mode()
    hit = day >= 0.05
    broke = day <= -risk_policy.DAILY_LOSS_LIMIT
    summary = ("오늘 목표 수익률 +5%를 달성했고, 이후에는 신규 진입을 엄격히 제한했습니다." if hit else
               "손실 한도를 우선해 운용했으며, 오늘 목표 수익률 +5%에는 미치지 못했습니다.")
    if not done:
        summary = "진입 조건을 충족하는 기회가 없어 자본을 지켰습니다."
    if broke:
        summary = "손실 한도 -3%를 넘었습니다. 원인을 점검한 뒤 다음 거래일에 임하겠습니다."
    out = [
        "QUANT TRADE AGENT",
        "일일 운용 보고",
        f"{now:%Y년 %m월 %d일} · {modes.MODES[mode]['ko']} · 모의투자",
        LINE, "",
        "주인님, 오늘 운용 결과를 보고드립니다.",
        summary, "",
        "■ 목표 점검",
        f"이익 목표 +{risk_policy.DAILY_TARGET:.0%}      {'달성' if hit else '미달'} (오늘 {day:+.2%})",
        f"손실 한도 -{risk_policy.DAILY_LOSS_LIMIT:.0%}      {'초과' if broke else '준수'}", "",
        "■ 성과 요약",
        f"순자산가치(NAV)   ${equity:,.2f}",
        f"당일 수익률       {day:+.2%} ({_money(equity - start)})",
        f"누적 수익률       {equity / initial - 1:+.2%}",
        f"실현손익          {_money(realized)}",
        f"거래 비용         ${cost:,.2f}",
        f"현금 비중         {float(state['cash_usd']) / equity if equity else 0:.0%}", "",
        "■ 시장 환경",
        f"국면 {market.get('regime', '-')} · VIX {market.get('vix', '-')}", "",
        f"■ 금일 거래 ({len(buys)}건 매수 / {len(sells)}건 매도)",
    ]
    for r in done[-20:]:
        side = "매수" if r.get("side") == "BUY" else "매도"
        tail = f" · 손익 {_money(r['realized_pnl'])}" if r.get("realized_pnl") is not None else ""
        out.append(f"{str(r.get('time_kst', ''))[11:19]}  {r.get('ticker')} {side} {r.get('qty'):g}주 @ ${float(r.get('price') or 0):,.2f}{tail}")
    if not done:
        out.append("체결이 없었습니다")
    out += ["", "■ 계속 보유 중인 포지션"]
    positions = state.get("positions") or {}
    if not positions:
        out.append("없습니다 (전액 현금)")
    for t, p in positions.items():
        px = float(prices.get(t, p["avg_price"]))
        out += [f"▸ {t} [{STYLE_KO[modes.position_mode(p)]}] {p['qty']:g}주 · {px / p['avg_price'] - 1:+.2%}",
                f"   예상 매도: {exit_plan(p)}",
                f"   보유 근거: {p.get('reason') or '기록 없음'}"]
    notes = []
    if session.get("winddown"):
        notes.append("Claude 토큰이 3% 미만이 되어 토론과 매매를 일찍 마쳤습니다. 남은 단타는 마감 5분 전에 정리하는 원칙을 따랐습니다.")
    hand = common.load_json(common.DATA / "handover.json", {}) or {}
    if hand.get("active"):
        notes.append("안티그래비티 토큰이 5% 미만이라 번역을 Claude 가 인수했습니다.")
    if session.get("breaker"):
        notes.append("당일 손실이 차단 기준에 닿아 보유분을 모두 정리하고 매매를 끝냈습니다. 만회 매매는 하지 않았습니다.")
        chat = common.load_json(common.DATA / "chat_log.json", []) or []
        review = [c.get("text", "") for c in chat if isinstance(c, dict) and str(c.get("text", "")).startswith("[사후회의]")]
        if review:
            notes.append(review[-1][:400])
    if notes:
        out += ["", "■ 운영 알림"] + [f"▸ {n}" for n in notes]
    import scorecard
    out += ["", "■ 성적표 (QQQ·규칙만 비교)", scorecard.line()]
    out += ["", "■ 오늘의 교훈", lesson or "다음 거래일에도 손실 한도와 손절 원칙을 먼저 지키겠습니다.", "",
            LINE, "상세 내역은 함께 올리는 일일 매매 상세일지(엑셀)를 확인해 주십시오. 이상 보고를 마칩니다.",
            "자동 생성된 모의 운용 기록이며 투자 권유가 아닙니다. 수익은 보장되지 않습니다."]
    return "\n".join(out)


def today(state: dict, market: dict, session: dict, lesson: str = "") -> str:
    d = trade_journal.trade_date()
    return build(state, market, session, trade_journal.load(d), lesson)
