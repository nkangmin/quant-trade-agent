"""선물 모의 장부의 텔레그램 글·엑셀 시트. 장부 사실만 적고 의견을 만들지 않는다."""
from __future__ import annotations

import futures_book as fb
from client_comms import compose, disclaimer, header, money, pct, section, status_tag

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
    used = s["margin_used_pct"]
    ex = s.get("exposure_by_class") or {}
    contracts = [f"{r['symbol']} {'매수' if r['side'] == 'BUY' else '매도'} {r['qty']}계약 · 만기 {r.get('expiry') or '자료 없음'}\n"
                 f"  · 진입 {r['entry']:.2f} / 현재 {r['last']:.2f} / 손절 {r['stop']} / 목표 {r['target']}\n"
                 f"  · 손익 {money(r['pnl'], signed=True)}" for r in _rows(state)]
    warn = (f"{status_tag('비상')} 증거금 80% 초과: 전량 정리 대상" if s["flatten_needed"]
            else f"{status_tag('정상')} 80% 청산 기준 미도달")
    return compose(
        header("CME 선물 위험·증거금 보고", paper=True),
        "주인님, 선물 모의 장부를 보고드립니다. (모의 전용 · 증거금·수수료는 가정값)",
        section("위험 통제", warn, f"증거금 사용률 {pct(None if used is None else used * 100, signed=False, digits=1)}",
                f"손절 시 예상 손실 {money(s['open_stop_loss_usd'])}"),
        section("자본", f"자산 {money(s['equity'])}", f"미실현손익 {money(s['unrealized'], signed=True)}", f"보유 {s['positions']}종목"),
        section("자산군별 명목 노출", *[f"{CLASS_KO[k]} ${ex.get(k, 0.0):,.0f}" for k in CLASS_KO]),
        section("계약별 현황", *(contracts or ["보유 계약 없음"])),
        disclaimer())


def exit_notice(x: dict) -> str:
    """선물 모의 청산 1건의 통지."""
    return compose(
        header("선물 위험통제 집행 통지", paper=True),
        f"주인님, {status_tag('체결')} 선물 모의 청산을 보고드립니다.",
        section("집행 내역", f"{x['symbol']} {x.get('filled_qty')}계약 @ {x.get('avg_price')}", f"사유 {x['reason']}"),
        section("자본 영향", f"실현손익 {money(x.get('realized_pnl'), signed=True)}"))
