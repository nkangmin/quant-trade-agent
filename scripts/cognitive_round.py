"""V3 인지 라운드: quant_core 사전확률 + Claude ANIP + Gemini ANIP → 반증 → 융합 → ANIP 버스 → data/anip_brief.json.

LLM 은 크기를 줄이는 정보만 낸다(한도·VETO 는 risk_calculator). 모든 LLM 호출은 llm_router 를 지나고 callers 로 주입할 수 있다.
CLI: python scripts/cognitive_round.py [--symbols A,B] [--no-llm]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import anip  # noqa: E402
import anip_bus  # noqa: E402
import belief_fusion  # noqa: E402
import common  # noqa: E402
import gemini_client  # noqa: E402
import llm_router  # noqa: E402
import microstructure  # noqa: E402
import model_calibration  # noqa: E402
from quant_core import physics_econophysics as phys  # noqa: E402
from quant_core import stat_econometrics as stat  # noqa: E402

MIN_BARS = 60            # 이보다 봉이 적으면 사전확률은 거의 무정보(불확실성 크게)
HORIZON = 5              # 일봉 5개
EXPECTED = ("claude", "gemini")
ROUND_MAX_AGE_SEC = 6 * 3600   # 이보다 오래된 pre 캐시는 라운드 구분에 쓰지 않는다
CORPUS_DAYS = 14         # 이보다 오래된 이벤트는 모델에 넘기지 않는다
UNCONFIGURED_SHRINK = 0.80   # Gemini 키 미설정(단일 가족) 시 크기 완만 축소
MICRO_MAX_AGE_SEC = 900  # 이보다 오래된 호가·체결 지표는 쓰지 않는다
_BOTH = "상승·하락 어느 쪽이든. 하락 우위면 p_up<0.5, expected_return_bps<0"
_UNIFORM = {"BULL": 0.25, "SIDEWAYS": 0.25, "VOLATILE": 0.25, "CRASH": 0.25}


# ── 차트 읽기 ───────────────────────────────────────────────────────────────
def load_chart(symbol: str, charts=None) -> np.ndarray:
    """일봉 [ts,o,h,l,c,v] 배열. charts 는 {SYM: 문서} dict, 폴더 경로, 또는 None(data/charts). 없으면 빈 배열."""
    sym = str(symbol).upper()
    doc = None
    if isinstance(charts, dict):
        doc = charts.get(sym)
    else:
        base = Path(charts) if charts else common.DATA / "charts"
        doc = common.load_json(base / f"{sym}.json", None)
    rows = (doc or {}).get("daily") if isinstance(doc, dict) else doc
    try:
        a = np.asarray([r[:6] for r in rows or [] if len(r) >= 5 and min(r[1:5]) > 0], dtype=float)
    except (TypeError, ValueError):
        return np.empty((0, 6))
    return a if a.ndim == 2 and a.shape[1] >= 5 else np.empty((0, 6))


def _safe(fn, default):
    try:
        v = fn()
        return default if v is None or (isinstance(v, float) and not math.isfinite(v)) else v
    except Exception:        # noqa: BLE001  한 모델이 수치적으로 실패해도 나머지로 간다
        return default


# ── 1. quant_core 사전확률 ──────────────────────────────────────────────────
def _prior(symbol: str, charts=None, market: dict | None = None) -> tuple[dict, dict]:
    """(ANIP Belief, 특징 dict). 특징은 반증용 결정론 스트레스에도 쓰인다."""
    sym = str(symbol).upper()
    market = market or {}
    a = load_chart(sym, charts)
    q = load_chart("QQQ", charts)
    n = len(a)
    feats: dict = {"bars": n}
    if n < MIN_BARS:
        std = 300.0
        if n >= 5:
            rr = np.diff(np.log(a[:, 4]))
            std = max(50.0, float(rr.std()) * 1e4 * math.sqrt(HORIZON)) if len(rr) > 1 else 300.0
        h = hashlib.sha1(f"{sym}:{n}:insufficient".encode()).hexdigest()[:10]
        belief = anip.make_belief(
            agent_id="Q-prior", model_family="quant_core", model_id="quant_core:v1", symbol=sym, horizon_bars=HORIZON,
            expected_return_bps=0.0, return_std_bps=std, tail_left_5pct_bps=-1.65 * std, p_up=0.5, epistemic_uncertainty=0.95,
            regime_posterior=dict(_UNIFORM), signal_lineage=[f"feat:{h}", f"bars:{sym}:{n}"],
            falsification_trigger=f"봉 {MIN_BARS}개 이상 확보 전에는 {sym} 사전확률을 쓰지 않음(bars<{MIN_BARS})")
        return belief, feats

    o, hi, lo, c = a[:, 1], a[:, 2], a[:, 3], a[:, 4]
    lp = np.log(c)
    r = np.diff(lp)
    sd = float(r.std()) or 1e-4

    post = _safe(lambda: stat.regime_posterior_4(r), dict(_UNIFORM))
    post = {k: max(0.0, float(post.get(k, 0.0))) for k in anip.REGIMES}
    tot = sum(post.values()) or 1.0
    post = {k: v / tot for k, v in post.items()}
    cp = float(_safe(lambda: stat.bocpd(r)[-1], 0.0))

    yz = _safe(lambda: stat.yang_zhang(o, hi, lo, c), np.array([sd]))
    yz = np.asarray(yz, float)
    yz = yz[np.isfinite(yz)]
    sig_d = float(yz[-1]) if len(yz) else sd
    if len(yz) >= 40:
        rv = yz ** 2
        fc = _safe(lambda: stat.har_rv_forecast(stat.har_rv_fit(rv), rv), None)
        if fc is not None and fc > 0:
            sig_d = math.sqrt(fc)
    sig_d = max(sig_d, 1e-4)

    def _evt():
        m = stat.evt_var_es(-r, 0.95, 0.9)
        return float(m["var"]) if np.isfinite(m["var"]) and m["var"] > 0 else None
    var95 = _safe(_evt, None)
    if var95 is None:
        var95 = max(float(-np.percentile(r, 5)), 1.0 * sig_d)

    s_arr = _safe(lambda: phys.ou_sscore(lp, window=60), np.array([0.0]))
    s_last = float(np.asarray(s_arr, float)[-1]) if np.isfinite(np.asarray(s_arr, float)[-1]) else 0.0
    ou = _safe(lambda: phys.ou_fit_mle(lp[-120:]), {})
    hl = float(ou.get("half_life", float("inf"))) if isinstance(ou, dict) else float("inf")
    hurst = float(_safe(lambda: phys.dfa_hurst(r), 0.5))
    ev = (np.abs(r) > 1.5 * sd).astype(float)
    branching = float(_safe(lambda: phys.hawkes_fit(ev)["branching"], 0.0))
    vel = float(_safe(lambda: phys.kalman_trend(lp, q=1e-5, r=sd ** 2)[-1, 1], 0.0))
    pe = float(_safe(lambda: phys.permutation_entropy(r), 1.0))
    te = 0.0
    corr = 0.0
    if len(q) >= MIN_BARS:
        rq = np.diff(np.log(q[:, 4]))
        m = min(len(rq), len(r))
        te = float(_safe(lambda: phys.transfer_entropy(rq[-m:], r[-m:]), 0.0))
        corr = float(_safe(lambda: np.corrcoef(rq[-m:], r[-m:])[0, 1], 0.0))

    # 결정론 신호: 추세(칼만 속도, Hurst 가 높을수록 신뢰) − 평균회귀(반감기가 짧을 때만)
    mom = float(np.clip(vel / sig_d, -1, 1)) * (1.0 if hurst > 0.55 else 0.5)
    mr = -float(np.clip(s_last / 2.5, -1, 1)) if math.isfinite(hl) and 0 < hl <= 30 else 0.0
    edge = 0.5 * mom + 0.4 * mr
    mu = edge * sig_d * math.sqrt(HORIZON) * 1e4 * 0.5
    std = sig_d * math.sqrt(HORIZON) * 1e4
    p_up = float(np.clip(0.5 + 0.12 * math.tanh(edge * 2), 0.38, 0.62))
    u = float(np.clip(0.30 + 0.30 * pe + 0.20 * cp + (0.10 if float(market.get("vix", 0) or 0) > 30 else 0.0) + (0.05 if n < 120 else 0.0), 0.2, 0.9))

    feats.update({"s_score": s_last, "half_life": hl, "hurst": hurst, "branching": branching, "vel": vel, "perm_entropy": pe,
                  "te_qqq": te, "corr_qqq": corr, "bocpd": cp, "sigma_d": sig_d, "var95": var95, "p_up": p_up})
    fh = hashlib.sha1(json.dumps({k: round(v, 5) if isinstance(v, float) else v for k, v in feats.items()}, sort_keys=True).encode()).hexdigest()[:10]
    down = mu < 0
    stop = float(c[-1]) * math.exp((1.5 if down else -1.5) * sig_d)
    feats["falsification_rule"] = {"price_above" if down else "price_below": round(stop, 2), "bocpd_above": 0.5}
    belief = anip.make_belief(
        agent_id="Q-prior", model_family="quant_core", model_id="quant_core:v1", symbol=sym, horizon_bars=HORIZON,
        expected_return_bps=mu, return_std_bps=std, tail_left_5pct_bps=-max(var95 * math.sqrt(HORIZON) * 1e4, 1.0), p_up=p_up,
        epistemic_uncertainty=u, regime_posterior=post,
        signal_lineage=[f"feat:{fh}", f"ou_s:{sym}:{s_last:.2f}", f"hl:{hl:.1f}" if math.isfinite(hl) else "hl:inf", f"hurst:{hurst:.2f}",
                        f"hawkes_br:{branching:.2f}", f"kalman_v:{vel:.5f}", f"perm_ent:{pe:.2f}", f"te_qqq:{te:.3f}", f"bocpd:{cp:.2f}"],
        falsification_trigger=f"{sym} 종가{'>' if down else '<'}{stop:.2f}({'+' if down else '-'}1.5σ일) 또는 |OU s-score|<0.3 또는 BOCPD 변화확률>0.5")
    return belief, feats


def quant_prior(symbol: str, charts=None, market: dict | None = None) -> dict:
    """data/charts/<SYM>.json 과 QQQ 일봉으로 quant_core 믿음(model_family='quant_core')을 만든다. 봉 부족이면 불확실성 0.95."""
    return _prior(symbol, charts, market)[0]


# ── LLM 믿음 ────────────────────────────────────────────────────────────────
_SCHEMA = ('{"agent_id","model_family","model_id","symbol","horizon_bars","expected_return_bps","return_std_bps",'
           '"tail_left_5pct_bps"(<=0),"p_up","epistemic_uncertainty","regime_posterior":{"BULL","SIDEWAYS","VOLATILE","CRASH"}(합1),'
           '"signal_lineage":[...],"falsification_trigger":"검증 가능한 한 줄"}')


def _summary(b: dict) -> str:
    return (f"p_up={b['p_up']:.3f} mu={b['expected_return_bps']:.1f}bps sd={b['return_std_bps']:.1f}bps u={b['epistemic_uncertainty']:.2f} "
            f"regime={ {k: round(v, 2) for k, v in b['regime_posterior'].items()} }")


def fresh_steps(path=None, pre_file=None) -> dict:
    """debate_log 의 이번 라운드 단계만. 최근 pre 캐시가 있으면 그 뒤에 쓴 것(자정을 넘겨도 유효), 없으면 오늘 날짜 기록만."""
    d = common.load_json(Path(path) if path else common.DATA / "debate_log.json", {}) or {}
    tm = (d.get("trade_mode") or {}) if isinstance(d, dict) else {}
    cutoff = None
    if pre_file and Path(pre_file).exists():
        mtime = Path(pre_file).stat().st_mtime
        if datetime.now().timestamp() - mtime < ROUND_MAX_AGE_SEC:
            cutoff = datetime.fromtimestamp(mtime).replace(microsecond=0).isoformat()
    today = tm.get("date") == datetime.now().date().isoformat()
    times = tm.get("times") or {}
    return {k: v for k, v in (tm.get("steps") or {}).items() if (str(times[k]) >= cutoff if cutoff and k in times else today)}


def _debate_beliefs(symbol: str, path=None, family: str = "claude", pre_file=None) -> list[dict]:
    """이번 라운드 단계 JSON 에서 해당 가족(기본 Claude)의 ANIP 믿음을 찾는다('anip' 가 dict|list, 또는 'beliefs' 배열)."""
    steps = fresh_steps(path, pre_file)
    out = []
    for obj in steps.values():
        if not isinstance(obj, dict):
            continue
        cand = obj.get("anip", obj.get("beliefs"))
        for x in (cand if isinstance(cand, list) else [cand]):
            if isinstance(x, dict) and str(x.get("symbol", "")).upper() == symbol and x.get("model_family") == family:
                try:
                    out.append(anip.validate_belief(x))
                except anip.AnipError:
                    pass
    return out


def _corpus_block(symbol: str, path=None) -> tuple[str, list[str]]:
    """event_corpus.json 에서 이 종목 + 시장 전체(symbol 빈 값) 최근 이벤트를 (프롬프트 구획, event_id 목록)으로. 없으면 ("", [])."""
    doc = common.load_json(Path(path) if path else common.DATA / "event_corpus.json", None)
    events = doc.get("events") if isinstance(doc, dict) else None
    if not isinstance(events, list):
        return "", []
    cutoff = (datetime.now(timezone.utc) - timedelta(days=CORPUS_DAYS)).strftime("%Y-%m-%d")
    want = symbol.replace("-", ".")
    own, market = [], []
    for e in events:
        if not isinstance(e, dict) or not re.fullmatch(r"[0-9a-f]{8,64}", str(e.get("event_id", ""))) or str(e.get("date", "")) < cutoff:
            continue
        s = str(e.get("symbol") or "").upper().replace("-", ".")
        if s in ("", want):
            (own if s else market).append(e)
    newest = lambda rows: sorted(rows, key=lambda e: str(e.get("date", "")), reverse=True)   # noqa: E731
    picked = newest(own)[:8] + newest(market)[:6]
    lines = []
    for e in picked:
        text = " ".join(str(e.get(k) or "") for k in ("date", "source", "type", "symbol", "title"))
        lines.append(f"[{e['event_id']}] " + " ".join(text.replace("<", " ").replace(">", " ").split()))
    if not lines:
        return "", []
    block = llm_router.sanitize_untrusted("\n".join(lines), 3000)
    ids = [str(e["event_id"]) for e in picked if f"[{e['event_id']}]" in block]      # 정화·길이 제한에서 남은 것만
    return f"\n{block}\n근거로 쓴 이벤트는 signal_lineage 에 'event:<event_id>' 로 적어라.", ids


def _cite_events(raw: dict, event_ids) -> None:
    """모델이 실제로 인용한 event_id 만 'event:<id>' 로 남긴다. 제공하지 않은 event: 표기는 버린다."""
    lin = raw.get("signal_lineage") or []
    if not isinstance(lin, list):
        return
    cited = [f"event:{i}" for i in event_ids if any(i in str(x) for x in lin)]
    rest = [x for x in lin if not str(x).startswith("event:") and not any(i in str(x) for i in event_ids)]
    raw["signal_lineage"] = rest[:20 - len(cited)] + cited      # anip 은 앞 20개만 남기므로 인용 자리를 확보한다


def _llm_belief(task: str, prompt: str, callers, symbol: str, route=None, event_ids=()) -> tuple[dict | None, str | None]:
    """라우터로 질의해 ANIP 믿음 하나를 얻는다. 실패하면 (None, 사유). 응답의 가족을 실제 호출 가족으로 덮어쓴다."""
    res = (route or llm_router.route)(task, prompt, callers)
    if not res.get("ok"):
        return None, "llm_unavailable"
    try:
        raw = json.loads(re.search(r"\{.*\}", res["text"], re.S).group(0))
        raw["model_family"] = res["family"]
        raw["symbol"] = symbol
        raw.setdefault("agent_id", f"{res['family']}-{task}")
        raw.setdefault("model_id", f"{res['family']}:{res['tier']}")
        if event_ids:
            _cite_events(raw, event_ids)
        return anip.validate_belief(raw), None
    except (AttributeError, ValueError, TypeError, anip.AnipError) as e:
        return None, f"parse:{type(e).__name__}"


def gemini_down_in_pre(pre_file, sym: str) -> bool:
    """pre 단계가 이 종목에 대해 이미 Gemini 를 시도해 실패했는가(빈 목록이 기록됨). 같은 라운드에서 재호출하지 않는다."""
    d = common.load_json(pre_file, {}) or {}
    return sym in d and not d[sym]


def _news_text(symbol: str, market: dict, news) -> str:
    raw = news
    if raw is None:
        raw = market.get("news") if isinstance(market.get("news"), str) else ""
        if not raw:
            try:
                lines = (common.DATA / "news_digest.md").read_text(encoding="utf-8").splitlines()
                raw = "\n".join(ln for ln in lines if symbol in ln.upper())[:3000]
            except OSError:
                raw = ""
    return llm_router.sanitize_untrusted(raw, 3000)


def _stress_attacker(callers, route=None):
    def attack(fused: dict, family: str) -> dict:
        side = "숏" if belief_fusion.direction(fused) == "SHORT" else "롱"
        prompt = (f"반대 모델 가족({family}) 반증가로서 {fused.get('symbol')} {side} 믿음을 공격하라. 융합 p_up={fused.get('p_up'):.3f}, "
                  f"mu={fused.get('expected_return_bps'):.1f}bps. JSON 하나만: "
                  '{"penalties":{"regime_fragility":0~1,"tail_correlation":0~1,"liquidity_cliff":0~1,"factor_crowding":0~1,"hidden_event":0~1},'
                  '"veto_request":false,"evidence_ids":[]}. 설명 문장 금지.')
        task = "red_team_gemini" if family == "gemini" else "red_team_claude"     # 반대 가족이 공격한다
        res = (route or llm_router.route)(task, prompt, callers)
        if not res.get("ok"):
            raise RuntimeError("attacker unavailable")
        t = json.loads(re.search(r"\{.*\}", res["text"], re.S).group(0))
        t["attacker_family"] = res["family"]
        t["target_family"] = "gemini" if res["family"] == "claude" else "claude"
        return t
    return attack


def _micro_feats(symbol: str, now: datetime | None = None) -> dict:
    """신선한 미시구조 지표만. 호가·체결 시각이 없거나 오래됐으면 그 항목은 쓰지 않는다."""
    m = microstructure.load(symbol, common.DATA)
    if not m:
        return {}
    now = now or datetime.now(timezone.utc)

    def fresh(ts) -> bool:
        try:
            t = datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(timezone.utc)
        except ValueError:
            return False
        return abs((now - t).total_seconds()) <= MICRO_MAX_AGE_SEC

    f = _safe(lambda: microstructure.feats(m), {})
    keep = (("spread_bps", "liquidity_cliff") if fresh(m.get("book_ts")) else ()) + (("vpin",) if fresh(m.get("trade_ts")) else ())
    return {k: v for k, v in f.items() if k in keep}


# ── 2. 종목 한 개 ───────────────────────────────────────────────────────────
def run_symbol(symbol: str, charts=None, market: dict | None = None, callers: dict | None = None, router=None, news=None,
               debate_path=None, publish: bool = True, bus_path=None, use_llm: bool = True, calibration: dict | None = None,
               phase: str = "full", pre_path=None, corpus_path=None) -> dict:
    """한 종목의 인지 라운드. router 는 llm_router.route 대체(테스트 주입). 재질의는 정확히 최대 1회.
    phase: full(기본) | pre(사전확률+Gemini 만, Claude 호출 0, 버스 미발행) | fuse(debate_log 의 Claude 믿음 + pre 캐시의 Gemini 믿음 융합)."""
    sym = str(symbol).upper()
    market = market or {}
    prior, feats = _prior(sym, charts, market)
    rule = feats.get("falsification_rule", {})         # 봉 부족이면 빈 규칙(감시는 경보만)
    beliefs = [prior]
    roles: list[dict] = []
    notes: list[str] = []
    if phase == "pre":
        publish = False
    pre_file = Path(pre_path) if pre_path else common.DATA / "anip_pre.json"
    if use_llm:
        base = _summary(prior)
        cutoff_file = pre_file if phase == "fuse" else None
        cl = [] if phase == "pre" else _debate_beliefs(sym, debate_path, pre_file=cutoff_file)
        if not cl and phase == "full":
            b, why = _llm_belief("arbitrate", f"{sym} 방향 믿음({_BOTH})을 ANIP JSON 하나로만 낸다(model_family=claude). 사전확률: {base}. 스키마: {_SCHEMA}",
                                 callers, sym, router)
            cl = [b] if b else []
            if why:
                notes.append(f"claude:{why}")
        beliefs += cl
        events, event_ids = _corpus_block(sym, corpus_path)
        ctx = _news_text(sym, market, news) + events
        task = "corpus_macro" if len(ctx) > 2000 else "event_parse"
        g, why = None, None
        if phase == "fuse":          # pre 단계에서 받은 Gemini 믿음을 재사용한다(중복 호출 없음)
            for x in ((common.load_json(pre_file, {}) or {}).get(sym) or []):
                try:
                    g = anip.validate_belief(x)
                except anip.AnipError:
                    g = None
        if g is None and not (phase == "fuse" and gemini_down_in_pre(pre_file, sym)):
            g, why = _llm_belief(task, f"{sym} 뉴스·거시 방향 믿음({_BOTH})을 ANIP JSON 하나로만 낸다(model_family=gemini). 사전확률: {base}. 스키마: {_SCHEMA}\n{ctx}",
                                 callers, sym, router, event_ids)
        if phase == "pre":
            try:
                doc = common.load_json(pre_file, {}) or {}
                doc[sym] = [g] if g else []
                common.save_json(pre_file, doc)
            except Exception:      # noqa: BLE001
                pass
        if g:
            beliefs.append(g)
        elif why:
            notes.append(f"gemini:{why}")
        # gemini_role.py 의 분석 역할 믿음. 아래에서 이것 없는 결과를 상한으로 삼는다.
        roles = [] if phase == "pre" else _debate_beliefs(sym, debate_path, "gemini", cutoff_file)
    cal = calibration if calibration is not None else model_calibration.weights(anip.FAMILIES)
    unconfigured = bool(use_llm) and not gemini_client.available()      # 키 미설정 ≠ 런타임 실패
    expected = tuple(llm_router.fusion_expected_families()) or ("claude",) if unconfigured else EXPECTED
    fused = belief_fusion.fuse(beliefs, calibration=cal, expected_families=expected)
    if unconfigured:
        notes.append("gemini:unconfigured")
    escalated = None
    if fused.get("ok") and fused.get("need_more_data") and use_llm and phase != "pre":      # JSD>0.35: 정확히 1회만 재질의
        events, event_ids = _corpus_block(sym, corpus_path)
        ctx = _news_text(sym, market, news) + events
        extra, why = _llm_belief("event_parse", f"{sym}: 모델 가족 간 불일치(JSD={fused.get('jsd')}). 추가 사실로 ANIP JSON 하나만. 스키마: {_SCHEMA}\n{ctx}",
                                 callers, sym, router, event_ids)
        escalated = {"reason": f"jsd={fused.get('jsd')}>{belief_fusion.JSD_FLAG}", "ok": bool(extra), "why": why}
        if extra:
            beliefs.append(extra)
            fused = belief_fusion.fuse(beliefs, calibration=cal, expected_families=expected)
        try:
            import log_step
            log_step.stage(f"{sym}: 모델 불일치 에스컬레이션 1회 ({'성공' if extra else '실패'})")
        except Exception:     # noqa: BLE001
            pass
    if not fused.get("ok"):
        return {"symbol": sym, "ok": False, "fused": fused, "beliefs": beliefs, "stress": [], "stress_multiplier": 0.0, "kelly": 0.0,
                "escalated": escalated, "notes": notes, "published": False, "falsification_rule": rule}
    if unconfigured:          # 단일 가족 의견: 완만하게만 축소(줄이기만 한다)
        fused["size_multiplier"] = round(fused.get("size_multiplier", 0.0) * UNCONFIGURED_SHRINK, 5)
        fused["gemini_unconfigured"] = True
    attacker = _stress_attacker(callers, router) if use_llm and phase != "pre" else None
    if attacker and roles:       # 두 번 평가해도 공격 호출은 한 번
        attacker = _once(attacker)
    stress_feats = {"tail_corr": max(0.0, (feats.get("corr_qqq", 0.0) - 0.6) / 0.4) * 0.5, "event_risk": min(1.0, feats.get("branching", 0.0) * 0.5)}
    stress_feats.update(_micro_feats(sym))

    def size(f):
        side = belief_fusion.direction(f)
        stress = belief_fusion.falsify(f, attacker, stress_feats, side)
        stm = belief_fusion.stress_multiplier(stress)
        kelly = belief_fusion.kelly_fraction(f, stm)          # 현물 주문 게이트가 보는 값은 롱 전용
        short = belief_fusion.kelly_fraction(f, stm, side="SHORT") if side == "SHORT" else 0.0
        return side, stress, stm, kelly, short

    side, stress, stm, kelly, short = size(fused)
    if roles:      # Gemini 분석 역할은 줄이기만: 역할 믿음 없는 결과(fused)를 어떤 값도 넘지 못한다
        gem = [b for b in beliefs if b["model_family"] == "gemini"]
        low = min(roles + gem, key=lambda b: b["p_up"])                # Gemini 는 한 표만
        beliefs = [b for b in beliefs if b["model_family"] != "gemini"] + [low]
        with_roles = belief_fusion.fuse(beliefs, calibration=cal, expected_families=expected)
        if unconfigured:
            with_roles["size_multiplier"] = round(with_roles.get("size_multiplier", 0.0) * UNCONFIGURED_SHRINK, 5)
            with_roles["gemini_unconfigured"] = True
        r_side, r_stress, r_stm, r_kelly, r_short = size(with_roles)
        with_roles["size_multiplier"] = min(with_roles["size_multiplier"], fused["size_multiplier"])
        for key, mid in (("p_up", 0.5), ("expected_return_bps", 0.0)):     # 방향 확신도 키우지 않는다
            if abs(with_roles[key] - mid) > abs(fused[key] - mid):
                with_roles[key] = fused[key]
        short = min(r_short, short) if r_side == side else 0.0
        side = side if r_side == side else "FLAT"
        kelly, stm, fused = min(r_kelly, kelly), min(r_stm, stm), with_roles
        stress = r_stress
    fused["direction"] = side
    fused["short_kelly"] = round(short, 5)
    fused["ts_utc"] = anip.now_utc()
    if publish:
        anip_bus.publish(sym, beliefs, fused, stress, bus_path)
    return {"symbol": sym, "ok": True, "fused": fused, "beliefs": beliefs, "stress": stress, "stress_multiplier": round(stm, 5),
            "kelly": round(kelly, 5), "escalated": escalated, "notes": notes, "published": bool(publish),
            "falsification_rule": rule}


def _once(fn):
    box: list = []

    def call(*a, **k):
        if not box:
            box.append(fn(*a, **k))
        return box[0]
    return call


# ── 3. 여러 종목 + 브리프 ───────────────────────────────────────────────────
def _trigger(beliefs: list) -> str:
    order = {"quant_core": 0, "claude": 1, "gemini": 2}
    parts = [b.get("falsification_trigger", "") for b in sorted(beliefs, key=lambda b: order.get(b.get("model_family"), 9)) if b.get("falsification_trigger")]
    return " | ".join(parts)[:400]


def brief_row(res: dict) -> dict:
    f = res.get("fused") or {}
    return {"p_up": f.get("p_up"), "expected_return_bps": f.get("expected_return_bps"), "jsd": f.get("jsd"),
            "size_multiplier": f.get("size_multiplier", 0.0), "stress_multiplier": res.get("stress_multiplier", 0.0), "kelly": res.get("kelly", 0.0),
            "direction": f.get("direction", "FLAT"), "short_kelly": f.get("short_kelly", 0.0),
            "falsification_trigger": _trigger(res.get("beliefs") or []), "falsification_rule": res.get("falsification_rule", {}),
            "families_present": f.get("families_present", []),
            "escalated": bool(res.get("escalated")), "ok": bool(res.get("ok"))}


def run_round_symbols(symbols, charts=None, market: dict | None = None, callers: dict | None = None, router=None, news=None,
                      brief_path=None, publish: bool = True, bus_path=None, use_llm: bool = True, debate_path=None,
                      phase: str = "full", pre_path=None) -> dict:
    """종목마다 run_symbol 을 돌려 data/anip_brief.json 을 쓴다. 한 종목이 실패해도 나머지는 계속한다."""
    rows, results = {}, {}
    if phase == "pre":
        try:
            common.save_json(Path(pre_path) if pre_path else common.DATA / "anip_pre.json", {})
        except Exception:      # noqa: BLE001
            pass
    for s in dict.fromkeys(str(x).upper() for x in symbols or [] if x):
        try:
            res = run_symbol(s, charts, market, callers, router, news, debate_path, publish, bus_path, use_llm, phase=phase, pre_path=pre_path)
        except Exception as e:     # noqa: BLE001
            res = {"symbol": s, "ok": False, "fused": {}, "beliefs": [], "stress_multiplier": 0.0, "kelly": 0.0, "error": type(e).__name__}
        results[s] = res
        rows[s] = brief_row(res)
    doc = {"ts": anip.now_utc(), "symbols": rows}
    common.save_json(Path(brief_path) if brief_path else common.DATA / "anip_brief.json", doc)
    return {"brief": doc, "results": results}


def default_symbols(mode: str | None = None) -> list[str]:
    import engine
    import modes
    syms = list(engine.candidates(mode or modes.get_mode()))
    syms += list((common.load_state().get("positions") or {}))
    return list(dict.fromkeys(syms))[:12]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="", help="쉼표로 구분한 종목 (기본: 엔진 후보 + 보유)")
    ap.add_argument("--phase", choices=("full", "pre", "fuse"), default="full", help="pre: 사전확률+Gemini / fuse: Claude ANIP 융합·반증·발행")
    ap.add_argument("--no-llm", action="store_true", help="quant_core 사전확률만 쓴다")
    a = ap.parse_args(argv)
    syms = [s for s in a.symbols.replace(" ", "").split(",") if s] or default_symbols()
    out = run_round_symbols(syms, use_llm=not a.no_llm, phase=a.phase)
    for s, r in out["brief"]["symbols"].items():
        pu = r["p_up"]
        print(f"{s}: p_up={'-' if pu is None else f'{pu:.3f}'} jsd={r['jsd']} size={r['size_multiplier']} stress={r['stress_multiplier']} kelly={r['kelly']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
