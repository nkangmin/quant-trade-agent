"""주인님께 올리는 일일 운용 보고. 자산운용사의 정갈한 보고 형식을 쓰되 특정 회사의 이름·양식은 흉내 내지 않는다."""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import client_comms  # noqa: E402
import common  # noqa: E402
import modes  # noqa: E402
import risk_policy  # noqa: E402
import telemetry  # noqa: E402
import trade_journal  # noqa: E402

STYLE_KO = {"scalp": "스윙"}
LINE = client_comms.DIVIDER
MISSING = client_comms.MISSING
NO_FILL = "체결 없음"
UNSET = "미설정"


def exit_plan(pos: dict) -> str:
    """대략적인 매도 시기."""
    target = f"목표 ${float(pos['target']):,.2f} 도달 시" if pos.get("target") else "추세 이탈 시"
    if pos.get("horizon"):
        return f"{pos['horizon']} ({target})"
    try:
        by = date.fromisoformat(pos["opened"]) + timedelta(days=modes.MODES[modes.MODE]["max_hold_days"])
        return f"늦어도 {by:%m-%d} ({target} 즉시)"
    except (KeyError, ValueError):
        return f"7일 이내 ({target})"


def _vix(v) -> str:
    """VIX 는 숫자(float·dict·문자열 어느 형태든 종가)만 싣는다."""
    import institutional_report as ir
    close = ir._vix_parts(v)[0]
    return UNSET if close is None else ir.num(close)


def _text(v) -> str:
    """dict·list 로 저장된 값도 중괄호 없이 적는다."""
    import institutional_report as ir
    return ir._plain(v) if v else UNSET


def _money(x: float) -> str:
    return f"{'+' if x >= 0 else '-'}${abs(x):,.2f}"


def _pod_ko(key) -> str:
    pod = modes.normalize_pod(key)
    return modes.PODS[pod]["ko"] if pod else MISSING


def _tca_line(done: list[dict], tca_rows) -> str:
    if not done:
        return NO_FILL
    s = telemetry.tca_summary(tca_rows)
    avg = s["avg"]["total_tca_bps"]
    return MISSING if avg is None else f"평균 {avg:+.1f}bps ({s['n']}건)"


def _benchmarks() -> list[str]:
    """성적표의 같은 기간 누적 수익률. 기록이 없는 비교 대상은 그 사유를 적는다."""
    import scorecard
    s = scorecard.summary()
    if not s["days"]:
        return ["미집계(운영 전)"]

    def v(key, none=MISSING):
        x = (s.get(key) or {}).get("total")
        return none if x is None else f"{x:+.2%}"

    note = "" if s["days"] >= scorecard.MIN_DAYS else f" (표본 부족: {s['days']}일 < {scorecard.MIN_DAYS}일)"
    return [f"누적 {s['days']}거래일{note}",
            f"운용 {v('agents')} · SPY {v('spy', '미집계(SPY 기록 전)')} · QQQ {v('qqq')} · 규칙만 {v('rules')}"]


