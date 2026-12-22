"""5분 재현의 상세 보고: 텔레그램 글 + 엑셀 투자내역서 + 에이전트별 역할표.

원칙: 실제로 한 일만 '실행'이라고 쓴다. 5분 재현은 LLM 토론을 돌리지 않으므로 01~10·12 는
'미호출'이라고 이유와 함께 적고, 의견·투표를 지어내지 않는다. 근거는 1분봉에서 파이썬이 계산한 값이다.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from client_comms import compose, disclaimer, header, section, status_tag  # noqa: E402

STOP_PCT, TARGET_PCT, ALLOC = 0.007, 0.013, 0.10   # 손절 0.7%·목표 1.3%(손익비 1.86)·현금의 10%
NOT_CALLED = "5분 재현은 흐름 확인용이라 LLM 토론을 돌리지 않음"
# id → (상태, 이유). 상태: 실행 / 대행(코드) / 미호출
ROLE_NOTES = {
    "00": ("대행(코드)", "조율은 재현 코드(open5_replay.py)가 맡음. 라운드를 지휘하는 에이전트 세션은 열지 않음"),
    "01": ("미호출", NOT_CALLED + ". 실적·밸류 점수는 없음(5분 봉에는 펀더멘털 자료가 없음)"),
    "02": ("대행(코드)", "에이전트 대신 파이썬이 1분봉으로 VWAP·시가대비·거래량을 계산해 '근거 지표'에 넣음(점수화 안 함)"),
    "03": ("미호출", NOT_CALLED + ". 거시 판단 없음"),
    "04": ("미호출", NOT_CALLED + ". 뉴스·심리 수집 없음"),
    "05": ("미호출", NOT_CALLED + ". 매수 논거 토론 없음"),
    "06": ("미호출", NOT_CALLED + ". 반대 논거 토론 없음"),
    "07": ("미호출", NOT_CALLED + ". 투표 없음"),
    "08": ("미호출", NOT_CALLED + ". 투표 없음"),
    "09": ("미호출", NOT_CALLED + ". 투표 없음"),
    "10": ("미호출", NOT_CALLED + ". 투표 없음"),
    "11": ("대행(코드)", "제안서는 에이전트가 아니라 '둘째 봉 연습 매수·5분째 정리' 규칙이 만듦(손절 -0.7%, 목표 +1.3%, 현금의 10%). 18 이 승인해야만 체결"),
    "12": ("미호출", NOT_CALLED + ". 헤지 제안 없음(5분·소액이라 SGOV·GLD 조정 대상 아님)"),
    "13": ("미호출", "개발팀: 거래 라운드에 불리지 않음"),
    "14": ("미호출", "개발팀: 거래 라운드에 불리지 않음"),
    "15": ("미호출", "개발팀: 거래 라운드에 불리지 않음. 코드 테스트는 별도로 pytest 로 실행"),
    "16": ("미호출", "개발팀: 거래 라운드에 불리지 않음"),
    "17": ("미호출", "개발팀: 거래 라운드에 불리지 않음"),
    "18": ("실행(코드)", "risk_calculator.validate_orders 로 연습 주문을 실제 검증함. 결과는 '리스크 검증'란 참고"),
    "19": ("실행(코드)", "execute_order.paper_fill 로 모의 체결을 기록함(실제 주문 아님)"),
    "20": ("대행(코드)", "에이전트 대신 이 보고 코드가 텔레그램 글·엑셀을 만들어 발송함"),
    "21": ("미호출", "보유가 3분뿐이라 종목 감시 세션을 열지 않음. 손절가는 주문에 걸어 둠"),
    "22": ("미호출", "코덱스 한도 대체용: 코덱스가 한도에 걸리지 않아 불리지 않음"),
    "23": ("미호출", "코덱스 한도 대체용: 코덱스가 한도에 걸리지 않아 불리지 않음"),
    "24": ("미호출", "코덱스 한도 대체용: 코덱스가 한도에 걸리지 않아 불리지 않음"),
    "25": ("미호출", "코덱스 한도 대체용: 코덱스가 한도에 걸리지 않아 불리지 않음"),
}

EXTRA = {"21": ("종목 감시원", "포지션 감시"), "22": ("뉴스 서류직원", "코덱스 대체(뉴스)"), "23": ("커뮤니티 서류직원", "코덱스 대체(커뮤니티)"),
         "24": ("일정 서류직원", "코덱스 대체(일정)"), "25": ("링크 서류직원", "코덱스 대체(링크)")}


def analyze(bars) -> dict:
    """1분봉(open/high/low/close/volume)에서 근거 지표를 계산한다. 값은 모두 사실이며 점수화하지 않는다."""
    o = float(bars.iloc[0]["open"]); c = float(bars.iloc[-1]["close"])
    hi = float(bars["high"].max()); lo = float(bars["low"].min())
    vol = bars["volume"].astype(float)
    tp = (bars["high"].astype(float) + bars["low"].astype(float) + bars["close"].astype(float)) / 3
    vwap = float((tp * vol).sum() / vol.sum()) if vol.sum() else c
    first = float(vol.iloc[0]); rest = float(vol.iloc[1:].mean()) if len(vol) > 1 else 0.0
    return {"open": round(o, 2), "last": round(c, 2), "high": round(hi, 2), "low": round(lo, 2),
            "vwap": round(vwap, 2), "chg_pct": round((c / o - 1) * 100, 2),
            "range_pct": round((hi / lo - 1) * 100, 2), "above_vwap": c >= vwap,
            "first_bar_vol": int(first), "later_avg_vol": int(rest),
            "vol_ratio": round(first / rest, 1) if rest else None}


def risk_check(symbol: str, order: dict, equity: float, state: dict) -> dict:
    """실제 검증기를 부른다. 시장 국면은 저장된 값이 없으면 SIDEWAYS 로 가정하고 그렇게 표시한다."""
    import modes
    import risk_calculator
    regime, assumed = "SIDEWAYS", True
    try:
        meta = risk_calculator.load_market_meta() or {}
        if meta.get("regime"):
            regime, assumed = meta["regime"], False
    except Exception:
        pass
    market = {"regime": regime, "prices": {symbol: order["limit_price"]}, "earnings": {}}
    try:
        v = risk_calculator.validate_orders({"orders": [order]}, state, market, mode=modes.MODE)
    except Exception as e:  # 검증기를 못 불렀으면 통과로 꾸미지 않는다
        return {"verdict": "UNKNOWN", "violations": [f"검증기 호출 실패: {type(e).__name__}"], "regime": regime,
                "regime_assumed": assumed}
    v["regime_assumed"] = assumed
    return v


def build_message(day: str, sym: str, fills: list[dict], ind: dict, risk: dict, roster: list[dict], sheet_name: str) -> str:
    buy = next((f for f in fills if f["side"] == "BUY"), None)
    sell = next((f for f in fills if f["side"] == "SELL"), None)
    trades = []
    if not buy:
        trades.append(f"{status_tag('거부')} 매수 없음: 18 검증 판정 {risk.get('verdict')} 로 주문하지 않았습니다")
    else:
        trades.append(f"{status_tag('체결')} 09:31 매수 {sym} {buy['qty']}주 @ {buy['px']:.2f} (약 ${buy['qty'] * buy['px']:.2f})"
                      f" · 손절 {buy['stop']:.2f} · 목표 {buy['target']:.2f}")
    if sell and buy:
        pnl = (sell["px"] - buy["px"]) * sell["qty"]
        trades.append(f"{status_tag('체결')} 09:34 매도 {sym} {sell['qty']}주 @ {sell['px']:.2f} → 손익 {pnl:+.2f}달러 ({(sell['px'] / buy['px'] - 1) * 100:+.2f}%)")
    approved = risk.get("verdict") == "APPROVED"
    verdict = [f"{status_tag('승인' if approved else '거부')} 판정 {risk.get('verdict')} · 국면 {risk.get('regime')}"
               f"{' (저장된 값이 없어 가정)' if risk.get('regime_assumed') else ''}"]
    verdict += [f"위반: {v}" for v in risk.get("violations") or []]
    return compose(
        header(f"5분 재현 상세 보고 · {sym}", paper=True),
        f"주인님, 뉴욕 {day} 개장(09:30)부터 5분(1분봉 5개)을 재현한 결과입니다. 모의 운용이며 실제 주문은 없습니다.",
        section("리스크 검증 (18 위험 수문장, 실제 코드 실행)", *verdict),
        section("집행 내역", *trades),
        section("매매 근거 (사실 기준)",
                "전략 신호가 아닌 화면·체결·보고 흐름 점검용 연습 매매입니다 (둘째 봉 매수, 5분째 정리)",
                "아래 지표는 1분봉에서 계산한 사실이며 매수를 정당화하는 점수가 아닙니다",
                f"시가 {ind['open']} → 마지막 {ind['last']} ({ind['chg_pct']:+.2f}%), 고저 {ind['low']}~{ind['high']} (변동폭 {ind['range_pct']}%)",
                f"VWAP {ind['vwap']} · 마지막 가격은 VWAP {'위' if ind['above_vwap'] else '아래'}",
                f"첫 1분 거래량 {ind['first_bar_vol']:,} / 이후 평균 {ind['later_avg_vol']:,}"
                + (f" (약 {ind['vol_ratio']}배, 개장 직후 쏠림)" if ind["vol_ratio"] else ""),
                "주문 크기: 현금의 10%, 손절 -0.7% / 목표 +1.3% (손익비 1.86), 18 승인 시에만 체결"),
        section("에이전트별 역할 (이름 · 한 일 / 안 한 이유)",
                *[f"{r['id']} {r['name']}({r['role']}) · {r['status']} · {r['reason']}" for r in roster]),
        section("첨부", f"{sheet_name} (투자내역서·근거지표·리스크검증·에이전트 시트)"),
        "※ 과거 호가는 수집하지 않아 1분봉 기반 추정입니다.",
        disclaimer())


def build_roster() -> list[dict]:
    import dashboard
    out = []
    for a in dashboard.AGENTS:
        st, why = ROLE_NOTES.get(a["id"], ("미확인", "이번 재현에서 역할 기록이 없음"))
        out.append({"id": a["id"], "name": a["name"], "role": a["role"], "status": st, "reason": why})
    have = {x["id"] for x in out}
    for i, (nm, role) in EXTRA.items():          # 대시보드 목록에 없는 감시·서류 직원
        if i not in have:
            st, why = ROLE_NOTES[i]
            out.append({"id": i, "name": nm, "role": role, "status": st, "reason": why})
    return sorted(out, key=lambda x: x["id"])


def build_xlsx(day: str, sym: str, fills: list[dict], ind: dict, risk: dict, roster: list[dict], fees: dict | None = None, extra_sheets: list | None = None) -> bytes:
    import xlsx_writer
    buy = next((f for f in fills if f["side"] == "BUY"), None)
    head = ["시각(뉴욕)", "구분", "종목", "수량", "매수단가($)", "평단가($)", "매도단가($)", "금액($)", "실현손익($)", "손절가($)", "목표가($)", "비고"]
    rows = [head]
    for f in fills:
        isb = f["side"] == "BUY"
        rows.append([f["at"], "매수" if isb else "매도", sym, f["qty"], f["px"] if isb else "", buy["px"] if buy else f["px"],
                     "" if isb else f["px"], round(f["qty"] * f["px"], 2),
                     "" if isb or not buy else round((f["px"] - buy["px"]) * f["qty"], 2),
                     f.get("stop") or "", f.get("target") or "", f.get("note", "")])
    ev = [["항목", "값"]] + [[k, v] for k, v in [
        ("거래일(뉴욕)", day), ("종목", sym), ("시가", ind["open"]), ("마지막", ind["last"]), ("고가", ind["high"]), ("저가", ind["low"]),
        ("VWAP", ind["vwap"]), ("시가 대비 %", ind["chg_pct"]), ("변동폭 %", ind["range_pct"]),
        ("첫 1분 거래량", ind["first_bar_vol"]), ("이후 평균 거래량", ind["later_avg_vol"]),
        ("성격", "연습 매매(전략 신호 아님). 지표는 사실이며 점수가 아님"),
        ("호가", "과거 호가 미수집 — 1분봉 기반 추정")]]
    rk = [["항목", "값"], ["판정", risk.get("verdict")], ["국면", f"{risk.get('regime')}{' (가정)' if risk.get('regime_assumed') else ''}"],
          ["주식 비중(사후)", risk.get("post_equity_weight", "")], ["국면 상한", risk.get("regime_cap", "")]]
    rk += [["위반", v] for v in (risk.get("violations") or [])]
    ag = [["번호", "이름", "역할", "상태", "한 일 / 안 한 이유"]] + [[r["id"], r["name"], r["role"], r["status"], r["reason"]] for r in roster]
    return xlsx_writer.build([
        {"name": "투자내역서", "rows": rows, "widths": [12, 8, 8, 8, 13, 11, 13, 11, 13, 10, 10, 40], "money": [4, 5, 6, 7, 8, 9, 10], "qty": [3]},
        {"name": "근거지표", "rows": ev, "widths": [22, 60]},
        {"name": "리스크검증", "rows": rk, "widths": [18, 70]},
        {"name": "에이전트", "rows": ag, "widths": [6, 14, 22, 12, 100]},
    ] + list(extra_sheets or []))


def _futures_parts():
    """보유 선물이 있을 때만 (엑셀 시트, 글). 없으면 빈 값."""
    try:
        import common, futures_report
        st = common.load_state()
        if not st.get("futures"):
            return None, ""
        return futures_report.sheet(st), futures_report.message(st)
    except Exception:
        return None, ""


def send(day: str, sym: str, fills: list[dict], ind: dict, risk: dict, out_dir: Path) -> dict:
    """보고서를 만들고 텔레그램으로 글(여러 개로 나뉨)과 엑셀 파일을 보낸다. 실패하면 예외를 그대로 올린다."""
    import send_telegram
    roster = build_roster()
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"투자내역서_{sym}_{day}.xlsx"
    fut_sheet, fut_text = _futures_parts()
    path.write_bytes(build_xlsx(day, sym, fills, ind, risk, roster, extra_sheets=[fut_sheet] if fut_sheet else None))
    text = build_message(day, sym, fills, ind, risk, roster, path.name)
    if fut_text:
        text += "\n\n" + fut_text
    parts = send_telegram.send_telegram(text)
    info = send_telegram.send_document(path, compose(header("투자내역서", paper=True),
                                                     f"주인님, {sym} {day} 5분 모의 운용 투자내역서를 올립니다."))
    return {"message_parts": parts, "file": path.name, "file_info": info, "sent_at": datetime.now().isoformat(timespec="seconds")}
