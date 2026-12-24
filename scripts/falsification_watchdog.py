"""가설 무효화 감시: 포지션의 falsification_rule 을 시세·텔레메트리·미시구조로 결정론 판정한다(LLM·네트워크·주문 없음).

규칙 키(하나라도 참이면 무효화): price_below, price_above, bocpd_above, vix_above, vix_term_ratio_above, absorption_above,
toxicity_above(vpin). until("YYYY-MM-DD", 뉴욕 날짜)은 규칙의 유효기한이다. 지나면 판정하지 않고 경보만 남긴다.
가격 조건은 방향을 따른다: 롱(현물·선물 BUY)은 price_below, 선물 SHORT 는 price_above 만 본다.
diagnostics(portfolio_opt.json 의 꼬리의존·점프·컨포멀 폭)는 선택 입력이며 '축소 검토' 경보만 낸다(청산 신호 없음).
자료가 없거나 오래되면 경보만 남기고 청산하지 않는다. 청산은 session 이 기존 모의 장부 청산 경로로 한다.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timezone

import common
import microstructure
from safety import NY

EXIT_REASON = "가설 무효화(Falsification Trigger)"
TELEMETRY_MAX_AGE_SEC = 4 * 3600      # 가장 긴 라운드 간격(장기 180분)보다 조금 길게
MICRO_MAX_AGE_SEC = 15 * 60
MAX_ALERTS = 200
DIAG_MAX_AGE_SEC = 24 * 3600
# 검토 경보 문턱(실데이터로 보정하지 않은 값)
TAIL_LAMBDA_ALERT = 0.5
JUMP_RATIO_ALERT = 0.25
CONFORMAL_WIDTH_ALERT = 0.10
PRICE_KEYS = ("price_below", "price_above")
MARKET_KEYS = {"bocpd_above": ("bocpd_change_prob",), "vix_above": ("vix", "close"),
               "vix_term_ratio_above": ("vix_term_ratio",), "absorption_above": ("rmt", "absorption_ratio")}


def _num(x) -> float | None:
    if isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def _fresh(ts, now: datetime, max_age: float) -> bool:
    try:
        t = datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        return False
    return abs((now - t).total_seconds()) <= max_age


def _dig(doc, path: tuple) -> float | None:
    for k in path:
        doc = doc.get(k) if isinstance(doc, dict) else None
    return _num(doc)


def _check(pos: dict, short: bool, price, telemetry, metrics, now: datetime) -> tuple[list[str], list[str], list[str]]:
    """(참인 조건, 자료가 없거나 오래된 조건, 규칙 없음·해석 불가 사유)."""
    rule = pos.get("falsification_rule")
    if not isinstance(rule, dict) or not rule:
        return [], [], ["기계 판정 규칙 없음"]
    until = rule.get("until")
    if until is not None:
        try:
            last = date.fromisoformat(str(until))
        except ValueError:
            return [], ["until 형식 오류"], []
        if now.astimezone(NY).date() > last:
            return [], [f"규칙 유효기한 {last.isoformat()} 만료"], []
    hit, stale, bad = [], [], []
    px = _num(price)
    px = px if px is not None and px > 0 else None
    if px is None:
        stale.append("시세 없음")
    side_key = PRICE_KEYS[1] if short else PRICE_KEYS[0]
    usable = 0
    for key in (*PRICE_KEYS, *MARKET_KEYS, "toxicity_above"):
        if rule.get(key) is None:
            continue
        limit = _num(rule[key])
        if limit is None:
            bad.append(f"{key} 값 해석 불가")
            continue
        if key in PRICE_KEYS:
            if key != side_key:
                bad.append(f"{key} 는 {'SHORT' if short else 'LONG'} 방향의 무효화 조건이 아님")
                continue
            usable += 1
            if px is not None and (px > limit if short else px < limit):
                hit.append(f"{key} {limit:g}")
            continue
        usable += 1
        if key == "toxicity_above":
            m = metrics if isinstance(metrics, dict) else {}
            value = _num(m.get("vpin")) if _fresh(m.get("trade_ts"), now, MICRO_MAX_AGE_SEC) else None
        else:
            t = telemetry if isinstance(telemetry, dict) else {}
            value = _dig(t, MARKET_KEYS[key]) if _fresh(t.get("ts"), now, TELEMETRY_MAX_AGE_SEC) else None
        if value is None:
            stale.append(f"{key} 자료 없음·오래됨")
        elif value > limit:
            hit.append(f"{key} {limit:g}")
    if not usable and not bad:
        bad.append("판정 가능한 조건 없음")
    return hit, stale, bad


def _diag_warnings(diag: dict, sym: str, held) -> list[str]:
    """보유 종목의 진단 값이 문턱을 넘은 사유. 값이 없으면 아무것도 내지 않는다."""
    out = []
    for name, row in ((diag.get("tail_dependence") or {}).get(sym) or {}).items():
        lam = _num((row or {}).get("lambda_L"))
        if lam is not None and lam > TAIL_LAMBDA_ALERT and row.get("with") in held:
            out.append(f"하방 꼬리의존({name}) {lam:.2f} with {row['with']}")
    for key, limit, label in (("jump_ratio", JUMP_RATIO_ALERT, "점프 비율"),
                              ("conformal_width", CONFORMAL_WIDTH_ALERT, "컨포멀 구간 폭")):
        v = _num((diag.get(key) or {}).get(sym))
        if v is not None and v > limit:
            out.append(f"{label} {v:.2f}")
    return out


def evaluate(state: dict, prices: dict, telemetry: dict | None = None, micro: dict | None = None,
             now: datetime | None = None, diagnostics: dict | None = None) -> dict:
    """순수 함수. state 의 현물 positions 와 futures 를 판정해 {"exits": {종목: 사유}, "alerts": [...]} 를 돌려준다.
    시세가 없는 종목은 다른 조건이 참이어도 청산 신호를 내지 않는다. micro 는 {종목: microstructure 지표}."""
    now = now or datetime.now(timezone.utc)
    ts = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    items = [(t, p, False) for t, p in (state.get("positions") or {}).items()]
    items += [(f.get("symbol"), f, f.get("side") == "SELL") for f in state.get("futures") or [] if isinstance(f, dict)]
    exits, alerts = {}, []
    for sym, pos, short in items:
        def add(kind: str, reason: str, action: str = "alert_only", rule=None):
            alerts.append({"ts": ts, "symbol": sym, "kind": kind, "reason": reason, "rule": rule, "action": action})
        try:
            rule = pos.get("falsification_rule")
            price = _num((prices or {}).get(sym))
            hit, stale, bad = _check(pos, short, price, telemetry, (micro or {}).get(sym), now)
            if hit:
                priced = price is not None and price > 0
                if priced:
                    exits[sym] = EXIT_REASON
                add("breach", " · ".join(hit), "exit_signal" if priced else "alert_only", rule)
            if stale:
                add("stale", " · ".join(stale), rule=rule)
            if bad:
                text = pos.get("falsification_trigger")
                add("no_rule", " · ".join(bad) + (f" (서술: {str(text)[:200]})" if text else ""), rule=rule)
        except Exception as e:  # noqa: BLE001  한 포지션의 잘못된 자료가 나머지 판정을 막지 않는다
            add("stale", f"판정 오류: {type(e).__name__}")
    held = state.get("positions") or {}                 # 진단 경보는 현물 롱만
    for sym in held if isinstance(diagnostics, dict) else ():
        try:
            found = _diag_warnings(diagnostics, sym, held)
        except (AttributeError, TypeError):
            continue
        if found:
            alerts.append({"ts": ts, "symbol": sym, "kind": "diagnostic", "rule": None, "action": "alert_only",
                           "reason": "축소 검토: " + " · ".join(found)})
    return {"exits": exits, "alerts": alerts}


def record(alerts: list[dict]) -> None:
    """data/watchdog_alerts.json 에 덧붙인다. 같은 날 같은 (종목, 종류, 사유)는 한 번만 남긴다."""
    path = common.DATA / "watchdog_alerts.json"
    doc = common.load_json(path, {})
    rows = doc.get("alerts") if isinstance(doc, dict) else None
    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    key = lambda r: (str(r.get("ts"))[:10], r.get("symbol"), r.get("kind"), r.get("reason"))   # noqa: E731
    seen = {key(r) for r in rows}
    new = [a for a in alerts if key(a) not in seen]
    if new:
        common.save_json(path, {"ts": new[-1]["ts"], "alerts": (rows + new)[-MAX_ALERTS:]})


def run(state: dict, prices: dict, now: datetime | None = None) -> dict:
    """저장된 텔레메트리·미시구조를 읽어 판정하고 경보를 남긴다. 반환: {종목: 청산 사유}."""
    try:
        telemetry = common.load_json(common.DATA / "telemetry.json", None)
    except (OSError, ValueError):
        telemetry = None
    micro = {t: microstructure.load(t, common.DATA) for t in (state.get("positions") or {})}
    now = now or datetime.now(timezone.utc)
    try:
        doc = common.load_json(common.DATA / "portfolio_opt.json", None)
        diag = doc.get("diagnostics") if _fresh(doc.get("ts"), now, DIAG_MAX_AGE_SEC) else None
    except (OSError, ValueError, AttributeError):
        diag = None
    out = evaluate(state, prices, telemetry, micro, now, diag)
    try:
        record(out["alerts"])
    except Exception as e:  # noqa: BLE001  경보 저장 실패가 청산 신호를 버리지 않는다
        print("감시 경보 저장 실패:", type(e).__name__, flush=True)
    return out["exits"]
