"""ANIP 믿음의 결과를 채워 model_calibration 에 기록한다(엄격 인과).

belief 의 시작가 = 믿음 날짜 '이전' 마지막 일봉 종가, 끝가 = 그로부터 horizon_bars 번째 일봉 종가.
끝 봉이 아직 없으면(미래) 건너뛴다. y=1 if 끝가>시작가. 평가한 id 는 data/calibration_state.json 에 저장해 이중 집계를 막는다.
"""
from __future__ import annotations

import bisect
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

FAMILIES = ("claude", "gemini", "quant_core")
STATE_KEEP = 20000


def _parse_ts(s) -> float | None:
    try:
        return datetime.strptime(str(s)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _bars(data_dir: Path, sym: str, cache: dict):
    if sym not in cache:
        d = common.load_json(data_dir / "charts" / f"{sym}.json", {}) or {}
        rows = [r for r in (d.get("daily") or []) if isinstance(r, list) and len(r) >= 5]
        rows.sort(key=lambda r: r[0])
        cache[sym] = ([float(r[0]) for r in rows], [r[4] for r in rows])
    return cache[sym]


def _outcome(bars, ts: float, h: int):
    """(price_start, price_end) 또는 None(미경과·누락)."""
    times, closes = bars
    day0 = ts - ts % 86400
    i = bisect.bisect_left(times, day0) - 1          # 믿음 날짜 이전 마지막 봉
    if i < 0 or i + h >= len(closes):
        return None
    try:
        a, b = float(closes[i]), float(closes[i + h])
    except (TypeError, ValueError):
        return None
    if not (a > 0 and b > 0):
        return None
    return a, b


def _rows(hist: Path):
    try:
        with open(hist, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    yield r
    except OSError:
        return


def run(now=None, data_dir=None) -> dict:
    import model_calibration
    dd = Path(data_dir) if data_dir else common.DATA
    now_ts = (now.timestamp() if hasattr(now, "timestamp") else float(now)) if now is not None else datetime.now(timezone.utc).timestamp()
    st_path = dd / "calibration_state.json"
    state = common.load_json(st_path, {}) or {}
    done = list(state.get("done") or [])
    seen = set(done)
    cache: dict = {}
    fam = {f: {"n": 0, "brier_sum": 0.0, "pred_bps": 0.0, "real_bps": 0.0} for f in FAMILIES}
    skipped = 0
    for row in _rows(dd / "anip_bus" / "history.jsonl"):
        sym = str(row.get("symbol") or "").upper()
        for b in row.get("beliefs") or []:
            try:
                f = b["model_family"]
                ts = _parse_ts(b.get("ts_utc") or row.get("ts"))
                h = int(float(b["horizon_bars"]))
                p = float(b["p_up"])
                bid = f"{sym}|{b.get('ts_utc') or row.get('ts')}|{b.get('agent_id')}|{f}|{h}"
            except (KeyError, TypeError, ValueError):
                skipped += 1
                continue
            if f not in fam or ts is None or ts > now_ts or h < 1 or bid in seen or not sym:
                skipped += 1
                continue
            o = _outcome(_bars(dd, sym, cache), ts, h)
            if o is None:
                skipped += 1
                continue
            y = 1 if o[1] > o[0] else 0
            model_calibration.record(f, p, y, str(b.get("ts_utc") or ""))
            seen.add(bid)
            done.append(bid)
            s = fam[f]
            s["n"] += 1
            s["brier_sum"] += (min(max(p, 0.0), 1.0) - y) ** 2
            try:
                s["pred_bps"] += float(b.get("expected_return_bps") or 0.0)
            except (TypeError, ValueError):
                pass
            s["real_bps"] += (o[1] / o[0] - 1) * 1e4
    out_f = {}
    for f, s in fam.items():
        n = s["n"]
        out_f[f] = {"n": n, "brier": round(s["brier_sum"] / n, 5) if n else None,
                    "pred_bps_mean": round(s["pred_bps"] / n, 2) if n else None,
                    "real_bps_mean": round(s["real_bps"] / n, 2) if n else None}
    report = {"ts": datetime.fromtimestamp(now_ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "evaluated": sum(s["n"] for s in fam.values()), "skipped": skipped, "families": out_f}
    common.save_json(st_path, {"done": done[-STATE_KEEP:]})
    common.save_json(dd / "calibration_report.json", report)
    return report


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False))