def build(state: dict, market: dict, session: dict, rows: list[dict], lesson: str = "", now: datetime | None = None,
          *, pod: str | None = None, tca_rows: list[dict] | None = None, paper: bool | None = None) -> str:
    """일일 운용 서한. pod·tca_rows 는 호출자가 그날 값을 넘길 때만 싣는다(재현 보고에 현재 값이 섞이지 않게)."""
    now = now or datetime.now()
    book = "모의" if (common.is_paper() if paper is None else paper) else "실전"
    prices = {**state.get("last_prices", {}), **(market.get("prices") or {}), **state.get("last_prices", {})}
    equity = common.equity(state, prices)
    base = float(session.get("start_equity") or state.get("prev_equity") or 0)
    initial = float(state.get("initial_capital") or 0)
    done = [r for r in rows if r.get("status", "체결") == "체결"]
    buys, sells = [r for r in done if r.get("side") == "BUY"], [r for r in done if r.get("side") == "SELL"]
    closed = [r for r in sells if r.get("realized_pnl") is not None]
    realized = sum(r["realized_pnl"] for r in closed)
    fees = [r["fee"] for r in done if r.get("fee") is not None]
    day = equity / base - 1 if base else None
    hit = day is not None and day >= risk_policy.DAILY_TARGET
    broke = day is not None and day <= -risk_policy.DAILY_LOSS_LIMIT
    used = None if day is None else max(0.0, -day) / risk_policy.RISK_BUDGET
    cash = float(state["cash_usd"]) / equity if equity else None
    positions = state.get("positions") or {}
    max_days = modes.MODES[modes.MODE]["max_hold_days"]

    if day is None:
        summary = "기준 자산 기록이 없어 당일 수익률은 산출하지 않았습니다."
    elif broke:
        summary = f"손실 한도 -{risk_policy.DAILY_LOSS_LIMIT:.1%}를 넘었습니다. 원인을 점검한 뒤 다음 거래일에 임하겠습니다."
    elif not done:
        summary = f"체결은 없었고 당일 수익률은 {day:+.2%}입니다. 조건을 벗어난 진입은 하지 않았습니다."
    elif hit:
        summary = f"당일 {day:+.2%}로 이익 목표 +{risk_policy.DAILY_TARGET:.1%}에 도달했습니다."
    else:
        summary = f"당일 {day:+.2%}입니다. 손실 한도를 우선해 운용했으며 이익 목표에는 미치지 못했습니다."

    risk_state = MISSING if day is None else ("초과" if broke else "준수")
    target_state = MISSING if day is None else ("달성" if hit else "미달")
    out = [
        "QUANT TRADE AGENT · 일일 운용 보고서",
        f"{now:%Y년 %m월 %d일} · {book} 운용 · USD",
        LINE, "",
        "■ CIO 요약",
        "주인님, 오늘 운용 결과를 위험 규율부터 보고드립니다.",
        summary, "",
        "■ 위임 · 위험 예산",
        f"손실 한도 -{risk_policy.DAILY_LOSS_LIMIT:.1%}      {risk_state}",
        f"손실 예산 -{risk_policy.RISK_BUDGET:.1%}      사용률 {MISSING if used is None else f'{used:.0%}'}",
        f"이익 목표 +{risk_policy.DAILY_TARGET:.1%}      {target_state} (보장하지 않습니다)",
        f"전량 정리선 -{risk_policy.CIRCUIT_BREAKER:.1%} · 보유 최대 {max_days}일 · 매수 시 손절 필수", "",
        "■ 순자산 · 수익",
        f"순자산가치(NAV)   ${equity:,.2f}",
        f"일간 수익률       {MISSING if day is None else f'{day:+.2%} ({_money(equity - base)})'}",
        f"누적 수익률       {f'{equity / initial - 1:+.2%}' if initial else MISSING}",
        f"실현손익          {_money(realized) if closed else ('청산 없음' if done else NO_FILL)}",
        f"거래 비용         {f'${sum(fees):,.2f}' if fees else (MISSING if done else NO_FILL)}",
        f"집행 품질(TCA)    {_tca_line(done, tca_rows)}",
        f"현금 비중         {MISSING if cash is None else f'{cash:.0%}'}", "",
        "■ 거시 · 국면",
        f"국면 {market.get('regime') or UNSET} · VIX {_vix(market.get('vix'))}",
        f"운용 pod {_pod_ko(pod)}", "",
        f"■ 체결 내역 ({len(buys)}건 매수 / {len(sells)}건 매도)",
    ]
    for r in done[-20:]:
        side = "매수" if r.get("side") == "BUY" else "매도"
        tail = f" · 손익 {_money(r['realized_pnl'])}" if r.get("realized_pnl") is not None else ""
        out.append(f"{str(r.get('time_kst', ''))[11:19]}  {r.get('ticker')} {side} {r.get('qty'):g}주 @ ${float(r.get('price') or 0):,.2f}{tail}")
    if not done:
        out.append(NO_FILL)
    elif len(done) > 20:
        out.append(f"외 {len(done) - 20}건은 상세일지를 확인해 주십시오.")
    out += ["", "■ 보유 원장"]
    if not positions:
        out.append("보유 없음 (전액 현금)")
    for t, p in positions.items():
        px = prices.get(t)
        move = f"{float(px) / p['avg_price'] - 1:+.2%}" if px and p.get("avg_price") else f"평가가 {MISSING}"
        tag = f" · pod {_pod_ko(p.get('pod'))}" if p.get("pod") else ""
        stop = p.get("stop_loss") or p.get("stop")
        out += [f"▸ {t} [{STYLE_KO[modes.position_mode(p)]}]{tag} {p['qty']:g}주 · {move}",
                f"   손절 {f'${float(stop):,.2f}' if stop else UNSET} · 목표 {f'${float(p["target"]):,.2f}' if p.get('target') else UNSET}",
                f"   예상 매도: {exit_plan(p)}",
                f"   논거: {_text(p.get('reason'))}",
                f"   무효화 조건: {_text(p.get('falsification_trigger'))}"]
    notes = []
    if session.get("winddown"):
        notes.append("Claude 토큰이 3% 미만이 되어 토론과 매매를 일찍 마쳤습니다. 보유분은 매매하지 않고 손절선과 손실 차단기만 유지했습니다.")
    hand = common.load_json(common.DATA / "handover.json", {}) or {}
    if hand.get("active"):
        notes.append("Antigravity Pro 잔량 부족으로 Gemini API / Claude 대체 경로가 가동 중입니다.")
    if session.get("breaker"):
        notes.append("당일 손실이 차단 기준에 닿아 보유분을 모두 정리하고 매매를 끝냈습니다. 만회 매매는 하지 않았습니다.")
        chat = common.load_json(common.DATA / "chat_log.json", []) or []
        review = [c.get("text", "") for c in chat if isinstance(c, dict) and str(c.get("text", "")).startswith("[사후회의]")]
        if review:
            notes.append(review[-1][:400])
    if notes:
        out += ["", "■ 운영 알림"] + [f"▸ {n}" for n in notes]
    out += ["", "■ 벤치마크"] + _benchmarks()
    out += ["", "■ 거버넌스 · 맺음",
            lesson or "다음 거래일에도 손실 한도와 손절 원칙을 먼저 지키겠습니다.",
            f"한계: {book} 체결 기록이며 실제 슬리피지·유동성과 다를 수 있고, 짧은 표본으로는 실력과 운을 구분할 수 없습니다.",
            "상세 내역은 일일 매매 상세일지(엑셀)를 확인해 주십시오. 이상 보고를 마칩니다.",
            f"자동 생성된 {book} 운용 기록이며 투자 권유가 아닙니다. 수익은 보장되지 않습니다."]
    return "\n".join(out)


def today(state: dict, market: dict, session: dict, lesson: str = "") -> str:
    common.load_env()   # 머리말의 모의/실전 표기가 환경 설정 PAPER_TRADING 을 따르게 한다
    d = trade_journal.trade_date()
    tca = [r for r in telemetry.v5_inputs(common.DATA, d)["tca_rows"] if str(r.get("ts", ""))[:10] == d]
    return build(state, market, session, trade_journal.load(d), lesson, pod=modes.get_pod(), tca_rows=tca)
