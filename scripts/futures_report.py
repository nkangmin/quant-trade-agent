"""선물 모의 장부의 텔레그램 글·엑셀 시트. 장부 사실만 적고 의견을 만들지 않는다."""
from __future__ import annotations

import futures_book as fb

CLASS_KO = {"equity_index": "주가지수", "metals": "금속", "energy": "에너지", "rates": "금리"}


def _rows(state: dict) -> list[dict]:
    prices = state.get("futures_prices", {})
    out = []
    for f in state.get("futures") or []:
        mult = fb.fr.CONTRACTS[f["symbol"]]["mult"]
        px = float(prices.get(f["symbol"], f["entry"]))
        sg = 1 if f["side"] == "BUY" else -1
        out.append({**f, "last": px, "pnl": round((px - f["entry"]) * sg * f["qty"] * mult, 2)})
    return out


def sheet(state: dict) -> dict:
    """xlsx_writer.build 에 넣을 선물 시트."""
    head = ["종목", "방향", "계약", "진입(평단)", "현재가", "손절", "목표", "만기", "미실현손익($)", "수수료($)", "증거금($, 가정)"]
    rows = [head]
    for r in _rows(state):
        rows.append([r["symbol"], "매수" if r["side"] == "BUY" else "매도", r["qty"], round(r["entry"], 2), r["last"], r["stop"],
                     r["target"], r["expiry"], r["pnl"], r.get("fees", 0), r["qty"] * fb.fr.CONTRACTS[r["symbol"]]["margin_init"]])
    if len(rows) == 1:
        rows.append(["보유 없음"] + [""] * (len(head) - 1))
    return {"name": "선물", "rows": rows, "widths": [8, 8, 8, 12, 12, 10, 10, 12, 14, 10, 16]}


def message(state: dict) -> str:
    s = fb.status(state)
    lines = ["선물 모의 장부 (모의 전용 · 증거금·수수료는 가정값)",
             f"자산 ${s['equity']:,.2f} · 미실현 ${s['unrealized']:,.2f} · 보유 {s['positions']}종목",
             f"증거금 사용률 {'-' if s['margin_used_pct'] is None else format(s['margin_used_pct'], '.1%')} · 손절 시 예상 손실 ${s['open_stop_loss_usd']:,.2f}"]
    ex = s.get("exposure_by_class") or {}
    lines.append("자산군별 명목 노출 " + " · ".join(f"{CLASS_KO[k]} ${ex.get(k, 0.0):,.0f}" for k in CLASS_KO))
    for r in _rows(state):
        lines.append(f"- {r['symbol']} {'매수' if r['side'] == 'BUY' else '매도'} {r['qty']}계약 진입 {r['entry']:.2f} / 현재 {r['last']:.2f}"
                     f" / 손절 {r['stop']} / 목표 {r['target']} / 손익 ${r['pnl']:,.2f}")
    if s["flatten_needed"]:
        lines.append("※ 증거금 80% 초과: 전량 정리 대상")
    return "\n".join(lines)
