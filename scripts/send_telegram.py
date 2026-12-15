"""일일 운용 보고서 생성/발송 (4,096자 초과 시 문단 단위 자동 분할).

  python scripts/send_telegram.py --dry-run                 # 가상 체결 시나리오로 보고서 전문 출력(전송/저장 없음)
  python scripts/send_telegram.py --lesson "교훈" --outcome SUCCESS   # 교훈 저장 후 실제 발송 + 일마감
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (DATA, NAMES, RISK_ASSETS, add_lesson, equity, load_env, load_json,  # noqa: E402
                    load_state, save_state)
import trade_journal  # noqa: E402

TG_LIMIT = 4096
SAFE_LIMIT = 4000  # 여유분


def split_message(text: str, limit: int = SAFE_LIMIT) -> list[str]:
    """문단(빈 줄) 경계로 분할. 문단이 limit 초과면 줄 단위, 줄도 초과면 문자 단위로 분할."""
    chunks, cur = [], ""
    for para in text.split("\n\n"):
        pieces = [para]
        if len(para) > limit:
            pieces, buf = [], ""
            for line in para.split("\n"):
                while len(line) > limit:
                    if buf:
                        pieces.append(buf)
                        buf = ""
                    pieces.append(line[:limit])
                    line = line[limit:]
                if len(buf) + len(line) + 1 > limit and buf:
                    pieces.append(buf)
                    buf = line
                else:
                    buf = f"{buf}\n{line}" if buf else line
            if buf:
                pieces.append(buf)
        for p in pieces:
            if cur and len(cur) + 2 + len(p) > limit:
                chunks.append(cur)
                cur = p
            else:
                cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        chunks.append(cur)
    return chunks


def _pct(x: float) -> str:
    return f"{x:+.2f}%"


def _usd(x: float) -> str:
    return f"{'+' if x >= 0 else '-'}${abs(x):,.2f}"


def build_report(state: dict, market: dict, verdict: dict, rationale: dict | None = None,
                 lesson: str = "", now: datetime | None = None, tag: str = "") -> str:
    now = now or datetime.now()
    prices = {**state.get("last_prices", {}), **market.get("prices", {})}
    eq = equity(state, prices)
    init = float(state["initial_capital"])
    day_pnl = eq - float(state.get("prev_equity", eq))
    prev = float(state.get("prev_equity", eq)) or 1
    cum = eq / init - 1 if init else 0
    base = state.get("qqq_baseline")
    qqq_now = prices.get("QQQ")
    alpha = (cum - (qqq_now / base - 1)) * 100 if base and qqq_now else None
    cash = float(state["cash_usd"])
    rationale = rationale or {}

    s1 = [
        f"📊 [ 일일 운용 보고서 ] {now:%Y-%m-%d %H:%M} {tag}".strip(),
        "━━━━━━━━━━━━━━━━",
        "[1] 계좌 총괄 현황",
        f"• 총 평가자산: ${eq:,.2f}",
        f"• 금일 손익: {_usd(day_pnl)} ({_pct(day_pnl / prev * 100)})",
        f"• 누적 수익률: {_pct(cum * 100)}",
        f"• QQQ 대비 초과성과(Alpha): {_pct(alpha) if alpha is not None else 'N/A (기준 미설정)'}",
        f"• USD 예수금: ${cash:,.2f} (현금 비중 {cash / eq * 100 if eq else 0:.1f}%)",
    ]

    blackout = market.get("blackout", [])
    s2 = [
        "[2] 시장 국면 & 블랙아웃 현황",
        f"• 국면: {market.get('regime', 'N/A')} (주식 상한 {market.get('regime_cap', 0):.0%}) | VIX {market.get('vix', 'N/A')}",
        f"• 실적 임박 매수 차단: {', '.join(blackout) if blackout else '해당 없음'}",
    ]
    if market.get("data_source") == "SYNTHETIC":
        s2.append("• ⚠️ 합성(테스트) 데이터 기반 — 실거래 근거 아님")

    s3 = ["[3] 금일 매매 체결 상세 (Execution Log)"]
    trades = state.get("trades_today", [])
    if not trades:
        s3.append("• 금일 체결 없음")
    for tr in trades:
        t = tr["ticker"]
        icon = "🟢 매수" if tr["side"] == "BUY" else "🔴 매도"
        r = rationale.get(t, {})
        blk = [
            f"{icon} {t} ({NAMES.get(t, t)})",
            f"  수량 {tr['qty']:g}주 @ 평균 ${tr['price']:,.2f} = ${tr['amount']:,.2f}",
            f"  집행: {tr['method']} | 손절 {('$%.2f' % tr['stop_loss']) if tr.get('stop_loss') else '-'}"
            f" / 목표 {('$%.2f' % tr['target']) if tr.get('target') else '-'}",
            f"  근거: {r.get('analyst') or tr.get('reason') or '-'}",
            f"  토론: {r.get('debate', '-')}",
            f"  대가 페르소나: {r.get('persona', '-')}",
        ]
        s3.append("\n".join(blk))

    s4 = ["[4] 현재 보유 포트폴리오 전체 명세", "종목 | 수량 | 평단→현재가 | 평가손익 | 수익률 | 비중"]
    if not state["positions"]:
        s4.append("• 보유 종목 없음 (전액 현금)")
    for t, p in sorted(state["positions"].items(), key=lambda kv: -kv[1]["qty"] * float(prices.get(kv[0], kv[1]["avg_price"]))):
        px = float(prices.get(t, p["avg_price"]))
        pnl = (px - p["avg_price"]) * p["qty"]
        s4.append(f"{t} | {p['qty']:g}주 | ${p['avg_price']:,.2f}→${px:,.2f} | {_usd(pnl)} | "
                  f"{(px / p['avg_price'] - 1) * 100:+.2f}% | {p['qty'] * px / eq * 100 if eq else 0:.1f}%")

    v = verdict.get("verdict", "N/A")
    s5 = [
        "[5] 리스크 가디언(Opus) 최종 감사 & 자가 학습 메모",
        f"• 판정: {'✅ APPROVED' if v == 'APPROVED' else '⛔ ' + v}",
        f"• 포트폴리오 MDD: {verdict.get('mdd', 0) * 100:.2f}%",
    ]
    if verdict.get("violations"):
        s5.append("• 위반: " + "; ".join(verdict["violations"]))
    s5.append(f"• 오늘의 교훈: {lesson or '-'}")
    s5.append("※ 본 보고서는 자동 생성된 운용 기록이며 투자 권유가 아닙니다.")

    return "\n\n".join(["\n".join(s1), "\n".join(s2), "\n\n".join(s3), "\n".join(s4), "\n".join(s5)])


def send_telegram(text: str, token: str | None = None, chat_id: str | None = None, session=None) -> int:
    load_env()
    token = token or os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = chat_id or os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        raise RuntimeError("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 가 .env 에 없습니다.")
    sess = session or requests
    parts = split_message(text)
    for i, part in enumerate(parts, 1):
        body = part if len(parts) == 1 else f"({i}/{len(parts)})\n{part}"
        r = sess.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      data={"chat_id": chat_id, "text": body}, timeout=15)
        if r.status_code != 200:
            raise RuntimeError(f"텔레그램 전송 실패 {r.status_code}: {r.text[:120]}")
    return len(parts)


def send_document(path: Path, caption: str = "", token: str | None = None, chat_id: str | None = None, session=None) -> dict:
    load_env()
    token = token or os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = chat_id or os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        raise RuntimeError("텔레그램 설정(봇 토큰·채팅 ID)이 없습니다.")
    sess = session or requests
    with open(path, "rb") as f:
        r = sess.post(f"https://api.telegram.org/bot{token}/sendDocument",
                      data={"chat_id": chat_id, "caption": caption[:1000]},
                      files={"document": (path.name, f, __import__("mimetypes").guess_type(path.name)[0] or "application/octet-stream")},
                      timeout=30)
    if r.status_code != 200:          # 요청 URL 에 토큰이 있으므로 응답 본문만 남긴다
        raise RuntimeError(f"텔레그램 파일 전송 실패 {r.status_code}: {r.text[:120]}")
    try:
        body = r.json()
    except (ValueError, AttributeError):
        return {}
    if not body.get("ok"):
        raise RuntimeError("텔레그램이 파일을 받지 않았습니다.")
    doc = (body.get("result") or {}).get("document") or {}
    return {"message_id": (body.get("result") or {}).get("message_id"), "file_name": doc.get("file_name"), "file_size": doc.get("file_size")}


def send_journal(state: dict, date: str | None = None) -> str:
    date = date or trade_journal.trade_date()
    path = trade_journal.save(date, state)
    info = send_document(path, f"📒 주인님, {date} 일일 매매 상세일지를 올립니다. (뉴욕 거래일)")
    return f"{path.name} (텔레그램 접수 번호 {info.get('message_id')}, {info.get('file_size')}바이트)" if info else path.name


def demo_scenario() -> tuple[dict, dict, dict, dict, str]:
    """가상 체결 시나리오 (실제 상태 파일을 건드리지 않음)."""
    state = {
        "cash_usd": 3_412.55, "initial_capital": 8_800.0, "prev_equity": 9_020.0, "peak_equity": 9_200.0,
        "qqq_baseline": 500.0, "emergency_halt": False,
        "last_prices": {"NVDA": 188.4, "MSFT": 512.3, "QQQ": 521.0, "SGOV": 100.4, "GLD": 301.2},
        "positions": {
            "MSFT": {"qty": 3, "avg_price": 498.0}, "NVDA": {"qty": 5, "avg_price": 181.2},
            "SGOV": {"qty": 20, "avg_price": 100.3}, "GLD": {"qty": 4, "avg_price": 298.0},
        },
        "trades_today": [
            {"time": "23:41:07", "ticker": "NVDA", "side": "BUY", "qty": 5, "price": 181.20, "amount": 906.0,
             "method": "지정가→호가정정", "stop_loss": 168.5, "target": 205.0, "reason": "AI 인프라 수요 지속"},
            {"time": "23:44:30", "ticker": "TSLA", "side": "SELL", "qty": 4, "price": 262.10, "amount": 1048.4,
             "method": "지정가", "stop_loss": None, "target": None, "reason": "추세 약화, 비중 축소"},
        ],
    }
    market = {"regime": "BULL_TREND", "regime_cap": 0.8, "vix": 16.4, "blackout": ["AAPL"],
              "prices": {}, "data_source": "DEMO"}
    verdict = {"verdict": "APPROVED", "mdd": 0.0104, "violations": []}
    rationale = {
        "NVDA": {"analyst": "펀더멘털 8/10, 기술 7/10, 심리 +3", "debate": "Bull 승: 데이터센터 수요 vs Bear: 밸류 부담(반박 수용)",
                 "persona": "가치5 매크로6 성장9 역발상5 (평균 6.3)"},
        "TSLA": {"analyst": "기술 4/10 약화, 심리 -2", "debate": "Bear 승: 마진 압박", "persona": "가치3 매크로5 성장6 역발상6 (평균 5.0)"},
    }
    lesson = "실적 D-2 종목 신규매수 차단이 갭하락 손실을 회피함 — 규칙 유지"
    return state, market, verdict, rationale, lesson


def close_day(state: dict, prices: dict) -> None:
    eq = equity(state, prices)
    state["history"].append({"date": datetime.now().strftime("%Y-%m-%d"), "equity": round(eq, 2)})
    state["history"] = state["history"][-400:]
    state["prev_equity"] = eq
    state["peak_equity"] = max(float(state.get("peak_equity", eq)), eq)
    if state.get("qqq_baseline") is None and prices.get("QQQ"):
        state["qqq_baseline"] = prices["QQQ"]
    state["trades_today"] = []
    state["live_orders_today"] = 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--lesson", default="")
    ap.add_argument("--outcome", default="SUCCESS")
    ap.add_argument("--date", help="매매일지 거래일(뉴욕, YYYY-MM-DD). 기본은 오늘")
    ap.add_argument("--journal-only", action="store_true", help="매매일지 엑셀만 전송 (일마감 안 함)")
    a = ap.parse_args(argv)

    if a.dry_run:
        state, market, verdict, rationale, lesson = demo_scenario()
        text = build_report(state, market, verdict, rationale, lesson, tag="[DRY-RUN 가상 시나리오]")
        parts = split_message(text)
        print(text)
        print(f"\n--- 총 {len(text)}자 / 텔레그램 {len(parts)}개 메시지로 전송됨 (미전송, dry-run) ---")
        return 0

    state = load_state()
    if a.journal_only:
        print(f"매매일지 전송 완료: {send_journal(state, a.date)}")
        return 0
    market = load_json(DATA / "market_meta.json", {})
    exe = load_json(DATA / "executions.json", {})
    verdict = exe.get("verdict") or {"verdict": "N/A", "mdd": 0}
    rationale = load_json(DATA / "debate_log.json", {}).get("rationale", {})
    if a.lesson:
        add_lesson(a.lesson, a.outcome)
    import letter
    session = load_json(DATA / "session.json", {}) or {}
    lessons = load_json(DATA / "lessons_learned.json", []) or []
    comment = a.lesson or (lessons[-1]["lesson"] if lessons else "")
    text = letter.today(state, market, session, comment)
    n = send_telegram(text)
    try:
        print(f"매매일지 전송 완료: {send_journal(state)}")
    except Exception as e:  # noqa: BLE001  보고서는 이미 보냈으므로 일마감은 계속한다
        print(f"⚠️ 매매일지 전송 실패: {e}", file=sys.stderr)
    close_day(state, {**state.get("last_prices", {}), **market.get("prices", {})})
    save_state(state)
    print(f"전송 완료: {n}개 메시지")
    return 0


if __name__ == "__main__":
    sys.exit(main())
