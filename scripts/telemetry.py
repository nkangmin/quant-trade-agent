"""텔레메트리: 대시보드·보고서가 읽는 결정론 요약 한 장(data/telemetry.json). LLM 호출 없음."""
from __future__ import annotations

import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

REGIMES = ("BULL", "SIDEWAYS", "VOLATILE", "CRASH")
HYP_KEYS = ("generated", "rejected", "passed", "shadow", "promoted")


def _regime_from_returns(returns) -> dict | None:
    try:
        import numpy as np
        from quant_core import stat_econometrics as se
        r = np.asarray(returns, dtype=float)
        if r.ndim != 1 or len(r) < 60 or not np.all(np.isfinite(r)):
            return None
        post = se.regime_posterior_4(r)
        return {k: round(float(post[k]), 5) for k in REGIMES}
    except Exception:       # noqa: BLE001  계산 실패는 융합 평균으로 대체한다
        return None


def _regime_from_fused(bus_symbols: dict) -> dict:
    acc = {k: 0.0 for k in REGIMES}
    n = 0
    for e in bus_symbols.values():
        rp = (e.get("fused") or {}).get("regime_posterior")
        if isinstance(rp, dict) and all(k in rp for k in REGIMES):
            for k in REGIMES:
                acc[k] += float(rp[k])
            n += 1
    if n == 0:
        return {k: 0.25 for k in REGIMES}
    s = sum(acc.values()) or 1.0
    return {k: round(acc[k] / s, 5) for k in REGIMES}


def _rmt(returns_matrix) -> dict | None:
    try:
        import numpy as np
        from quant_core import physics_econophysics as pe
        m = np.asarray(returns_matrix, dtype=float)
        if m.ndim != 2 or m.shape[1] < 2 or m.shape[0] < 3:
            return None
        cov = np.cov(m, rowvar=False)
        return {"absorption_ratio": round(pe.absorption_ratio(cov), 5), "effective_rank": round(pe.effective_rank(cov), 5)}
    except Exception:       # noqa: BLE001
        return None


def _hypotheses() -> dict:
    out = {k: 0 for k in HYP_KEYS}
    try:
        import alpha_factory
        hs = alpha_factory.load()
    except Exception:       # noqa: BLE001
        return out
    out["generated"] = len(hs)
    for h in hs:
        st = h.get("status")
        if st == "rejected":
            out["rejected"] += 1
        if st in ("shadow", "scorecard", "promoted_paper"):
            out["shadow"] += 1
        if st == "promoted_paper":
            out["promoted"] += 1
        if st not in ("proposed", "specified", "rejected"):
            out["passed"] += 1
    return out


def _model_scores() -> dict:
    out = {}
    try:
        import anip
        import model_calibration
        for fam in anip.FAMILIES:
            s = model_calibration.family_scores(fam)
            out[fam] = {k: s.get(k) for k in ("brier", "logloss", "bss", "n")}
    except Exception:       # noqa: BLE001
        pass
    return out


def _llm_usage() -> dict:
    try:
        import usage
        return usage.family_summary() or {}
    except Exception:       # noqa: BLE001
        return {}


def _vetoes_today(today: str) -> list:
    out: list = []
    try:
        import trade_journal
        for r in trade_journal.load(today):
            if str(r.get("status")) in ("VETO", "거부"):
                msg = r.get("reason") or r.get("violations") or r.get("note") or r.get("symbol") or r.get("status")
                if isinstance(msg, (list, tuple)):
                    msg = "; ".join(str(x) for x in msg)
                out.append(str(msg)[:120])
    except Exception:       # noqa: BLE001
        pass
    p = common.load_json(common.DATA / "proposal.json", {}) or {}
    res = p.get("risk_result") or p.get("validation") or p
    if isinstance(res, dict) and res.get("verdict") == "VETO":
        day = str(p.get("date") or p.get("ts") or today)[:10]
        if day == today:
            out += [str(v)[:120] for v in (res.get("violations") or [])]
    return list(dict.fromkeys(out))


def build(returns=None, returns_matrix=None, bus=None, path=None, today: str | None = None) -> dict:
    """returns: 시장 수익률 1차원(국면 HMM), returns_matrix: T x N(RMT), bus: anip_bus.latest() 형태(없으면 파일)."""
    if bus is None:
        import anip_bus
        bus = anip_bus.latest()
    syms = (bus or {}).get("symbols") or {}
    jsd_by = {s: round(float((e.get("fused") or {}).get("jsd", 0.0)), 5) for s, e in syms.items()}
    regime = _regime_from_returns(returns) if returns is not None else None
    doc = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "regime_posterior": regime or _regime_from_fused(syms),
        "jsd_mean": round(sum(jsd_by.values()) / len(jsd_by), 5) if jsd_by else 0.0,
        "jsd_by_symbol": jsd_by,
        "rmt": (_rmt(returns_matrix) if returns_matrix is not None else None) or {"absorption_ratio": None, "effective_rank": None},
        "hypotheses": _hypotheses(),
        "model_scores": _model_scores(),
        "llm_usage": _llm_usage(),
        "vetoes_today": _vetoes_today(today or date.today().isoformat()),
    }
    common.save_json(Path(path) if path else common.DATA / "telemetry.json", doc)
    return doc


def _closes(sym: str, data_dir: Path) -> list:
    d = common.load_json(data_dir / "charts" / f"{sym}.json", {}) or {}
    out = []
    for r in d.get("daily") or []:
        try:
            out.append((float(r[0]), float(r[4])))
        except (TypeError, ValueError, IndexError):
            continue
    return out


