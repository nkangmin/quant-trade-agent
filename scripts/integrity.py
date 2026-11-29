"""장부 점검과 하루 백업. 이상이 있으면 알리고, 장부를 스스로 고치지는 않는다.

  python scripts/integrity.py        점검하고 data/backups/<날짜>/ 에 장부를 복사한다 (30일 보관)
"""
from __future__ import annotations

import shutil
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
from common import load_json, save_json  # noqa: E402
from safety import notify  # noqa: E402

KEEP_DAYS = 30
FILES = ("portfolio_state.json", "shadow_state.json", "scorecard.json", "trade_log.jsonl", "lessons_learned.json", "experiments.jsonl")


def problems(state: dict, last_equity: float | None = None) -> list[str]:
    out = []
    if float(state.get("cash_usd") or 0) < -0.01:
        out.append(f"현금이 음수입니다: {state.get('cash_usd'):.2f}")
    for t, p in (state.get("positions") or {}).items():
        qty, avg, stop = float(p.get("qty") or 0), float(p.get("avg_price") or 0), float(p.get("stop_loss") or 0)
        if qty <= 0 or avg <= 0:
            out.append(f"{t}: 수량 또는 평단이 0 이하입니다")
        if not stop:
            out.append(f"{t}: 손절가가 없습니다")
        elif stop >= avg * 1.2:
            out.append(f"{t}: 손절가가 평단보다 20% 넘게 높습니다 (입력 오류 의심)")
    now = common.equity(state, state.get("last_prices"))
    if last_equity and abs(now / last_equity - 1) > 0.2:
        out.append(f"평가자산이 직전 기록보다 {now / last_equity - 1:+.0%} 달라졌습니다")
    return out


def backup(day: str | None = None, root: Path | None = None) -> Path:
    root = root or common.DATA / "backups"
    folder = root / (day or date.today().isoformat())
    folder.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        src = common.DATA / name
        if src.is_file():
            shutil.copy2(src, folder / name)
    old = sorted(p for p in root.iterdir() if p.is_dir() and len(p.name) == 10)[:-KEEP_DAYS]
    for p in old:
        shutil.rmtree(p, ignore_errors=True)
    return folder


def run(send=None) -> dict:
    rows = load_json(common.DATA / "scorecard.json", []) or []
    found = problems(common.load_state(), rows[-1]["equity"] if rows else None)
    folder = backup()
    result = {"date": date.today().isoformat(), "problems": found, "backup": folder.name}
    save_json(common.DATA / "integrity.json", result)
    if found:
        (send or notify)("⚠️ 주인님, 장부 점검에서 이상을 발견했습니다.\n" + "\n".join(f"▸ {x}" for x in found))
    return result


if __name__ == "__main__":
    common.load_env()
    print(run())
