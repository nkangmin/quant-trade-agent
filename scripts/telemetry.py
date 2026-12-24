"""텔레메트리: 대시보드·보고서가 읽는 결정론 요약 한 장(data/telemetry.json). LLM 호출 없음."""
from __future__ import annotations

import json
import math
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


# ---------------------------------------------------------------- V5 귀속·TCA·미시구조(입력은 모두 선택, 없으면 빈 값)
UNATTR = "미귀속"
TCA_FIELDS = ("delay_bps", "spread_bps", "impact_bps", "timing_bps", "total_tca_bps")
MICRO_FIELDS = ("spread_bps", "obi_l5", "vpin", "microprice_edge_bps", "liquidity_cliff", "asof")


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _add(a, b):
    return a if b is None else (a or 0.0) + b


def _mean(values):
    v = [x for x in (_num(i) for i in values) if x is not None]
    return round(sum(v) / len(v), 4) if v else None


def _jsonl(path: Path) -> list[dict]:
    out = []
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


def attribution(key: str, trades=None, positions=None, prices=None) -> dict:
    """key('pod'|'model_family')별 체결·실현손익·수수료·보유 평가손익. 기록이 없는 값은 None(0 으로 지어내지 않는다)."""
    out: dict = {}

    def slot(name):
        return out.setdefault(str(name or UNATTR), {"n_trades": 0, "n_closed": 0, "realized_pnl": None, "fees": None,
                                                    "n_positions": 0, "unrealized_pnl": None, "symbols": []})

    def mark(s, sym):
        if sym and sym not in s["symbols"]:
            s["symbols"].append(sym)

    for r in trades or []:
        if str(r.get("status")) in ("VETO", "거부"):
            continue
        s = slot(r.get(key))
        s["n_trades"] += 1
        rp = _num(r.get("realized_pnl"))
        if rp is not None:
            s["n_closed"] += 1
        s["realized_pnl"] = _add(s["realized_pnl"], rp)
        s["fees"] = _add(s["fees"], _num(r.get("fee")))
        mark(s, r.get("ticker") or r.get("symbol"))
    for sym, p in (positions or {}).items():
        s = slot(p.get(key))
        s["n_positions"] += 1
        mark(s, sym)
        qty, avg, last = _num(p.get("qty")), _num(p.get("avg_price")), _num((prices or {}).get(sym))
        if None not in (qty, avg, last):
            s["unrealized_pnl"] = _add(s["unrealized_pnl"], qty * (last - avg))
    return out


def tca_summary(rows=None) -> dict:
    """TCA 기록의 항목별 단순 평균(bps). n=0 이면 평균은 모두 None."""
    rows = list(rows or [])

    def groups(key):
        g: dict = {}
        for r in rows:
            g.setdefault(str(r.get(key) or UNATTR), []).append(r)
        return {k: {"n": len(v), "total_tca_bps": _mean(r.get("total_tca_bps") for r in v)} for k, v in g.items()}

    return {"n": len(rows), "avg": {f: _mean(r.get(f) for r in rows) for f in TCA_FIELDS},
            "by_pod": groups("pod"), "by_model_family": groups("model_family")}


def _vpin_estimate(data_dir: Path, now: datetime, max_age_days: int = 5) -> dict:
    """거래대금 상위 종목의 분봉 추정 VPIN {종목: {vpin, asof}}. 5일 넘게 낡았거나 자료가 없으면 뺀다."""
    import microstructure
    out = {}
    for s in _liquid(data_dir):
        bars = (common.load_json(data_dir / "charts" / f"{s}.json", {}) or {}).get("m5") or []
        try:
            last = datetime.fromtimestamp(float(bars[-1][0]), timezone.utc)
        except (TypeError, ValueError, IndexError, KeyError, OverflowError, OSError):
            continue
        v = microstructure.bvc_vpin(bars)
        if v is not None and (now - last).days <= max_age_days:
            out[s] = {"vpin": round(v, 4), "asof": last.strftime("%Y-%m-%dT%H:%M:%SZ")}
    return out


def microstructure_summary(data_dir: Path | None = None, now: datetime | None = None) -> dict:
    """실측 vpin 이 하나도 없으면 avg_vpin 은 분봉 추정치이며 avg_vpin_source 로 표시한다(종목별 실측 값은 그대로)."""
    d = Path(data_dir or common.DATA)
    syms = {}
    for f in sorted((d / "microstructure").glob("*.json")):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(j, dict):
            syms[f.stem] = {k: j.get(k) for k in MICRO_FIELDS}
    vpin = _mean(v["vpin"] for v in syms.values())
    source, est = ("measured_trades" if vpin is not None else None), {}
    if vpin is None:
        est = _vpin_estimate(d, now or datetime.now(timezone.utc))
        vpin = _mean(v["vpin"] for v in est.values())
        source = "estimate_bvc_m5" if vpin is not None else None
    return {"n": len(syms), "avg_spread_bps": _mean(v["spread_bps"] for v in syms.values()),
            "avg_vpin": vpin, "avg_vpin_source": source,
            "avg_vpin_n": len(est) or sum(_num(v["vpin"]) is not None for v in syms.values()), "vpin_estimates": est,
            "liquidity_cliff": [k for k, v in syms.items() if v["liquidity_cliff"] is True], "symbols": syms}


