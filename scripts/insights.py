"""대시보드의 '성과'·'시스템' 탭에 쓰는 읽기 전용 집계."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import loss_guard  # noqa: E402
import modes  # noqa: E402
import experiments  # noqa: E402
import scorecard  # noqa: E402
import services  # noqa: E402
import trade_journal  # noqa: E402

SERVICE_KO = {"dashboard": "대시보드", "market_feed": "시세·차트분석", "live_feed": "실시간 호가·분봉", "news_feed": "뉴스·커뮤니티",
              "scheduler": "자동 시작 예약", "listener": "텔레그램 명령·손절 감시"}
FRESH = [("시장 요약", "market_meta.json"), ("차트분석", "ta_report.md"), ("뉴스", "news_raw.json"), ("커뮤니티 화제", "community_trends.json")]


def performance(state: dict, rows: list[dict] | None = None) -> dict:
    if rows is None:
        rows = [r for d in trade_journal.dates() for r in trade_journal.load(d)]
    if not (common.DATA / "replay_active.json").exists():           # 연습·재현 체결은 실제 성과에 섞지 않는다
        rows = [r for r in rows if r.get("book") != "모의(재현)"]
    done = [r for r in rows if r.get("status", "체결") == "체결"]
    pnl = [float(r["realized_pnl"]) for r in done if r.get("side") == "SELL" and r.get("realized_pnl") is not None]
    wins, losses = [p for p in pnl if p > 0], [p for p in pnl if p < 0]
    prices = state.get("last_prices") or {}
    equity = float(state.get("cash_usd") or 0) + sum(float(p.get("qty", 0)) * float(prices.get(t) or p.get("avg_price") or 0)
                                                      for t, p in (state.get("positions") or {}).items())
    initial = float(state.get("initial_capital") or equity or 1)
    curve = [{"time": h["date"], "value": float(h["equity"])} for h in (state.get("history") or []) if h.get("date") and h.get("equity") is not None]
    curve = list({c["time"]: c for c in curve}.values())          # 같은 날은 마지막 값
    peak, mdd = initial, 0.0
    for v in [c["value"] for c in curve] + [equity]:
        peak = max(peak, v)
        mdd = max(mdd, 1 - v / peak if peak else 0)
    streak = worst = 0
    for p in pnl:
        streak = streak + 1 if p < 0 else 0
        worst = max(worst, streak)
    by_mode = []
    for key, info in modes.MODES.items():
        mine = [float(r["realized_pnl"]) for r in done if r.get("side") == "SELL" and r.get("mode") == key and r.get("realized_pnl") is not None]
        if mine:
            by_mode.append({"mode": info["ko"], "closed": len(mine), "win_rate": sum(p > 0 for p in mine) / len(mine), "realized": round(sum(mine), 2)})
    return {"expectancy": round(sum(pnl) / len(pnl), 2) if pnl else None, "worst_streak": worst, "by_mode": by_mode,
            "guard": loss_guard.status(modes.get_mode()), "backtest": backtest_summary(), "intraday": intraday_summary(), "engines": engine_summary(), "scorecard": scorecard.summary(), "experiments": experiments.summary(),
            "integrity": common.load_json(common.DATA / "integrity.json", None),
            "equity": equity, "initial": initial, "total_return": equity / initial - 1 if initial else 0, "mdd": mdd,
            "buys": sum(r.get("side") == "BUY" for r in done), "sells": sum(r.get("side") == "SELL" for r in done),
            "closed": len(pnl), "win_rate": len(wins) / len(pnl) if pnl else None, "realized": round(sum(pnl), 2),
            "avg_win": round(sum(wins) / len(wins), 2) if wins else None, "avg_loss": round(sum(losses) / len(losses), 2) if losses else None,
            "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and wins else None,
            "rejected": sum(r.get("status") in ("VETO", "거부") for r in rows), "curve": sorted(curve, key=lambda c: c["time"])}


def backtest_summary(path: Path | None = None) -> dict | None:
    """저장된 규칙 검증에서 화면에 보일 줄만. R 은 '손절까지의 거리'를 1 로 본 거래당 평균 손익."""
    j = common.load_json(path or common.DATA / "backtest_rules.json", None)
    if not isinstance(j, dict):
        return None
    st, rows = j.get("stats") or {}, []
    for mode, info in modes.MODES.items():
        for variant, label in (("기본", "기본"), ("상대강도", "QQQ보다 강한 종목만")):
            a, b = st.get(f"{mode}|{variant}|앞") or {}, st.get(f"{mode}|{variant}|뒤") or {}
            rows.append({"mode": info["ko"], "rule": label, "before": a.get("avg_r"), "after": b.get("avg_r"), "n": (a.get("n") or 0) + (b.get("n") or 0)})
    return {"from": j.get("from"), "to": j.get("to"), "split": j.get("split"), "rows": rows}


def intraday_summary(data: Path | None = None) -> dict:
    """단타 화면: 지금 분봉 요약 글과 진입 방식 검증(비용 전·후)."""
    data = data or common.DATA
    try:
        lines = (data / "intraday_report.md").read_text(encoding="utf-8").splitlines()[:16]
    except OSError:
        lines = []
    j = common.load_json(data / "backtest_intraday.json", {}) or {}
    st, rows = j.get("stats") or {}, []
    import intraday
    for key, label in intraday.STRATEGIES.items():
        for filt in ("전체", "거래몰림+지수상승"):
            get = lambda cost, part: st.get(f"{key}|{filt}|{cost}|{part}") or {}   # noqa: E731
            rows.append({"rule": label, "filter": filt, "gross": [get("비용전", p).get("avg_pct") for p in ("앞", "뒤")],
                         "net": [get("순", p).get("avg_pct") for p in ("앞", "뒤")], "n": sum(get("순", p).get("n", 0) for p in ("앞", "뒤"))})
    return {"report": lines, "days": j.get("days"), "from": j.get("from"), "to": j.get("to"), "passed": j.get("passed") or [],
            "rows": rows if st else []}


def engine_summary(data: Path | None = None) -> dict:
    """모드 엔진의 지금 보고와 검증 결과."""
    data = data or common.DATA
    reports = []
    for name in ("engine_swing.md", "engine_long.md", "engine_learned.md"):
        try:
            reports += (data / name).read_text(encoding="utf-8").splitlines()[:8]
        except OSError:
            pass
    j = common.load_json(data / "backtest_long.json", {}) or {}
    names = {"momentum": "12-1 모멘텀", "momentum_trend": "모멘텀+추세필터", "high52": "52주 고점+추세필터", "lowvol": "저변동성+추세필터",
             "equal": "비교: 같은 종목 균등보유", "qqq": "비교: QQQ 보유"}
    rows = [{"name": label, **{k: (j.get("table") or {}).get(key, {}).get("전체", {}).get(k) for k in ("cagr", "mdd", "sharpe")}}
            for key, label in names.items() if key in (j.get("table") or {})]
    import engine_context
    research = [f"{label}: {engine_context.verdict(key, data)}" for key, label in (("day", "단타"), ("swing", "스윙"), ("long", "장기"))]
    return {"research": research, "reports": reports, "long": rows, "from": j.get("from"), "to": j.get("to"), "passed": [names.get(k, k) for k in j.get("passed") or []]}


def _tail(path: Path, n: int = 3) -> list[str]:
    try:
        return [ln[:200] for ln in path.read_bytes()[-3000:].decode("utf-8", "replace").splitlines()[-n:] if ln.strip()]
    except OSError:
        return []


def system(data: Path, now: float | None = None, status=services.status) -> dict:
    now = now or time.time()
    svc = [{"key": k, "name": SERVICE_KO.get(k, k), "running": bool(status(k))} for k in services.SERVICES]
    fresh = []
    for label, name in FRESH:
        try:
            fresh.append({"name": label, "age": int(now - (data / name).stat().st_mtime)})
        except OSError:
            fresh.append({"name": label, "age": None})
    errors = []
    for k in services.SERVICES:
        for ln in _tail(data / "logs" / f"{k}.log"):
            if any(w in ln for w in ("Error", "error", "오류", "실패", "Traceback")):
                errors.append(f"{SERVICE_KO.get(k, k)}: {ln}")
    actions = []
    for ln in _tail(data / "logs" / "web_actions.log", 8):
        try:
            a = json.loads(ln)
            actions.append({"ts": a.get("ts"), "action": a.get("action"), "result": str(a.get("result"))[:80]})   # 아이디는 보내지 않는다
        except ValueError:
            continue
    return {"services": svc, "fresh": fresh, "errors": errors[-8:], "actions": actions[::-1]}
