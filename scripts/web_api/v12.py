"""V12 읽기 전용 패널 자료: 알파랩 V5(S1~S8), 전진검증 Day k/60, 위험 진단. 파일을 읽기만 하고 판정을 바꾸지 않는다."""
from __future__ import annotations

import math
from pathlib import Path

from web_api import v14_panels

WINDOW = 60
SLEEVES = tuple(f"S{i}" for i in range(1, 9))


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _get(o, *keys):
    for k in keys:
        o = o.get(k) if isinstance(o, dict) else None
    return o


def _perf(p) -> dict:
    return {k: _num(_get(p, k)) for k in ("cagr", "sharpe", "mdd")}


def alpha(doc) -> dict | None:
    hyps = _get(doc, "hypotheses")
    if not isinstance(hyps, dict):
        return None
    rows = []
    for key in SLEEVES:
        h = hyps.get(key)
        if not isinstance(h, dict):
            continue
        passed = _get(h, "gauntlet", "passed")
        verdict = "skipped" if h.get("skipped") else "pass" if passed is True else "rejected" if passed is False else "unknown"
        reasons = _get(h, "gauntlet", "reasons")
        rows.append({"id": key, "hid": h.get("hid"), "name": h.get("name"), "verdict": verdict,
                     "real": _perf(_get(h, "cost_tables", "tiered", "1")), "harsh": _perf(_get(h, "cost_tables", "harsh", "1")),
                     "reasons": ", ".join(map(str, reasons)) if isinstance(reasons, list) else str(h.get("reason") or "")})
    return {"ts": doc.get("ts"), "holdout_note": doc.get("holdout_note"), "rows": rows} if rows else None


def forward(path: Path) -> dict:
    out = {"day": 0, "of": WINDOW, "status": None, "last_date": None, "error": None,
           "e_value": None, "e_max": None, "e_threshold": None}
    rows = []
    try:
        import forward_tracker as ft
        rows = ft.verify(path)
        if rows:
            board = ft.scoreboard(rows)
            out.update(day=board["window"], status=board["status"], last_date=rows[-1]["date"])
    except Exception as e:  # noqa: BLE001  깨진 장부는 '장부 오류'로 보인다(빈 장부로 대신하지 않는다)
        out.update(day=None, status="장부 오류", error=type(e).__name__)
        return out
    if rows:
        try:  # 진단용: e-값 계산 실패는 장부 오류가 아니다
            import evalue_report
            e = evalue_report.report(rows)
            out.update(e_value=_num(e["e_value"]), e_max=_num(e["e_max"]), e_threshold=e["threshold"])
        except Exception:  # noqa: BLE001
            pass
    return out


def _worst(values: dict):
    found = [(v, k) for k, v in values.items() if _num(v) is not None]
    return max(found) if found else (None, None)


def risk(doc) -> dict:
    """진단 띠: 종목 중 가장 큰 값. 값이 없으면 None."""
    diag = _get(doc, "diagnostics")
    diag = diag if isinstance(diag, dict) else {}
    pairs = {}
    for sym, models in (diag.get("tail_dependence") or {}).items():
        for row in (models if isinstance(models, dict) else {}).values():
            v = _num(_get(row, "lambda_L"))
            if v is not None:
                label = f"{sym}·{row.get('with')}"
                pairs[label] = max(v, pairs.get(label, v))
    out = {"ts": _get(doc, "ts")}
    for name, values in (("lambda_l", pairs), ("jump", diag.get("jump_ratio")), ("conformal", diag.get("conformal_width"))):
        v, who = _worst(values if isinstance(values, dict) else {})
        out[name] = None if v is None else {"value": v, "symbol": who}
    cushion = diag.get("drawdown_cushion")
    out["cushion"] = ({"multiplier": _num(cushion.get("multiplier")), "drawdown": _num(cushion.get("drawdown"))}
                      if isinstance(cushion, dict) and cushion.get("available") else None)
    return out


def build(data: Path, read) -> dict:
    return {"alpha": alpha(read(data / "research" / "alpha_lab_v5_result.json")),
            "forward": forward(data / "research" / "forward_ledger.jsonl"),
            "risk": risk(read(data / "portfolio_opt.json")),
            **v14_panels.build(data)}