def _rets(sym: str, data_dir: Path) -> dict:
    """{봉시각: 로그수익률}"""
    import math
    c = _closes(sym, data_dir)
    return {c[i][0]: math.log(c[i][1] / c[i - 1][1]) for i in range(1, len(c)) if c[i][1] > 0 and c[i - 1][1] > 0}


def _aligned(data_dir: Path, syms: list, min_len: int = 30):
    """공통 봉시각으로 정렬한 (T x N) 행렬과 사용 종목. 공통 구간이 짧은 종목은 뺀다."""
    import numpy as np
    series = {s: _rets(s, data_dir) for s in syms}
    series = {s: r for s, r in series.items() if len(r) >= min_len}
    if len(series) < 2:
        return None, []
    # 가장 많은 종목이 공유하는 시각만 남긴다
    from collections import Counter
    cnt = Counter(t for r in series.values() for t in r)
    n_s = len(series)
    times = sorted(t for t, c in cnt.items() if c >= max(2, int(0.9 * n_s)))
    names = [s for s in series if all(t in series[s] for t in times)]
    if len(times) < min_len or len(names) < 2:
        return None, []
    return np.array([[series[s][t] for s in names] for t in times]), names


def _entropy_block(data_dir: Path, bus: dict) -> dict:
    out = {"permutation_entropy": None, "transfer_entropy": {"links": []}, "bocpd_change_prob": None}
    try:
        import numpy as np
        from quant_core import physics_econophysics as pe
        q = _rets("QQQ", data_dir)
        qv = np.array([q[t] for t in sorted(q)])
        if len(qv) >= 30:
            out["permutation_entropy"] = round(float(pe.permutation_entropy(qv)), 5)
        # 후보: QQQ + 버스의 활성 종목 상위 몇 개
        cands = [s for s in list((bus or {}).get("symbols") or {}) if s != "QQQ"][:6]
        vix = common.load_json(data_dir / "free_data.json", {}) or {}
        links = []
        for s in cands:
            r = _rets(s, data_dir)
            common_t = sorted(set(r) & set(q))
            if len(common_t) < 40:
                continue
            a = np.array([q[t] for t in common_t])
            b = np.array([r[t] for t in common_t])
            links.append({"src": "QQQ", "dst": s, "te": round(float(pe.transfer_entropy(a, b)), 5)})
            links.append({"src": s, "dst": "QQQ", "te": round(float(pe.transfer_entropy(b, a)), 5)})
        links.sort(key=lambda x: -x["te"])
        out["transfer_entropy"] = {"links": links[:5], "vix_close": (vix.get("vix") or {}).get("close")}
    except Exception:       # noqa: BLE001
        pass
    try:
        import numpy as np
        from quant_core import stat_econometrics as se
        q = _rets("QQQ", data_dir)
        qv = np.array([q[t] for t in sorted(q)])
        if len(qv) >= 30:
            out["bocpd_change_prob"] = round(float(se.bocpd(qv)[-1]), 5)
    except Exception:       # noqa: BLE001
        pass
    return out


def refresh(today: str | None = None) -> dict:
    """data/ 파일만 읽어 텔레메트리 전체를 계산·저장하고 하루 한 줄을 telemetry_history.jsonl 에 남긴다."""
    import json
    import numpy as np
    dd = common.DATA
    today = today or date.today().isoformat()
    try:
        import anip_bus
        bus = anip_bus.latest()
    except Exception:       # noqa: BLE001
        bus = {"symbols": {}}
    qq = _rets("QQQ", dd)
    qv = np.array([qq[t] for t in sorted(qq)]) if qq else None
    names = [p.stem for p in sorted((dd / "charts").glob("*.json"))] if (dd / "charts").is_dir() else []
    pool = [s for s in list((bus or {}).get("symbols") or {}) if s in names] or names[:40]
    if "QQQ" in names and "QQQ" not in pool:
        pool.append("QQQ")
    mat, _used = _aligned(dd, pool[:40])
    doc = build(returns=qv, returns_matrix=mat, bus=bus, today=today)
    try:
        import gemini_client
        doc["gemini_unconfigured"] = not gemini_client.available()
    except Exception:       # noqa: BLE001
        doc["gemini_unconfigured"] = True
    fd = common.load_json(dd / "free_data.json", {}) or {}
    v = fd.get("vix") if isinstance(fd.get("vix"), dict) else {}
    doc["vix"] = {"close": v.get("close"), "avg20": v.get("avg20"), "percentile_1y": v.get("percentile_1y")} if v else None
    ent = _entropy_block(dd, bus)
    doc["permutation_entropy"] = ent["permutation_entropy"]
    doc["transfer_entropy"] = ent["transfer_entropy"]
    doc["bocpd_change_prob"] = ent["bocpd_change_prob"]
    doc["date"] = today
    common.save_json(dd / "telemetry.json", doc)
    hp = dd / "telemetry_history.jsonl"
    rows = []
    try:
        for line in hp.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict) and r.get("date") != today:
                rows.append(r)
    except OSError:
        pass
    rows.append(doc)
    hp.parent.mkdir(parents=True, exist_ok=True)
    hp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return doc


if __name__ == "__main__":
    import json
    print(json.dumps(refresh(), ensure_ascii=False)[:2000])
