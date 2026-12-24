#!/usr/bin/env python3
"""External, deterministic 100-point Fitness Verifier for Quant Trade Agent (V17 Medallion Frontier).

Read-only: scores Data Asymmetry (S1), Structural Arb & RD-Agent(Q) & Pre-Trade Netting (S2),
LOB Microstructure (MLOFI + Avellaneda-Stoikov)/Execution/Risk/Tax Physics (S3),
Production SRE & Security (S4), Code Quality & Entropy (S5), and Principal Command Desk / LP Reporting (S6).
"""
from __future__ import annotations

import argparse
import ast
import datetime
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
TESTS = ROOT / "tests"
DATA = ROOT / "data"
DASHBOARD = ROOT / "dashboard"
DOCS = ROOT / "docs"


def _exists_any(patterns: list[str]) -> bool:
    return any(any(ROOT.glob(pat)) for pat in patterns)


def _read_text(p: pathlib.Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _load_json(p: pathlib.Path) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _run(cmd: list[str], timeout: int = 120) -> tuple[int, str, str]:
    try:
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout or "", r.stderr or ""
    except (OSError, subprocess.TimeoutExpired) as e:
        return 124, "", str(e)


def _py_exe() -> str:
    venv = ROOT / ".venv" / "bin" / "python"
    return str(venv) if venv.is_file() and os.access(venv, os.X_OK) else sys.executable


# S1: Orthogonal Multi-Venue & PIT Data Foundry (0..18)
def score_s1_data() -> dict[str, Any]:
    pts = 0.0
    gaps: list[str] = []
    sources = {
        "fred_macro": (["market_data/lake/fred*", "market_data/fred*", "data/research/*fred*"], 2.5),
        "cftc_cot": (["market_data/lake/cot*", "market_data/cot*", "data/research/*cot*"], 2.0),
        "ken_french_1926": (["market_data/lake/*french*", "market_data/*french*", "data/research/*french*"], 3.0),
        "global_cross_asset": (["market_data/cross_asset/*.csv*", "market_data/lake/cross_asset/*"], 1.5),
        "cme_futures": (["market_data/cme_futures/*.csv*"], 1.5),
        "options_iv_chains": (["market_data/options*", "data/options*", "market_data/lake/options*"], 2.5),
        "funding_basis_history": (["market_data/lake/*funding*", "market_data/lake/*basis*", "data/research/*funding*", "data/research/*basis*"], 2.5),
        "sec_pit_and_quality": (["scripts/sec_xbrl_pit.py", "scripts/data_quality.py"], 2.5),
    }
    found = {}
    for key, (pats, w) in sources.items():
        ok = _exists_any(pats)
        found[key] = ok
        if ok:
            pts += w
        else:
            gaps.append(f"S1 데이터 미수집/미구축: {key} ({pats[0]})")
    return {"score": round(min(pts, 18.0), 2), "max": 18.0, "details": {"sources": found}, "gaps": gaps}


# S2: Medallion Frontier — RD-Agent(Q), Structural Arbitrage, Alpha Netting & Statistical Proof (0..30)
def score_s2_alpha() -> dict[str, Any]:
    pts = 0.0
    gaps: list[str] = []
    details: dict[str, Any] = {}

    # 1. RD-Agent(Q) Factor-Model Co-Evolution with Knowledge Forest + Bandit (5 pts)
    rd_files = [ROOT / p for p in ("scripts/rd_agent_quant.py", "scripts/quant_core/rd_agent_quant.py") if (ROOT / p).exists()]
    if rd_files:
        txt = _read_text(rd_files[0]).lower()
        pts += 2.0
        if any(k in txt for k in ("bandit", "ucb", "thompson")):
            pts += 1.5
        else:
            gaps.append("S2 rd_agent_quant.py에 Multi-Armed Bandit 스케줄러 없음")
        if any(k in txt for k in ("knowledge_forest", "forest", "hypothesis")):
            pts += 1.5
        else:
            gaps.append("S2 rd_agent_quant.py에 Knowledge Forest 영속 지식 트리 없음")
    else:
        gaps.append("S2 RD-Agent(Q) 팩터-모델 공진화 엔진(scripts/rd_agent_quant.py) 미구축")

    # 2. Structural Arbitrage Lab: Cash-and-Carry Basis, Funding Rate, Put-Call/Dispersion, Frontier (6 pts)
    arb_files = [ROOT / p for p in ("scripts/structural_arb_lab.py", "scripts/quant_core/structural_arb.py") if (ROOT / p).exists()]
    if arb_files:
        txt = _read_text(arb_files[0]).lower()
        pts += 2.0
        for feat, keys, w in (
            ("cash_and_carry_basis", ("basis", "cash_and_carry", "carry"), 1.5),
            ("funding_or_parity", ("funding", "put_call", "parity", "dispersion"), 1.5),
            ("breadth_capacity_frontier", ("breadth", "capacity", "grinold", "sharpe_ceiling"), 1.0),
        ):
            if any(k in txt for k in keys):
                pts += w
            else:
                gaps.append(f"S2 structural_arb_lab.py에 {feat} 구현 누락")
    else:
        gaps.append("S2 구조적 차익거래 실험실(scripts/structural_arb_lab.py: 베이시스·펀딩비·패리티/분산·용량한계) 미구축")

    # 3. Unified Signal Combiner & Pre-Trade Internal Crossing / Netting (5 pts)
    comb_files = [ROOT / p for p in ("scripts/alpha_combiner.py", "scripts/quant_core/alpha_combiner.py") if (ROOT / p).exists()]
    if comb_files:
        txt = _read_text(comb_files[0]).lower()
        pts += 2.0
        if any(k in txt for k in ("orthogonal", "gram_schmidt", "residual", "decorrel")):
            pts += 1.5
        else:
            gaps.append("S2 alpha_combiner에 시그널 직교화 없음")
        if any(k in txt for k in ("netting", "crossing", "no_trade", "l1", "turnover_sav")):
            pts += 1.5
        else:
            gaps.append("S2 alpha_combiner에 사전 내부 네팅(Internal Crossing) 없음")
    else:
        gaps.append("S2 시그널 결합·사전 네팅 엔진(scripts/alpha_combiner.py) 미구축")

    # 4. Forward OOS Hash-Chained Ledger + Anytime-Valid e-Value (4 pts)
    fwd = DATA / "research" / "forward_ledger.jsonl"
    if _exists_any(["scripts/quant_core/anytime_valid.py"]):
        pts += 1.0
    else:
        gaps.append("S2 상시유효 e-value 모듈(scripts/quant_core/anytime_valid.py) 미구축")
    if fwd.exists():
        n_lines = len([ln for ln in _read_text(fwd).splitlines() if ln.strip()])
        details["forward_days"] = n_lines
        pts += 1.5 if n_lines >= 1 else 0.0
        if n_lines >= 5:
            pts += 0.75
        if n_lines >= 20:
            pts += 0.75
    else:
        details["forward_days"] = 0
        gaps.append("S2 전진검증 원장(data/research/forward_ledger.jsonl) 미생성")

    # 5. Empirical Evidence Across Crises & Net Sharpe Frontier (10 pts)
    evidence_paths = [
        ROOT / ".solo_cto" / "PARETO_FRONTIER.json",
        DATA / "research" / "pareto_frontier.json",
        DATA / "research" / "crisis_lab_result.json",
        DATA / "research" / "structural_arb_result.json",
        DATA / "research" / "alpha_combiner_result.json",
    ]
    best_sharpe = None
    crisis_tested = False
    passed_any = False
    for ep in evidence_paths:
        doc = _load_json(ep)
        if not isinstance(doc, dict):
            continue
        blob = json.dumps(doc, ensure_ascii=False)
        if any(y in blob for y in ("2008", "2000", "2022")):
            crisis_tested = True
        for k in ("best_net_sharpe", "net_sharpe", "sharpe", "oos_sharpe"):
            v = doc.get(k)
            if isinstance(v, (int, float)) and (best_sharpe is None or v > best_sharpe):
                best_sharpe = float(v)
        if doc.get("passed") or doc.get("gate_pass") or doc.get("verdict") == "PASS":
            passed_any = True
    verdict_doc = _load_json(DOCS / "quant_research" / "verdict.json") or {}
    if verdict_doc.get("verdict") == "PASS":
        passed_any = True

    if crisis_tested:
        pts += 3.0
    else:
        gaps.append("S2 다중위기(2000·2008·2022) 실데이터 검증 산출물 부재")
    if best_sharpe is not None and best_sharpe >= 1.0:
        pts += 2.0
    if best_sharpe is not None and best_sharpe >= 1.8:
        pts += 2.0
    if passed_any:
        pts += 3.0
    else:
        gaps.append("S2 엄격 통계 관문(DSR_eff/PBO/SPA/2x비용/e-value) 통과 알파/차익 후보 미달성")

    details.update(crisis_tested=crisis_tested, best_sharpe=best_sharpe, passed_any=passed_any)
    return {"score": round(min(pts, 30.0), 2), "max": 30.0, "details": details, "gaps": gaps}


# S3: Microstructure (MLOFI + Avellaneda-Stoikov), Risk Physics, Execution & Korean Tax/FX (0..22)
def score_s3_micro_risk_exec() -> dict[str, Any]:
    pts = 0.0
    gaps: list[str] = []

    kernel = [
        "scripts/risk_calculator.py",
        "scripts/risk_policy.py",
        "scripts/loss_guard.py",
        "scripts/futures_risk.py",
        "scripts/safety.py",
        "scripts/broker_router.py",
    ]
    missing_k = [f for f in kernel if not (ROOT / f).exists()]
    if not missing_k:
        pts += 5.0
    else:
        gaps.append(f"S3 리스크 커널 누락: {missing_k}")

    lob_files = [ROOT / p for p in ("scripts/quant_core/lob_microstructure.py", "scripts/microstructure.py") if (ROOT / p).exists()]
    lob_txt = "\n".join(_read_text(f).lower() for f in lob_files)
    if any(k in lob_txt for k in ("mlofi", "multi_level_ofi", "order_flow_imbalance")):
        pts += 3.0
    else:
        gaps.append("S3 다계층 주문흐름 불균형(MLOFI, Kolm-Turiel-Westray 2023) 미구현")
    if any(k in lob_txt for k in ("avellaneda", "reservation_price", "optimal_spread", "inventory_risk")):
        pts += 3.0
    else:
        gaps.append("S3 Avellaneda-Stoikov(2008) 최적 마켓메이킹·재고/역선택 모델 미구현")

    comps = {
        "event_backtester": (["scripts/event_backtester.py"], 3.0),
        "cost_models": (["scripts/quant_core/cost_models.py", "scripts/quant_core/execution_tca.py"], 2.0),
        "stress_monte_carlo": (["scripts/stress_monte_carlo.py"], 3.0),
        "korean_tax_fx": (["scripts/tax_fx_engine.py"], 3.0),
    }
    comp_ok = {}
    for name, (pats, w) in comps.items():
        ok = _exists_any(pats)
        comp_ok[name] = ok
        if ok:
            pts += w
        else:
            gaps.append(f"S3 체결·위험·세금 모듈 미구축: {name} ({pats[0]})")

    return {"score": round(min(pts, 22.0), 2), "max": 22.0, "details": {"missing_kernel": missing_k, "components": comp_ok}, "gaps": gaps}


# S4: Production SRE, Order FSM, Broker Reconciliation & Security (0..12)
def score_s4_sre() -> dict[str, Any]:
    pts = 0.0
    gaps: list[str] = []
    details: dict[str, Any] = {}
    mods = {
        "order_fsm": (["scripts/order_fsm.py"], 3.5),
        "reconcile": (["scripts/reconcile.py"], 3.5),
        "falsification_watchdog": (["scripts/falsification_watchdog.py"], 1.5),
    }
    for name, (pats, w) in mods.items():
        if _exists_any(pats):
            pts += w
        else:
            gaps.append(f"S4 실전 운영 모듈 미구축: {name} ({pats[0]})")
    if (SCRIPTS / "publish.py").exists():
        rc, out, err = _run([_py_exe(), "scripts/publish.py", "--check"], timeout=60)
        details["publish_check_rc"] = rc
        if rc == 0:
            pts += 3.5
        else:
            gaps.append(f"S4 publish.py --check 실패 (rc={rc}): {(out + err).strip()[:140]}")
    return {"score": round(min(pts, 12.0), 2), "max": 12.0, "details": details, "gaps": gaps}


# S5: Code Quality, AST Cleanliness & Test Health (0..9)
def score_s5_code_quality(fast: bool = False) -> dict[str, Any]:
    pts = 0.0
    gaps: list[str] = []
    details: dict[str, Any] = {}
    syntax_errs, dup_defs, stub_hits = [], [], []
    py_files = sorted(SCRIPTS.rglob("*.py")) if SCRIPTS.exists() else []
    for fp in py_files:
        if "__pycache__" in fp.parts:
            continue
        src = _read_text(fp)
        try:
            tree = ast.parse(src, filename=str(fp))
        except SyntaxError as e:
            syntax_errs.append(f"{fp.relative_to(ROOT)}:{e.lineno}")
            continue
        seen: set[str] = set()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.name in seen:
                    dup_defs.append(f"{fp.relative_to(ROOT)}:{node.name}")
                seen.add(node.name)
        if re.search(r"\b(NotImplementedError|TODO\b|FIXME\b)", src) and "ABC" not in src and "abstractmethod" not in src:
            stub_hits.append(str(fp.relative_to(ROOT)))

    if not syntax_errs and not dup_defs:
        pts += 2.5
    else:
        gaps.append(f"S5 문법/중복정의 오류: {(syntax_errs + dup_defs)[:5]}")
    if len(stub_hits) <= 2:
        pts += 1.5
    else:
        gaps.append(f"S5 스텁/TODO 잔존 ({len(stub_hits)}파일): {stub_hits[:4]}")

    if fast:
        pts += 2.5
        details["pytest"] = "skipped (--fast)"
    elif TESTS.exists():
        rc, out, err = _run([_py_exe(), "-m", "pytest", "-q", "tests"], timeout=300)
        tail = " | ".join((out + "\n" + err).strip().splitlines()[-3:])
        details["pytest_rc"] = rc
        details["pytest_tail"] = tail
        if rc == 0:
            pts += 5.0
        else:
            gaps.append(f"S5 pytest 실패: {tail[:160]}")
    return {"score": round(min(pts, 9.0), 2), "max": 9.0, "details": details, "gaps": gaps}


# S6: Monochrome Terminal, XSS Guard, LP Reports & Screenshots (0..9)
def score_s6_ui_reports() -> dict[str, Any]:
    pts = 0.0
    gaps: list[str] = []
    blue_hits = []
    if (DASHBOARD / "css").exists():
        for css in sorted((DASHBOARD / "css").glob("*.css")):
            for m in re.finditer(r"#(007aff|0a84ff|2563eb|3b82f6|1d4ed8|0284c7)\b", _read_text(css), re.I):
                blue_hits.append(f"{css.name}:{m.group(0)}")
        if not blue_hits:
            pts += 2.0
        else:
            gaps.append(f"S6 무채색 원칙 위반(파랑 색): {blue_hits[:4]}")

    js_files = [j for j in (sorted(DASHBOARD.rglob("*.js")) if DASHBOARD.exists() else []) if "vendor" not in j.parts]
    inner_hits = [str(j.relative_to(ROOT)) for j in js_files if ".innerHTML" in _read_text(j)]
    if js_files and not inner_hits:
        pts += 2.0
    elif inner_hits:
        gaps.append(f"S6 XSS 방어 위반(.innerHTML): {inner_hits[:4]}")

    if shutil.which("osascript") and js_files:
        js_errs = []
        for j in js_files:
            cleaned = re.sub(r"^\s*(import|export)\b.*$", "", _read_text(j), flags=re.M)
            rc, _, err = _run(["osascript", "-l", "JavaScript", "-e", f"new Function({json.dumps(cleaned)})"], timeout=10)
            if rc != 0:
                js_errs.append(f"{j.relative_to(ROOT)}:{err.strip()[:60]}")
        if not js_errs:
            pts += 1.5
        else:
            gaps.append(f"S6 JS 문법 오류: {js_errs[:3]}")
    else:
        pts += 1.0

    rep_files = sorted((DATA / "reports").glob("*daily*.md")) if (DATA / "reports").exists() else []
    if rep_files:
        rtxt = _read_text(rep_files[-1])
        if "주인님" in rtxt and not re.search(r'\{\s*"[a-zA-Z_]+"\s*:', rtxt):
            pts += 2.0
        else:
            gaps.append(f"S6 최신 리포트({rep_files[-1].name}) 포맷/Raw JSON 점검 필요")
    else:
        gaps.append("S6 일일 리포트 미생성")

    shots = list(ROOT.glob(".solo_cto/*screenshot*.png")) + list(ROOT.glob("data/reports/*screenshot*.png"))
    if shots:
        pts += 1.5
    else:
        gaps.append("S6 맥북/아이폰 실화면 스크린샷 검증 부재")
    return {"score": round(min(pts, 9.0), 2), "max": 9.0, "details": {"blue_hits": blue_hits, "shots": len(shots)}, "gaps": gaps}


def evaluate(fast: bool = False) -> dict[str, Any]:
    pillars = {
        "S1_data_pit": score_s1_data(),
        "S2_medallion_arb_rd": score_s2_alpha(),
        "S3_lob_risk_tax": score_s3_micro_risk_exec(),
        "S4_sre_security": score_s4_sre(),
        "S5_code_quality": score_s5_code_quality(fast=fast),
        "S6_ui_lp_reports": score_s6_ui_reports(),
    }
    total = round(sum(p["score"] for p in pillars.values()), 2)
    max_total = round(sum(p["max"] for p in pillars.values()), 2)
    ranked = sorted(((k, round(p["max"] - p["score"], 2), p["gaps"]) for k, p in pillars.items()), key=lambda x: -x[1])
    top_bottlenecks = [{"pillar": k, "headroom": h, "gaps": g[:4]} for k, h, g in ranked if h > 0]
    return {
        "ts_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "total_score": total,
        "max_score": max_total,
        "pillars": pillars,
        "top_bottlenecks": top_bottlenecks,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Quant Trade Agent V17 External 100-Point Fitness Verifier")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--fast", action="store_true")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    res = evaluate(fast=args.fast)
    if args.out:
        out_p = pathlib.Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"=== V17 MEDALLION FRONTIER SCOREBOARD: {res['total_score']:.1f} / {res['max_score']:.0f} ({res['ts_utc']}) ===")
        for name, p in res["pillars"].items():
            n = int(round((p["score"] / p["max"]) * 10))
            print(f"  {name:<20} [{'#' * n + '-' * (10 - n)}] {p['score']:5.1f} / {p['max']:4.0f}")
        print("\n[최우선 병목 Top 3]")
        for b in res["top_bottlenecks"][:3]:
            print(f"  - {b['pillar']} (+{b['headroom']:.1f}점 여지):")
            for g in b["gaps"][:3]:
                print(f"      * {g}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