def alpha_dsl_stats() -> dict:
    try:
        import alpha_factory
        s = alpha_factory.dsl_stats()
    except Exception:       # noqa: BLE001  아직 없거나 실패하면 빈 값
        return {}
    return s if isinstance(s, dict) else {}


def watchdog_alerts(data_dir: Path | None = None) -> list | None:
    """경보 목록. 감시 파일이 없거나 깨졌으면 None(감시 전), 경보가 없으면 []."""
    try:
        j = json.loads((Path(data_dir or common.DATA) / "watchdog_alerts.json").read_text(encoding="utf-8"))
        return [a for a in j["alerts"] if isinstance(a, dict)]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def v5_inputs(data_dir: Path | None = None, today: str | None = None) -> dict:
    """보고서·텔레메트리 공용 입력. today 가 있으면 그날까지의 TCA·경보만 쓴다."""
    d = Path(data_dir or common.DATA)

    def upto(rows):
        return [r for r in rows if not today or str(r.get("ts", ""))[:10] <= today]

    alerts = watchdog_alerts(d)
    return {"tca_rows": upto(_jsonl(d / "tca_log.jsonl")), "microstructure_summary": microstructure_summary(d),
            "alpha_dsl_stats": alpha_dsl_stats(), "watchdog_alerts": None if alerts is None else upto(alerts)}


def _v5_keys(today: str) -> dict:
    """telemetry.json 에 얹는 V5 항목. 현재 모드(모의/실전) 장부의 누적 체결과 현재 보유 기준."""
    try:
        import trade_journal
        live = not common.is_paper()
        trades = [r for r in _jsonl(trade_journal.log_path())
                  if str(r.get("date", "")) <= today and str(r.get("book", "")).startswith("실전") == live
                  and "재현" not in str(r.get("book", ""))]
        state = common.load_json(common.state_file(), {}) or {}
    except Exception:       # noqa: BLE001
        trades, state = [], {}
    pos, px = state.get("positions") or {}, state.get("last_prices") or {}
    x = v5_inputs(today=today)
    return {"by_pod": attribution("pod", trades, pos, px), "by_model_family": attribution("model_family", trades, pos, px),
            "tca_summary": tca_summary(x["tca_rows"]), "microstructure_summary": x["microstructure_summary"],
            "alpha_dsl_stats": x["alpha_dsl_stats"], "watchdog_alerts": (x["watchdog_alerts"] or [])[-50:]}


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
        **_v5_keys(today or date.today().isoformat()),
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


def _liquid(data_dir: Path, top: int = 6, window: int = 20) -> list:
    """data/charts 에서 최근 거래대금(종가 x 거래량) 평균이 큰 종목. QQQ 는 뺀다. 거래량이 없으면 제외."""
    scored = []
    for p in sorted((data_dir / "charts").glob("*.json")):
        if p.stem == "QQQ":
            continue
        d = common.load_json(p, {}) or {}
        vals = []
        for r in (d.get("daily") or [])[-window:]:
            try:
                vals.append(float(r[4]) * float(r[5]))
            except (TypeError, ValueError, IndexError):
                continue
        if vals and sum(vals) > 0:
            scored.append((sum(vals) / len(vals), p.stem))
    return [s for _, s in sorted(scored, key=lambda x: (-x[0], x[1]))[:top]]


def _vix_term_ratio(today: str, max_age_days: int = 7):
    """today 까지의 마지막 VIX/VIX3M. 자료가 없거나 max_age_days 보다 낡았으면 None."""
    try:
        import cross_asset_data
        s = cross_asset_data.vix_ratio().dropna()
        s = s[s.index <= today]
        if not len(s) or (date.fromisoformat(today) - s.index[-1].date()).days > max_age_days:
            return None
        return round(float(s.iloc[-1]), 5)
    except Exception:       # noqa: BLE001  파일 없음 포함
        return None


def _cme_summary():
    try:
        import futures_book
        return futures_book.status(common.load_state())["exposure_by_class"]
    except Exception:       # noqa: BLE001
        return None


def _pod_allocation(doc: dict, data_dir: Path):
    """지금 텔레메트리로 pod 배분(참고용)을 계산해 data/pod_allocation.json 에도 남긴다. 빠진 입력은 reasons 에 적힌다."""
    try:
        import pod_allocator
        return pod_allocator.allocate(path=data_dir / "pod_allocation.json", **pod_allocator.inputs_from_telemetry(doc))
    except Exception:       # noqa: BLE001
        return None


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
        cands = [s for s in list((bus or {}).get("symbols") or {}) if s != "QQQ" and (data_dir / "charts" / f"{s}.json").exists()][:6]
        cands = cands or _liquid(data_dir)       # 버스가 비었으면 거래대금 상위 차트 종목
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
    doc["vix_term_ratio"] = _vix_term_ratio(today)
    doc["cme_futures_summary"] = _cme_summary()
    doc["pod_allocation"] = _pod_allocation(doc, dd)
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
