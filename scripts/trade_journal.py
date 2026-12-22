"""일간 매매일지: 체결·거부를 초 단위 시각으로 data/trade_log.jsonl 에 남기고 엑셀로 만든다.

  python scripts/trade_journal.py [--date YYYY-MM-DD]      날짜는 뉴욕 거래일. data/journal/ 에 .xlsx 저장
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import xlsx_writer  # noqa: E402

KST = timezone(timedelta(hours=9))
NY = ZoneInfo("America/New_York")
FMT = "%Y-%m-%d %H:%M:%S"


def log_path() -> Path:
    return common.DATA / "trade_log.jsonl"


def view_path() -> Path:
    """사이트가 읽는 매매일지. 시연 재현 중에는 시연 전용 파일(data/replay/demo_trade_log.jsonl)을 보여준다."""
    try:
        name = json.loads((log_path().parent / "replay_active.json").read_text(encoding="utf-8")).get("journal")
    except (OSError, ValueError, AttributeError):
        name = None
    return log_path().parent / "replay" / name if name == "demo_trade_log.jsonl" else log_path()


def trade_date(now: datetime | None = None) -> str:
    """뉴욕 날짜. 한국 시간으로 자정을 넘기는 미국 정규장이 하루로 묶인다."""
    return (now or datetime.now(timezone.utc)).astimezone(NY).date().isoformat()


def record(entry: dict, now: datetime | None = None) -> None:
    """기록 실패가 주문 흐름을 막지 않게 예외를 삼키고 stderr 에 남긴다."""
    try:
        now = now or datetime.now(timezone.utc)
        row = {"date": trade_date(now), "time_kst": now.astimezone(KST).strftime(FMT),
               "time_ny": now.astimezone(NY).strftime(FMT), "book": "모의" if common.is_paper() else "실전", **entry}
        p = log_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as e:  # noqa: BLE001
        print(f"[journal] 매매일지 기록 실패: {e}", file=sys.stderr)


# ---------------------------------------------------------------- 출처·무효화 규칙·체결 비용(TCA)
META_KEYS = ("pod", "model_family", "falsification_trigger", "falsification_rule", "decision_price", "arrival_price")
RULE_NUMBERS = ("price_below", "price_above", "bocpd_above", "vix_above", "vix_term_ratio_above",
                "absorption_above", "toxicity_above")
BRIEF_MAX_AGE = timedelta(days=5)


def tca_log_path() -> Path:
    return log_path().parent / "tca_log.jsonl"


def clean_rule(rule) -> dict:
    """falsification_rule 에서 허용한 키·값만 남긴다. 숫자는 유한한 값, until 은 YYYY-MM-DD."""
    out = {}
    for k, v in (rule.items() if isinstance(rule, dict) else []):
        if k in RULE_NUMBERS and isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            out[k] = v
        elif k == "until" and isinstance(v, str) and len(v) == 10:
            try:
                datetime.strptime(v, "%Y-%m-%d")
            except ValueError:
                continue
            out[k] = v
    return out


def _price(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v > 0 else None


def _brief_row(symbol: str) -> dict:
    """신선한 anip_brief 의 종목 행. 없거나 낡았거나 깨졌으면 {}."""
    try:
        doc = json.loads((log_path().parent / "anip_brief.json").read_text(encoding="utf-8"))
        ts = datetime.strptime(str(doc["ts"])[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - ts > BRIEF_MAX_AGE:
            return {}
        row = doc["symbols"].get(symbol)
        return row if isinstance(row, dict) else {}
    except Exception:  # noqa: BLE001  부가 정보
        return {}


def provenance(order: dict, symbol: str, market_price=None) -> dict:
    """주문에 붙일 META_KEYS. 주문 값이 우선이고 빈 곳만 anip_brief 로 채운다. 실패해도 예외를 내지 않는다.
    decision_price 가 없으면 원래 지정가, arrival_price 가 없으면 집행 시점 시세(market_price)다."""
    try:
        import modes
        row = _brief_row(str(symbol).upper())
        side = str(order.get("side", "")).upper()
        # 매도 주문의 믿음 무효화 규칙은 새로 만들지 않는다(포지션을 여는 쪽에만 뜻이 있다)
        src = row if side == "BUY" or order.get("opening") else {}
        family = order.get("model_family") or src.get("model_family") or "+".join(src.get("families_present") or [])
        out = {"pod": order.get("pod") or modes.get_pod(),
               "model_family": str(family) if family else None,
               "falsification_trigger": str(order.get("falsification_trigger") or src.get("falsification_trigger") or "")[:400] or None,
               "falsification_rule": clean_rule(order.get("falsification_rule")) or clean_rule(src.get("falsification_rule")) or None,
               "decision_price": _price(order.get("decision_price")) or _price(order.get("limit_price")),
               "arrival_price": _price(order.get("arrival_price")) or _price(market_price)}
        return {k: v for k, v in out.items() if v is not None}
    except Exception as e:  # noqa: BLE001
        print(f"[journal] 출처 기록 실패: {e}", file=sys.stderr)
        return {}


def log_tca(symbol: str, side: str, qty: float, fill_price: float, meta: dict) -> None:
    """decision_price 가 있는 체결의 실행 부족분을 tca_log.jsonl 에 한 줄 남긴다. 실패해도 주문을 막지 않는다."""
    try:
        decision, fill = _price(meta.get("decision_price")), _price(fill_price)
        if decision is None or fill is None or not qty > 0:
            return
        from quant_core import execution_tca
        arrival = _price(meta.get("arrival_price")) or decision
        r = execution_tca.implementation_shortfall(decision, arrival, [(float(qty), fill)], fill, side=side.lower())
        row = {"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "symbol": symbol, "side": side, "qty": qty,
               "pod": meta.get("pod"), "model_family": meta.get("model_family"), "decision_price": decision,
               "arrival_price": arrival, "fill_price": fill,
               **{f"{k}_bps": round(r[k], 4) for k in ("delay", "spread", "impact", "timing")},
               "total_tca_bps": round(r["total_bps"], 4)}
        p = tca_log_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as e:  # noqa: BLE001
        print(f"[journal] TCA 기록 실패: {e}", file=sys.stderr)


def dates(path: Path | None = None) -> list[str]:
    """기록이 있는 거래일(오래된 것부터)."""
    found = set()
    try:
        with open(path or log_path(), encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line).get("date")
                except (ValueError, AttributeError):
                    continue
                if d:
                    found.add(d)
    except OSError:
        pass
    return sorted(found)


def load(date: str, path: Path | None = None) -> list[dict]:
    out = []
    try:
        with open(path or log_path(), encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("date") == date:
                    out.append(r)
    except OSError:
        pass
    return out


SIDE_KO = {"BUY": "매수", "SELL": "매도"}


def decisions() -> list[list]:
    """오늘 에이전트들이 무엇을 보고 왜 그렇게 정했는지. 매매가 없는 날에도 일지에 남는다."""
    j = common.load_json(common.DATA / "debate_log.json", {}) or {}
    steps = ((j.get("trade_mode") or {}).get("steps")) or {}
    rows = [["에이전트", "판단 요약", "대상·결정"]]
    for key in sorted(steps):
        d = steps[key] if isinstance(steps[key], dict) else {}
        text = d.get("reason") or d.get("bull_case") or d.get("bear_case") or d.get("lesson") or d.get("hedge_trigger") or ""
        what = d.get("orders", d.get("top_picks", d.get("avoid", d.get("votes", d.get("verdict", d.get("regime", ""))))))
        rows.append([key[:2], text, what if isinstance(what, str) else json.dumps(what, ensure_ascii=False)])
    return rows


def strategy_rows(state: dict) -> list[list]:
    import letter
    prices = state.get("last_prices", {})
    rows = [["종목코드", "전략", "매수일", "수량", "평단($)", "현재가($)", "평가손익($)", "손절가($)", "목표가($)", "예상 매도 시기", "보유 근거"]]
    for t, p in (state.get("positions") or {}).items():
        px = float(prices.get(t, p["avg_price"]))
        rows.append([t, letter.STYLE_KO[letter.modes.position_mode(p)], p.get("opened"), p["qty"], round(p["avg_price"], 4), px,
                     round((px - p["avg_price"]) * p["qty"], 2), p.get("stop_loss"), p.get("target"), letter.exit_plan(p), p.get("reason") or "기록 없음"])
    if len(rows) == 1:
        rows.append(["-", "보유 없음"])
    return rows


def build_xlsx(date: str, state: dict) -> bytes:
    rows = load(date)
    trades = [["체결시각(한국)", "체결시각(뉴욕)", "종목코드", "종목명", "구분", "상태", "수량", "가격($)", "금액($)",
               "실현손익($)", "수수료($)", "손절가($)", "목표가($)", "투자모드", "장부", "집행방식", "근거·사유"]]
    for r in rows:
        trades.append([r.get("time_kst"), r.get("time_ny"), r.get("ticker"), common.NAMES.get(r.get("ticker"), ""),
                       SIDE_KO.get(r.get("side"), r.get("side")), r.get("status", "체결"), r.get("qty"), r.get("price"),
                       r.get("amount"), r.get("realized_pnl"), r.get("fee"), r.get("stop_loss"), r.get("target"), r.get("mode"),
                       r.get("book"), r.get("method"), r.get("reason")])
    if not rows:
        trades.append(["-", "-", "-", "매매 없음", "-", "-", 0, 0, 0, None, None, None, None, None, None, None,
                       "이 거래일에는 체결·거부 기록이 없습니다(주문 0건). 이유는 '판단기록' 시트를 보세요."])
    done = [r for r in rows if r.get("status", "체결") == "체결"]
    total = lambda side: round(sum(r.get("amount") or 0 for r in done if r.get("side") == side), 2)   # noqa: E731
    prices = state.get("last_prices", {})
    eq = common.equity(state, prices) if state.get("positions") is not None else 0
    summary = [["항목", "값"], ["거래일(뉴욕)", date], ["작성시각(한국)", datetime.now(KST).strftime(FMT)],
               ["매수 체결 건수", sum(r.get("side") == "BUY" for r in done)], ["매도 체결 건수", sum(r.get("side") == "SELL" for r in done)],
               ["매수 금액($)", total("BUY")], ["매도 금액($)", total("SELL")],
               ["실현손익 합계($)", round(sum(r.get("realized_pnl") or 0 for r in done), 2)],
               ["거부·접수 건수", len(rows) - len(done)], ["수수료·세금성 비용 합계($)", round(sum(r.get("fee") or 0 for r in done), 4)],
               ["총손익($, 비용 반영)", round(eq - float(state.get("initial_capital", eq)), 2)], ["총 평가자산($)", round(eq, 2)], ["예수금($)", round(float(state.get("cash_usd", 0)), 2)]]
    if not rows:
        summary.append(["비고", "이 날짜에 기록된 매매가 없습니다"])
    holds = [["종목코드", "종목명", "수량", "평단($)", "현재가($)", "평가금액($)", "평가손익($)", "손절가($)"]]
    for t, p in (state.get("positions") or {}).items():
        px = float(prices.get(t, p["avg_price"]))
        holds.append([t, common.NAMES.get(t, ""), p["qty"], round(p["avg_price"], 4), px, round(px * p["qty"], 2),
                      round((px - p["avg_price"]) * p["qty"], 2), p.get("stop_loss")])
    return xlsx_writer.build([
        {"name": "매매일지", "rows": trades, "widths": [20, 20, 10, 20, 7, 8, 9, 11, 12, 12, 10, 10, 10, 10, 12, 22, 50],
         "money": [7, 8, 9, 11, 12], "qty": [6, 10]},
        {"name": "스윙·장기 보유", "rows": strategy_rows(state), "widths": [10, 9, 12, 8, 11, 11, 12, 10, 10, 40, 60],
         "money": [4, 5, 6, 7, 8], "qty": [3]},
        {"name": "요약", "rows": summary, "widths": [22, 34]},
        {"name": "보유종목", "rows": holds, "widths": [10, 22, 8, 11, 11, 13, 13, 10], "money": [3, 4, 5, 6, 7], "qty": [2]},
        {"name": "판단기록", "rows": decisions(), "widths": [10, 90, 60]},
    ])


def save(date: str | None = None, state: dict | None = None) -> Path:
    date = date or trade_date()
    state = state if state is not None else common.load_state()
    p = common.DATA / "journal" / f"매매일지_{date}.xlsx"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(build_xlsx(date, state))
    return p


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    a = ap.parse_args(argv)
    common.load_env()
    if a.date:
        datetime.strptime(a.date, "%Y-%m-%d")
    print(save(a.date))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
