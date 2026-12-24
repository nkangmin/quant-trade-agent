"""전진검증 장부의 e-값 보고(읽기 전용). 진단용이며 승격·주문 근거가 아니다.

x_t = H0014 순수익 - T-bill (기록 1건 = 1관측). H0: 조건부 평균 <= 0.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import forward_tracker as ft  # noqa: E402
from quant_core.anytime_valid import e_process  # noqa: E402


def report(rows: list, alpha: float = 0.05) -> dict:
    try:
        e = e_process([r["h0014"]["net"] - r["tbill"] for r in rows])
    except ValueError as exc:  # bound 를 사후에 바꾸지 않고 판정 불가로 알린다
        return {"records": len(rows), "e_value": None, "e_max": None, "threshold": 1 / alpha,
                "rejects_h0": False, "error": str(exc)}
    top = float(e.max()) if e.size else 1.0
    return {"records": len(rows), "e_value": float(e[-1]) if e.size else 1.0, "e_max": top,
            "threshold": 1 / alpha, "rejects_h0": top >= 1 / alpha}


if __name__ == "__main__":
    print(json.dumps(report(ft.verify()), ensure_ascii=False, indent=1))
