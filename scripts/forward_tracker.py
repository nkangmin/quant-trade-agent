"""모의 전진검증 기록기 (docs/quant_research/paper_forward_protocol.md). 주문 없음, 로컬 자료만.

  python scripts/forward_tracker.py record|verify|status
장부 data/research/forward_ledger.jsonl 은 추가 전용 SHA-256 해시 사슬. 깨지면 멈추고 새로 만들지 않는다.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import sys
import zlib
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import quant_alpha_lab_v3 as v3  # noqa: E402
import scorecard  # noqa: E402
from safety import NY  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "data" / "research" / "forward_ledger.jsonl"
V5 = ROOT / "data" / "research" / "alpha_lab_v5_result.json"
FROZEN = "55152aa890ec215ddf9303a9e75ce0afe929c4938211eca45a048560f4095a27"  # 프로토콜의 코드 동결 해시
START = "2026-12-21"
GENESIS = "0" * 64
FUT = v3.OVERLAY_FUT
PROXY = tuple(v3.ETF_PROXY[c] for c in FUT)
WINDOW, STEP = 60, 5
DAY_LOSS, MARGIN, MDD = -0.028, 0.60, 0.15


class LedgerError(RuntimeError):
    pass


class Refused(RuntimeError):
    """기록하지 않는 정상 거절(자료 지연·시작 전)."""


def _hash(rec: dict) -> str:
    body = {k: v for k, v in rec.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def verify(path: Path = LEDGER) -> list:
    """사슬을 검사해 기록 목록을 돌려준다(공유 잠금: 쓰는 중인 장부를 손상으로 읽지 않는다)."""
    if not path.parent.is_dir():
        return _verify(path)
    with _lock(path, fcntl.LOCK_SH):
        return _verify(path)


def _verify(path: Path) -> list:
    """잠금 없는 검사(record 는 배타 잠금 안에서 이것을 부른다). head·started 는 삭제·꼬리 잘림을 잡는다."""
    head = path.with_suffix(".head")
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if text and not text.endswith("\n"):
        raise LedgerError("마지막 줄이 잘림")
    rows, prev, last = [], GENESIS, ""
    for n, line in enumerate(text.splitlines(), 1):
        try:
            r = json.loads(line)
            ok = r["hash"] == _hash(r) and r["prev"] == prev and r["date"] > last
        except (ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            raise LedgerError(f"{n}번째 줄 손상 또는 사슬 끊김")
        rows.append(r)
        prev, last = r["hash"], r["date"]
    first_crash = len(rows) == 1 and not path.with_suffix(".started").exists()  # 첫 줄 뒤 head 쓰기 전 중단
    if rows and not head.exists() and not first_crash:
        raise LedgerError("head 파일이 없음(삭제 의심). 백업에서 복구해야 한다")
    if not rows and path.with_suffix(".started").exists():
        raise LedgerError("기록을 시작한 장부가 사라짐(장부·head 삭제 의심). 백업에서 복구해야 한다")
    if head.exists():
        try:
            cnt, h = head.read_text().split()
            ok = 0 < int(cnt) <= len(rows) and rows[int(cnt) - 1]["hash"] == h
        except ValueError:
            ok = False
        if not ok:
            raise LedgerError("head 와 불일치(장부 삭제·잘림 의심). 백업에서 복구해야 한다")
    return rows


@contextmanager
def _lock(path: Path, mode: int = fcntl.LOCK_EX):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "a") as f:
        fcntl.flock(f, mode)
        yield


def completed_date(now: datetime) -> date:
    """마감(뉴욕 17:00)이 지난 가장 최근 거래일."""
    d = now.astimezone(NY)
    if d.hour < 17:
        d -= timedelta(days=1)
    while not scorecard.trading_day(d):
        d -= timedelta(days=1)
    return d.date()


def _load(name: str, kind: str):
    import cross_asset_data as cxd
    p = cxd.BASE / kind / f"{name}_.csv.gz"
    return cxd.load(name, kind), datetime.fromtimestamp(p.stat().st_mtime, NY)


def _gaps(cal) -> list:
    """달력 첫날~끝날 사이 거래일인데 원천에 일봉이 없는 날. 그 구간 수익은 다음 행 하나에 합쳐진다."""
    have = {x.date() for x in cal}
    days = (cal[0] + timedelta(days=i) for i in range(1, (cal[-1] - cal[0]).days))
    return [str(d.date()) for d in days if d.date() not in have
            and scorecard.trading_day(datetime(d.year, d.month, d.day, 12, tzinfo=NY))]


def _panel(day: date, loader):
    """day 까지의 종가(SPY 달력). day 행이 없거나 마감 전에 받은 파일이면 거절."""
    close_at = datetime(day.year, day.month, day.day, 17, tzinfo=NY)
    frames, stale = {}, []
    wanted = [(n, "cme_futures") for n in (*FUT, "IRX")] + [(n, "cross_asset") for n in dict.fromkeys((*PROXY, "SPY", "QQQ"))]
    for name, kind in wanted:
        try:
            df, got = loader(name, kind)
        except (OSError, ValueError, EOFError, zlib.error) as e:
            stale.append(f"{name}:{type(e).__name__}")
            continue
        df = v3.normalize_frame(df)
        df = None if df is None else df[df.index <= pd.Timestamp(day)]
        if df is None or df.empty or df.index[-1].date() != day or not np.isfinite(df["close"].iloc[-1]) or got < close_at:
            stale.append(f"{name}:{'없음' if df is None or df.empty else df.index[-1].date()}")
        else:
            frames[name] = df
    if stale:
        raise Refused(f"자료 지연: {day} 마감 자료 없음 ({', '.join(stale[:5])}{' …' if len(stale) > 5 else ''})")
    cal = frames["SPY"].index[frames["SPY"]["close"].notna()]
    C = pd.DataFrame({n: v3.aligned_close(d, cal) for n, d in frames.items()}, index=cal)
    if len(C) < v3.WINDOW + 2 or C.iloc[-2:].isna().any().any():
        raise Refused("이력 부족 또는 직전 종가 결측")
    return C


def _book(prev: dict | None, C: pd.DataFrame, names, rf: np.ndarray, fut: bool, mrate, start: int) -> dict:
    """start..오늘의 장부. 결정 i → i+1 종가 체결 → i+2 부터 수익 (v3.sim_book 과 같은 계산).
    빠진 날은 마지막 target 그대로 하루씩 반영하고, 새 결정은 오늘만 한다(소급 결정 없음)."""
    days = [str(x.date()) for x in C.index]
    t, m = len(days) - 1, len(names)
    P = C[list(names)].to_numpy(float)
    held = np.array(prev["held_after"]) if prev else np.zeros(m)
    pending = list(prev["pending"]) if prev else []
    fills, daily, costs, margins = {}, [], [], []
    for k in range(start, t + 1):
        turn = 0.0
        while pending and pending[0]["date"] <= days[k - 2]:
            d = pending.pop(0)
            w = np.array(d["weights"])
            if d["date"] not in days:
                raise Refused(f"대기 중인 결정일 {d['date']} 이 SPY 달력에 없음")
            i = days.index(d["date"])
            turn += float(np.abs(w - held).sum())
            fills = {"decided": d["date"], "date": days[i + 1], "prices": dict(zip(names, P[i + 1].tolist()))}
            held = w
        R = P[k] / P[k - 1] - 1.0
        if fut:
            rolls = np.array([v3.ROLLS_PER_YEAR.get(n, v3.ROLLS_PER_YEAR["default"]) for n in names])
            cost = (turn + float(2 * (np.abs(held) * rolls).sum() / 252)) * v3.FUT_ONE_WAY
            gross = float(held @ R) + rf[k]
            margins.append(float((np.abs(held) * mrate[k]).sum()))
        else:
            cost = turn * v3.ONE_WAY + float(-held[held < 0].sum()) * v3.BORROW_ANNUAL / 252
            gross = float(held @ R) + (1 - float(held.sum())) * rf[k]
        net = float(gross - cost)
        daily.append(net)
        costs.append(float(cost))
        used, held_after = held, held * (1 + R) / (1 + net)
        if k < t:
            held = held_after
    last = prev["decision_date"] if prev else None
    target = prev["target"] if prev else None
    loss_est = margin_est = None
    if last is None or sum(x > last for x in days) >= STEP:
        kw = {"mrate": mrate} if fut else {"gross_cap": 1.5}
        w = v3.overlay_targets(P, 0.10, True, start=t, **kw)[t]
        sd = np.nan_to_num(v3.ann_vol(P)[t]) / math.sqrt(252)
        loss_est = float((np.abs(w) * 1.5 * 2 * sd).sum())
        margin_est = float((np.abs(w) * mrate[t]).sum()) if fut else None
        last, target = days[t], w.tolist()
        pending.append({"date": last, "weights": target})
    total = float(np.prod(1 + np.array(daily)) - 1) if len(daily) > 1 else daily[0]
    return {"names": list(names), "target": target, "decision_date": last, "pending": pending, "held": used.tolist(),
            "held_after": held_after.tolist(), "fill": fills, "loss_estimate": loss_est, "margin_estimate": margin_est,
            "gross": total + sum(costs), "cost": sum(costs), "net": total, "daily": daily,
            "margin_max": max(margins) if margins else None}


def _v5_weights(path: Path):
    """v5 결과의 latest_weights 를 위치별로 그대로 옮긴다(해석·수익 계산 없음)."""
    if not path.exists():
        return None
    found = {}
    def walk(o, at):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "latest_weights":
                    found[at or "."] = v
                else:
                    walk(v, f"{at}/{k}")
    try:
        raw = path.read_bytes()
        walk(json.loads(raw), "")
    except (OSError, ValueError) as e:
        return {"error": type(e).__name__}
    return {"sha256": hashlib.sha256(raw).hexdigest(), "latest_weights": found} if found else None


def _mdd(nets) -> float:
    eq = np.concatenate([[1.0], np.cumprod(1 + np.asarray(nets, float))])
    return float((eq / np.maximum.accumulate(eq) - 1).min())


def _daily(r: dict) -> list:
    return r["h0014"].get("daily") or [r["h0014"]["net"]]


def record(path: Path = LEDGER, now: datetime | None = None, loader=_load, v5: Path = V5) -> str:
    now = now or datetime.now(NY)
    with _lock(path):
        rows = _verify(path)
        day = completed_date(now)
        iso = day.isoformat()
        if iso < START:
            raise Refused(f"검증 시작일({START}) 전")
        if rows and rows[-1]["date"] == iso:
            return f"{iso} 이미 기록됨"
        if rows and iso < rows[-1]["date"]:
            raise Refused(f"소급 기록 거부: 마지막 {rows[-1]['date']} > {iso}")
        code = hashlib.sha256(Path(v3.__file__).read_bytes()).hexdigest()
        if code != FROZEN:
            raise LedgerError("H0014 동결 코드(quant_alpha_lab_v3.py)가 바뀜: 새 번호로 다시 등록해야 한다")
        tracker = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        if rows and rows[-1].get("tracker_sha256") != tracker:
            raise LedgerError("진행 중인 창에서 forward_tracker.py 가 바뀜: 새로 등록해야 한다")
        C = _panel(day, loader)
        specs = v3._contract_specs()[0]
        mrate = np.array([float(specs[c]["margin_init"]) / float(specs[c]["mult"]) for c in FUT]) / C[list(FUT)].to_numpy(float)
        rf = (C["IRX"].shift(1) / 100 / 252).to_numpy(float)
        prev = rows[-1] if rows else None
        t = len(C) - 1
        start = int(C.index.searchsorted(pd.Timestamp(prev["date"]), side="right")) if prev else t
        if C.iloc[start - 1:].isna().any().any():
            raise Refused("빠진 기간에 종가 결측")
        fut = _book(prev and prev["h0014"], C, FUT, rf, True, mrate, start)
        proxy = _book(prev and prev["proxy"], C, PROXY, rf, False, None, start)
        margin = fut["margin_max"]
        rec = {"date": iso, "recorded_at": now.isoformat(timespec="seconds"), "code_sha256": code, "tracker_sha256": tracker,
               "missed_days": t - start, "data_gaps": _gaps(C.index[start - 1:]),
               "h0014": fut, "proxy": proxy, "close": {n: float(C[n].iloc[-1]) for n in C.columns},
               "irx": float(C["IRX"].iloc[-1]), "tbill": float(np.prod(1 + rf[start:]) - 1),
               "spy": float(C["SPY"].iloc[-1] / C["SPY"].iloc[start - 1] - 1),
               "qqq": float(C["QQQ"].iloc[-1] / C["QQQ"].iloc[start - 1] - 1),
               "margin_use": margin,
               "flags": {"daily_loss": min(fut["daily"]) <= DAY_LOSS, "margin_60": margin > MARGIN + 1e-9,
                         "mdd_15": _mdd([x for r in rows for x in _daily(r)] + fut["daily"]) <= -MDD},
               "v5": _v5_weights(v5), "prev": prev["hash"] if prev else GENESIS}
        rec["hash"] = _hash(rec)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, allow_nan=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        tmp = path.with_suffix(".head.tmp")
        with open(tmp, "w") as f:
            f.write(f"{len(rows) + 1} {rec['hash']}")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path.with_suffix(".head"))
        path.with_suffix(".started").touch()
    return f"{iso} 기록 (순수익 {fut['net']:+.4%})"


def scoreboard(rows: list) -> dict:
    """최근 60일 성적. 하나라도 어기면 프로토콜대로 '실패'. '통과 후보'도 관찰용이며 승격 근거가 아니다."""
    w = rows[-WINDOW:]
    out = {"records": len(rows), "window": len(w), "missed_days": sum(r["missed_days"] for r in w)}
    if not w:
        return {**out, "status": "표본부족"}
    cum = lambda xs: float(np.prod(1 + np.array(xs)) - 1)  # noqa: E731
    net = [x for r in w for x in _daily(r)]
    out.update(net=cum(net), tbill=cum([r["tbill"] for r in w]), proxy=cum([r["proxy"]["net"] for r in w]),
               spy=cum([r["spy"] for r in w]), qqq=cum([r["qqq"] for r in w]), mdd=_mdd(net),
               vol=float(np.std(net, ddof=1) * math.sqrt(252)) if len(net) > 1 else None,
               flags={k: sum(bool(r["flags"][k]) for r in w) for k in w[-1]["flags"]})
    breach = (min(net) <= -0.03 or out["mdd"] <= -0.10 or any(
        (r["h0014"]["margin_estimate"] or 0) > MARGIN + 1e-9 or (r["h0014"]["loss_estimate"] or 0) > -DAY_LOSS + 1e-9 for r in w))
    if breach:
        status = "실패"
    elif len(w) < 20 or out["missed_days"] > 5:
        status = "표본부족"
    elif len(w) < WINDOW:
        status = "계속 관찰"
    elif not (out["net"] > out["tbill"] and out["net"] >= out["proxy"] and 0.05 <= out["vol"] <= 0.15):
        status = "실패"
    else:
        status = "통과 후보" if out["net"] > out["qqq"] else "반증 실패"
    return {**out, "status": status}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("cmd", choices=("record", "verify", "status"))
    cmd = ap.parse_args(argv).cmd
    try:
        if cmd == "record":
            print(record())
        elif cmd == "verify":
            print(f"정상: {len(verify())}건")
        else:
            print(json.dumps(scoreboard(verify()), ensure_ascii=False, indent=1))
    except Refused as e:
        print("기록 안 함:", e)
        return 2
    except LedgerError as e:
        print("장부 오류:", e)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
