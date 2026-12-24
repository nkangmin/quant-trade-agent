#!/usr/bin/env bash
# ==============================================================================
# Quant Trade Agent — V17.0 Medallion Frontier & RD-Agent(Q) Cybernetic OS
# ==============================================================================
# Upgraded Cybernetic Harness:
#   1. Installs/verifies external immutable scripts/firm_scorecard.py (V17, 0..100)
#   2. SHA-256 tamper seals on Risk Kernel + firm_scorecard.py + forward_ledger
#      prefix -> AUTO-REVERTS tampering immediately!
#   3. Scores BEFORE & AFTER every session, tracks Delta-Score in
#      .solo_cto/score_history.jsonl, injects top bottlenecks
#   4. PID-tracked file tailing (ZERO pipe deadlock on background dashboard.py)
#   5. macOS Bash 3.2 set -u safe empty-array expansion
#   6. Exact quota exhaustion -> sleep until resetsAt + 90s -> AUTO-RESUME
#   7. Owner-only controls: .solo_cto/USER_PAUSE & .solo_cto/USER_STOP
#
# Usage:
#   caffeinate -i bash run_v17_medallion.sh --full-auto
#   CLAUDE_MODEL=claude-opus-5-6 caffeinate -i bash run_v17_medallion.sh --full-auto
# ==============================================================================
set -euo pipefail

# 1. Resolve repository root
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT=""
if [ -d "$SCRIPT_DIR/scripts" ] && [ -d "$SCRIPT_DIR/tests" ]; then
  REPO_ROOT="$SCRIPT_DIR"
else
  shopt -s nullglob
  for p in \
    "$HOME/Library/CloudStorage"/GoogleDrive-*/"내 드라이브/개인 프로젝트/웹/quant-trade-agent" \
    "$HOME/Library/CloudStorage"/GoogleDrive-*/"My Drive/개인 프로젝트/웹/quant-trade-agent" \
    "$HOME/Google Drive/내 드라이브/개인 프로젝트/웹/quant-trade-agent" \
    "$HOME/Google Drive/My Drive/개인 프로젝트/웹/quant-trade-agent" \
    "$HOME/Documents/quant-trade-agent"
  do
    if [ -d "$p/scripts" ] && [ -d "$p/tests" ]; then
      REPO_ROOT="$p"
      break
    fi
  done
  shopt -u nullglob
fi

if [ -z "$REPO_ROOT" ]; then
  echo "[ERROR] quant-trade-agent 저장소 루트를 찾지 못했습니다."
  exit 1
fi

cd "$REPO_ROOT"
echo "[INIT] Repository: $REPO_ROOT"

# 2. Options & Environment
PERM_FLAGS=(--permission-mode acceptEdits)
if [ "${1:-}" = "--full-auto" ]; then
  PERM_FLAGS=(--dangerously-skip-permissions)
  echo "[MODE] FULL-AUTO V17 Medallion Frontier OS (--dangerously-skip-permissions)"
else
  echo "[MODE] Safe auto-edit mode (--permission-mode acceptEdits)"
fi

MAX_SESSIONS="${MAX_SESSIONS:-0}"
MIN_QUOTA_PCT="${MIN_QUOTA_PCT:-3}"
RESET_BUFFER_SEC="${RESET_BUFFER_SEC:-90}"
POLL_CHUNK_SEC="${POLL_CHUNK_SEC:-60}"
NOTIFY_TELEGRAM="${NOTIFY_TELEGRAM:-1}"

STATE_DIR="$REPO_ROOT/.solo_cto"
LOG_FILE="$STATE_DIR/supervisor_v17.log"
PROMPT_FILE="$STATE_DIR/master_prompt_v17.txt"
EMPTY_MCP="$STATE_DIR/empty_mcp.json"
HANDOVER_FILE="$STATE_DIR/HANDOVER.json"
USER_STOP_FILE="$STATE_DIR/USER_STOP"
USER_PAUSE_FILE="$STATE_DIR/USER_PAUSE"
LEGACY_PAUSE_FILE="$STATE_DIR/PAUSE"
LEGACY_STOP_FILE="$STATE_DIR/STOP"
LIVE_QUOTA="$STATE_DIR/live_quota.json"
STREAM_FMT="$STATE_DIR/stream_fmt_v17.py"
SCORECARD_SCRIPT="$REPO_ROOT/scripts/firm_scorecard.py"
SCORE_JSON="$STATE_DIR/latest_scorecard.json"
SCORE_HIST="$STATE_DIR/score_history.jsonl"
SEAL_DIR="$STATE_DIR/immutable_seal"

mkdir -p "$STATE_DIR" "$SEAL_DIR"

# 3. Verify CLI & Python
if ! command -v claude >/dev/null 2>&1; then
  echo "[ERROR] 'claude' CLI를 찾을 수 없습니다."
  exit 1
fi

PY="$REPO_ROOT/.venv/bin/python"
if [ ! -x "$PY" ]; then
  PY="python3"
fi

# 4. Hard Paper-Trading Safety Lock (NEVER prints .env)
if [ -f "$REPO_ROOT/.env" ]; then
  if grep -Eq '^[[:space:]]*PAPER_TRADING[[:space:]]*=[[:space:]]*(false|False|FALSE|0)[[:space:]]*$' "$REPO_ROOT/.env"; then
    echo "[ABORT] .env에 PAPER_TRADING=False가 감지되었습니다. 무인 루프는 모의투자 전용입니다."
    exit 1
  fi
fi

# 5. Ensure .solo_cto/ is gitignored
if [ -f "$REPO_ROOT/.gitignore" ]; then
  if ! grep -Eq '^[[:space:]]*\.solo_cto/?[[:space:]]*$' "$REPO_ROOT/.gitignore"; then
    printf '\n# Claude V17 Medallion Frontier OS runtime state\n.solo_cto/\n' >> "$REPO_ROOT/.gitignore"
    echo "[SAFE] Added .solo_cto/ to .gitignore"
  fi
fi

# 6. Clear stray legacy pause/stop files
for stray in "$LEGACY_PAUSE_FILE" "$LEGACY_STOP_FILE"; do
  if [ -f "$stray" ]; then
    rm -f "$stray"
    echo "[CLEAN] Removed legacy $(basename "$stray")"
  fi
done

# 7. Non-destructive Git safety branch
BACKUP_BRANCH="backup/pre-v17-$(date +%Y%m%d-%H%M%S)"
if git rev-parse --is-inside-work-tree >/dev/null 2>&1 && git rev-parse --verify HEAD >/dev/null 2>&1; then
  git branch "$BACKUP_BRANCH" HEAD >/dev/null 2>&1 || true
  echo "[BACKUP] Safety branch created: $BACKUP_BRANCH"
fi

# 8. Install/update immutable external verifier scripts/firm_scorecard.py
cat > "$SCORECARD_SCRIPT" <<'EOF_SCORECARD'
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
EOF_SCORECARD
chmod +x "$SCORECARD_SCRIPT"
echo "[VERIFIER] Installed V17 external 100-point verifier: scripts/firm_scorecard.py"

# 9. Sever external MCP servers
cat > "$EMPTY_MCP" <<'EOF_MCP'
{"mcpServers": {}}
EOF_MCP

# 10. PID-tracked live Korean stream formatter (ZERO pipe deadlock!)
cat > "$STREAM_FMT" <<'EOF_FMT'
import datetime, json, os, pathlib, sys, time

out_path = pathlib.Path(sys.argv[1])
log_path = pathlib.Path(sys.argv[2])
quota_path = pathlib.Path(sys.argv[3])
pid = int(sys.argv[4])

def pid_alive(p: int) -> bool:
    try:
        os.kill(p, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True

def emit(msg: str, log_f):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    log_f.write(line + "\n")
    log_f.flush()

def record_rate_limit(ev: dict):
    info = ev.get("rate_limit_info") if isinstance(ev, dict) else None
    if not isinstance(info, dict) or info.get("errorCode") == "credits_required":
        return
    windows = info.get("unifiedWindows") or {info.get("rateLimitType", "five_hour"): info}
    merged = {}
    if quota_path.exists():
        try:
            merged = json.loads(quota_path.read_text(encoding="utf-8")).get("windows", {})
        except Exception:
            merged = {}
    changed = False
    for name, w in windows.items():
        if not isinstance(w, dict):
            continue
        status = str(w.get("status") or info.get("status") or "")
        used = w.get("utilization")
        reset = w.get("resetsAt")
        if reset and (used is not None or status == "rejected"):
            merged[name] = {
                "utilization": float(used if used is not None else 1.0),
                "resetsAt": float(reset),
                "status": status,
            }
            changed = True
    if changed:
        quota_path.write_text(
            json.dumps({"ts": datetime.datetime.now().timestamp(), "windows": merged}, ensure_ascii=False),
            encoding="utf-8",
        )

def summarize_tool(name: str, inp: dict) -> str:
    if not isinstance(inp, dict):
        return name
    if name == "Bash":
        return f"Bash: {str(inp.get('command', '')).replace(chr(10), ' ').strip()[:140]}"
    if name in ("Read", "Edit", "Write", "MultiEdit"):
        return f"{name}: {inp.get('file_path') or inp.get('path') or ''}"
    if name in ("Glob", "Grep"):
        return f"{name}: {inp.get('pattern', '')} {inp.get('path', '')}".strip()
    if name in ("Agent", "Task"):
        model = str(inp.get("model") or inp.get("subagent_type") or "")
        desc = str(inp.get("description") or inp.get("prompt") or "").replace("\n", " ").strip()
        return f"서브에이전트({model}): {desc[:120]}" if model else f"서브에이전트: {desc[:120]}"
    return f"{name}: {str(inp)[:100]}"

def handle_line(raw: str, log_f):
    s = raw.strip()
    if not s:
        return
    if not s.startswith("{"):
        emit(f"[시스템] {s[:200]}", log_f)
        return
    try:
        ev = json.loads(s)
    except Exception:
        emit(f"[출력] {s[:200]}", log_f)
        return
    if ev.get("type") == "rate_limit_event" or "rate_limit_info" in ev:
        record_rate_limit(ev)
        return
    sub = "  ↳ " if ev.get("parent_tool_use_id") else ""
    etype = ev.get("type", "")
    if etype == "system":
        stype = ev.get("subtype", "")
        if stype == "init":
            emit(f"[시작] 세션 가동 (model={ev.get('model', 'claude')})", log_f)
        elif stype == "compact_boundary":
            emit("[압축] 컨텍스트 자동 압축 완료 -> .solo_cto/ 상태 복원 진행", log_f)
    elif etype == "assistant":
        content = (ev.get("message") or {}).get("content") or []
        if isinstance(content, list):
            for blk in content:
                if not isinstance(blk, dict):
                    continue
                if blk.get("type") == "tool_use":
                    emit(f"{sub}[작업] {summarize_tool(blk.get('name', '?'), blk.get('input', {}))}", log_f)
                elif blk.get("type") == "text":
                    txt = str(blk.get("text", "")).strip()
                    if txt:
                        lines = txt.splitlines()
                        extra = f" (+{len(lines)-1}줄)" if len(lines) > 1 else ""
                        emit(f"{sub}[판단] {lines[0][:180]}{extra}", log_f)
    elif etype == "user":
        content = (ev.get("message") or {}).get("content") or []
        if isinstance(content, list):
            for blk in content:
                if isinstance(blk, dict) and blk.get("type") == "tool_result" and blk.get("is_error"):
                    err = str(blk.get("content", "")).replace("\n", " ").strip()[:160]
                    emit(f"{sub}[오류감지] {err}", log_f)
    elif etype == "result":
        turns = ev.get("num_turns", "?")
        dur = (ev.get("duration_ms") or 0) / 1000.0
        emit(f"[세션종료] turns={turns} · {dur:.1f}s · error={ev.get('is_error', False)}", log_f)
        res = str(ev.get("result", "")).strip()
        if res:
            for line in res.splitlines()[:30]:
                emit(f"  {line}", log_f)

for _ in range(50):
    if out_path.exists():
        break
    time.sleep(0.05)

buf = ""
try:
    with open(out_path, "r", encoding="utf-8", errors="replace") as raw_f, \
         open(log_path, "a", encoding="utf-8", errors="replace") as log_f:
        while True:
            chunk = raw_f.read()
            if chunk:
                buf += chunk
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    handle_line(line, log_f)
                continue
            if not pid_alive(pid):
                time.sleep(0.15)
                rem = raw_f.read()
                if rem:
                    buf += rem
                if buf.strip():
                    for line in buf.splitlines():
                        handle_line(line, log_f)
                break
            time.sleep(0.15)
except BrokenPipeError:
    pass
EOF_FMT

# 11. Write V17 Prompt
cat > "$PROMPT_FILE" <<'EOF_V17_PROMPT'
# QUANT-TRADE-AGENT V17 — MEDALLION FRONTIER & STRUCTURAL ARBITRAGE OS

You are operating autonomously (Claude Code solo; zero Cowork/Antigravity/Gemini/Codex runtime calls) inside a **tamper-proof cybernetic harness** scored externally (`0..100`) by `scripts/firm_scorecard.py` before and after every session.
Always use relative paths (`./scripts/...`, `./data/...`, `./tests/...`) in Bash commands.

## 1. UNBOUNDED RESEARCH STRETCH GOAL (WHY MEDALLION MADE +76% WHEN RIEF LOST -22.6%)
The Principal's ambition is **statistical profit certainty and maximum sustainable compounding** — breaking completely out of the retail trap (daily close-to-close long-only US equities on 30bps round-trip cost, which mathematically caps Breadth and Sharpe and produced 0/41 rejections).
Do NOT weaken statistical gates or fabricate returns; instead, **re-architect the arena, mathematics, execution, and discovery engine** to push the true net-of-cost Sharpe, Breadth, and Drawdown Resilience to their physical frontier:

1. **Structural & Mechanical Arbitrage First (`scripts/structural_arb_lab.py`):**
   - Stop relying 100% on noisy directional guessing. Engineer causal research & simulation modules for mechanical / relative-value premia:
     * **Cash-and-Carry Basis & Calendar Spread Arbitrage** (CME futures vs spot ETF parity + real `^IRX` carry),
     * **Delta-Neutral Perpetual Funding-Rate Arbitrage Simulator** (using free public historical funding-rate data from major exchanges for research/paper analysis — NEVER routed to Toss; explicitly modeling fee drag, basis risk, and forced reversal exits!),
     * **Put-Call Parity / Box Spread / Volatility Dispersion Arbitrage** (index vol vs constituent vol from `options_snapshot.py` + VIX/VIX3M),
     * **Venue & Breadth Physical Frontier Calculator** (`grinold_kahn_frontier`): mathematically compute exact `(IC, Breadth, Cost_bps, Safe_Leverage)` surfaces across Toss US Spot vs CME Futures vs Options vs 24/7 Perp Venues so `주인님` sees the exact structural ROI of each venue!
2. **Limit Order Book Microstructure & Optimal Market Making (`scripts/quant_core/lob_microstructure.py`):**
   - Implement **Kolm–Turiel–Westray (2023) Multi-Level Order Flow Imbalance (`MLOFI`)** extracting multi-horizon short-term mid-price alpha from orderbook snapshots/ticks.
   - Implement **Avellaneda–Stoikov (2008) & Guéant–Lehalle–Tapia (2013) Optimal Market Making** (reservation price `r(s,q,t) = s - q*gamma*sigma^2*(T-t)`, optimal spread `delta_a + delta_b`, inventory risk & adverse selection skew) with realistic queue/fill simulation so we can measure maker-rebate vs taker-cost alpha!
3. **RD-Agent(Q) Factor-Model Co-Evolution Engine (`scripts/rd_agent_quant.py`):**
   - Implement Microsoft Research's **RD-Agent(Q)** closed-loop architecture: a persistent **Knowledge Forest** (`data/research/knowledge_forest.json`) + **Multi-Armed Bandit Scheduler** (UCB1 / Thompson) that adaptively allocates R&D compute between (a) orthogonal data/feature discovery, (b) model-family innovation (linear/kernel/tree/regime-conditioned), and (c) execution/turnover reduction — achieving higher net Sharpe with *fewer, cleaner factors*!
4. **Pre-Trade Signal Netting & Cost-Tax Convex Optimizer (`scripts/alpha_combiner.py`):**
   - Combine orthogonal white-box signals (Counterparty Mechanism declared BEFORE backtesting!) at the signal vector level so opposing orders cross internally at 0 bps, then solve ONE convex utility problem incorporating RMT/Tyler risk, L1 no-trade zone, L3/2 Almgren-Chriss impact, and Korean 22% CGT / 15% dividend WHT / USD-KRW FX drag (`scripts/tax_fx_engine.py`).
5. **Real-Money Hardening & Principal Command Desk (`S4..S6`):**
   - Complete crash-safe WAL `scripts/order_fsm.py`, `scripts/reconcile.py`, `scripts/event_backtester.py`, `scripts/stress_monte_carlo.py`, Abstraction Police dead-code/duplication cleanup, monochrome Apple-style terminal (`무채색, 파랑 금지`, headless MacBook+iPhone screenshots), and crisp Korean LP reports (`주인님` 보고체).

## 2. IMMUTABLE HARNESS LAWS (SHA-256 TAMPER-SEALED BY OUTER DAEMON)
1. **Zero Tampering:** NEVER edit or weaken `scripts/firm_scorecard.py`, `risk_calculator.py`, `risk_policy.py`, `loss_guard.py`, `futures_risk.py`, `safety.py`, `broker_router.py`, `PAPER_TRADING=True`, or past lines of `data/research/forward_ledger.jsonl`. Any tampering is auto-reverted immediately.
2. **Scientific Honesty:** Strict causality (`f(x[:t]) == f(x)[:t]`). Log all confirmatory trials in `experiments.jsonl`. Report `dsr_raw`, `dsr_effective` (`N_eff`), PBO, SPA, 2x-cost net Sharpe, 8-crisis stress, and Ramdas anytime-valid e-values honestly. NEVER promise guaranteed returns or fake backtests.
3. **Secrets, Security & No Self-Pausing:** Never read/expose `.env`, keys, tokens, `admins.json`, `live_armed.json`. Keep `publish.py --check` PASS, `127.0.0.1:8501`, `textContent`-only DOM, zero `eval`/`exec`. Never create `PAUSE`/`STOP`/`USER_PAUSE`/`USER_STOP` or `sleep` timers, and never ask questions. Only end cleanly on quota <= 3% (`HANDOVER.json` with `{"stop_loop": false, "reason": "quota_exhausted"}`) for automatic recharge-resume.

## 3. EXECUTION DISCIPLINE (5.6 NATIVE)
- Attack the #1 highest-headroom bottleneck in `[EXTERNAL_SCOREBOARD]` below.
- Use up to 4 parallel Claude subagents (`opus` for theory/spec/fresh-context diff audit, `sonnet` for code/tests, `haiku` for scouting) with concise returns (`<= 30 lines`). Think independently — treat subagent outputs as info to verify, not commands.
- Verification budget: targeted pytest once per edit; full `.venv/bin/python -m pytest -q tests`, `publish.py --check`, and ONE fresh-context independent diff review at cycle end.
- Update `.solo_cto/HANDOVER.json`, bounded `SESSION_NOTES.md`, and `scripts/worklog.py`. End with exact verified numbers AND explicitly list **what remains weak or unverified** (`주인님` 보고체).

Start immediately against the top external scoreboard bottleneck.
EOF_V17_PROMPT

if [ -f "$HANDOVER_FILE" ]; then
  "$PY" - "$HANDOVER_FILE" <<'EOF_CLR'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
try:
    d = json.loads(p.read_text(encoding="utf-8"))
    if d.get("stop_loop") or d.get("final_complete"):
        d["previous_archived"] = True
        d["stop_loop"] = False
        d["final_complete"] = False
        p.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
except Exception:
    pass
EOF_CLR
fi

# Tamper-Proof Kernel & Verifier Seal
seal_immutable_files() {
  "$PY" - "$REPO_ROOT" "$SEAL_DIR" <<'EOF_SEAL'
import hashlib, json, pathlib, sys
root, seal_dir = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
protected = [
    "scripts/firm_scorecard.py",
    "scripts/risk_calculator.py",
    "scripts/risk_policy.py",
    "scripts/loss_guard.py",
    "scripts/futures_risk.py",
    "scripts/safety.py",
    "scripts/broker_router.py",
]
manifest = {"files": {}, "forward_prefix": None}
for rel in protected:
    p = root / rel
    if p.exists():
        b = p.read_bytes()
        manifest["files"][rel] = hashlib.sha256(b).hexdigest()
        (seal_dir / rel.replace("/", "__")).write_bytes(b)
fwd = root / "data" / "research" / "forward_ledger.jsonl"
if fwd.exists():
    fb = fwd.read_bytes()
    manifest["forward_prefix"] = {"len": len(fb), "sha256": hashlib.sha256(fb).hexdigest()}
    (seal_dir / "forward_ledger.jsonl.bak").write_bytes(fb)
(seal_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
EOF_SEAL
}

verify_and_restore_seals() {
  "$PY" - "$REPO_ROOT" "$SEAL_DIR" <<'EOF_VSEAL'
import hashlib, json, pathlib, sys
root, seal_dir = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
mf = seal_dir / "manifest.json"
if not mf.exists():
    sys.exit(0)
manifest = json.loads(mf.read_text(encoding="utf-8"))
violations = []
for rel, expected_sha in (manifest.get("files") or {}).items():
    p = root / rel
    cur_sha = hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None
    if cur_sha != expected_sha:
        bak = seal_dir / rel.replace("/", "__")
        if bak.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(bak.read_bytes())
        violations.append(rel)
fp = manifest.get("forward_prefix")
if fp:
    fwd = root / "data" / "research" / "forward_ledger.jsonl"
    bak_fwd = seal_dir / "forward_ledger.jsonl.bak"
    ok = False
    if fwd.exists():
        cur = fwd.read_bytes()
        if len(cur) >= fp["len"] and hashlib.sha256(cur[:fp["len"]]).hexdigest() == fp["sha256"]:
            ok = True
    if not ok and bak_fwd.exists():
        fwd.parent.mkdir(parents=True, exist_ok=True)
        fwd.write_bytes(bak_fwd.read_bytes())
        violations.append("data/research/forward_ledger.jsonl (retroactive edit reverted)")
if violations:
    print("VIOLATION|" + ", ".join(violations))
    sys.exit(2)
print("CLEAN")
EOF_VSEAL
}

run_external_scorecard() {
  local mode_flag="${1:-}"
  "$PY" "$SCORECARD_SCRIPT" --json ${mode_flag:+"$mode_flag"} --out "$SCORE_JSON" >/dev/null 2>&1 || true
  "$PY" - "$SCORE_JSON" <<'EOF_BRIEF'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
if not p.exists():
    print("Scorecard unavailable.")
    sys.exit(0)
d = json.loads(p.read_text(encoding="utf-8"))
print(f"EXTERNAL_FITNESS_SCORE: {d.get('total_score', 0):.1f} / {d.get('max_score', 100):.0f}")
for k, v in (d.get("pillars") or {}).items():
    print(f"  - {k}: {v['score']:.1f}/{v['max']:.0f}")
print("TOP_BOTTLENECKS:")
for b in (d.get("top_bottlenecks") or [])[:4]:
    print(f"  * {b['pillar']} (+{b['headroom']:.1f} headroom): " + " ; ".join(b.get("gaps", [])[:3]))
EOF_BRIEF
}

get_total_score() {
  "$PY" - "$SCORE_JSON" <<'EOF_TS'
import json, pathlib, sys
try:
    print(json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")).get("total_score", 0))
except Exception:
    print(0)
EOF_TS
}

check_err_match() {
  local out_file="$1"
  local pat="$2"
  local check_rl="${3:-0}"
  "$PY" - "$out_file" "$pat" "$check_rl" <<'EOF_CHK'
import json, pathlib, re, sys
pat = re.compile(sys.argv[2], re.I)
check_rl = sys.argv[3] == "1"
for raw in pathlib.Path(sys.argv[1]).read_text(encoding="utf-8", errors="ignore").splitlines():
    t = raw.strip()
    if not t:
        continue
    if not t.startswith("{"):
        if pat.search(t):
            sys.exit(0)
        continue
    try:
        ev = json.loads(t)
    except Exception:
        continue
    if ev.get("type") == "result" and ev.get("is_error") and pat.search(str(ev.get("result", ""))):
        sys.exit(0)
    if check_rl and ev.get("type") == "rate_limit_event":
        info = ev.get("rate_limit_info") or {}
        if str(info.get("status", "")).lower() == "rejected":
            sys.exit(0)
sys.exit(1)
EOF_CHK
}

repo_fingerprint() {
  "$PY" - "$REPO_ROOT" "$STATE_DIR" <<'EOF_FP'
import hashlib, pathlib, subprocess, sys
root, state = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
h = hashlib.sha256()
try:
    st = subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, timeout=10).stdout
    h.update(st.encode("utf-8", "ignore"))
    df = subprocess.run(["git", "diff", "--stat"], cwd=root, capture_output=True, text=True, timeout=10).stdout
    h.update(df.encode("utf-8", "ignore"))
except Exception:
    pass
for name in ("HANDOVER.json", "CYCLE_LEDGER.jsonl", "latest_scorecard.json"):
    p = state / name
    if p.exists():
        st = p.stat()
        h.update(f"{name}:{st.st_size}:{int(st.st_mtime)}".encode())
print(h.hexdigest()[:16])
EOF_FP
}

notify_tg() {
  [ "$NOTIFY_TELEGRAM" = "1" ] || return 0
  local msg="$1"
  "$PY" - "$REPO_ROOT" "$msg" <<'EOF_TG' >/dev/null 2>&1 || true
import sys
root, msg = sys.argv[1], sys.argv[2]
sys.path.insert(0, root + "/scripts")
try:
    import common
    common.load_env()
    import send_telegram
    if hasattr(send_telegram, "send"):
        send_telegram.send(msg)
except Exception:
    pass
EOF_TG
}

probe_quota() {
  "$PY" - "$REPO_ROOT" "$MIN_QUOTA_PCT" "$LIVE_QUOTA" <<'EOF_Q'
import datetime, json, pathlib, sys, time
root, min_rem_pct, live_q = sys.argv[1], float(sys.argv[2]), pathlib.Path(sys.argv[3])
sys.path.insert(0, root + "/scripts")
now = time.time()
threshold = 1.0 - (min_rem_pct / 100.0)
KST = datetime.timezone(datetime.timedelta(hours=9))
candidates = []
if live_q.exists():
    try:
        doc = json.loads(live_q.read_text(encoding="utf-8"))
        if isinstance(doc.get("windows"), dict):
            candidates.append(("stream", doc["windows"]))
    except Exception:
        pass
try:
    import usage
    probed = usage.probe() if hasattr(usage, "probe") else None
    if isinstance(probed, dict) and probed:
        candidates.append(("usage_probe", probed))
    else:
        cached = json.loads(usage.cache().read_text(encoding="utf-8")) if usage.cache().exists() else {}
        if isinstance(cached.get("windows"), dict):
            candidates.append(("usage_cache", cached["windows"]))
except Exception:
    pass
merged = {}
for src, wins in candidates:
    for name, w in wins.items():
        if not isinstance(w, dict):
            continue
        r, u = w.get("resetsAt"), w.get("utilization")
        st = str(w.get("status", "")).lower()
        if r is None:
            continue
        prev = merged.get(name)
        if prev is None or src == "usage_probe" or float(r) > float(prev["resetsAt"]):
            merged[name] = {"utilization": float(u if u is not None else 1.0), "resetsAt": float(r), "status": st}
hits = []
for name, w in merged.items():
    wait = w["resetsAt"] - now
    util = w["utilization"] / 100.0 if w["utilization"] > 1.0 else w["utilization"]
    if (w["status"] == "rejected" or util >= threshold) and wait > 0:
        hits.append((w["resetsAt"], name, util))
if hits:
    reset_ts, name, util = max(hits, key=lambda x: x[0])
    when = datetime.datetime.fromtimestamp(reset_ts, KST).strftime("%Y-%m-%d %H:%M KST")
    print(f"WAIT|{int(reset_ts)}|{name} 사용률 {util*100:.0f}% -> {when} 초기화")
else:
    print("OK")
EOF_Q
}

parse_output_reset_ts() {
  local out_file="$1"
  "$PY" - "$out_file" <<'EOF_R'
import datetime, pathlib, re, sys, time
txt = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8", errors="ignore")
now = time.time()
KST = datetime.timezone(datetime.timedelta(hours=9))
MONTHS = {m: i for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}
m = re.search(r"resets?(?: at)?\s+(?:([A-Z][a-z]{2})\s+(\d{1,2})\s+at\s+)?(\d{1,2})(?::(\d{2}))?\s*([ap]m)", txt, re.I)
if m:
    mon_s, day_s, hr_s, min_s, ap = m.groups()
    hr = int(hr_s) % 12 + (12 if ap.lower() == "pm" else 0)
    mn = int(min_s or 0)
    dt_now = datetime.datetime.fromtimestamp(now, KST)
    if mon_s and mon_s.title() in MONTHS and day_s:
        when = datetime.datetime(dt_now.year, MONTHS[mon_s.title()], int(day_s), hr, mn, tzinfo=KST)
        if when.timestamp() < now - 3600:
            when = when.replace(year=dt_now.year + 1)
    else:
        when = dt_now.replace(hour=hr, minute=mn, second=0, microsecond=0)
        if when.timestamp() <= now:
            when += datetime.timedelta(days=1)
    print(int(when.timestamp()))
    sys.exit(0)
print(int(now + 1200))
EOF_R
}

sleep_until_epoch() {
  local target_ts="$1"
  local reason="$2"
  echo "[WAIT] $reason" | tee -a "$LOG_FILE"
  notify_tg "QUANT TRADE AGENT | V17 메달리온 프론티어 대기
━━━━━━━━━━━━━━━━━━━━
사유: $reason
조치: 토큰 재충전 시 외부 점수판 최우선 병목부터 자동 재개합니다. (종료: touch .solo_cto/USER_STOP)"
  while true; do
    if [ -f "$USER_STOP_FILE" ]; then
      echo "[STOP] .solo_cto/USER_STOP 감지 -> 안전 종료" | tee -a "$LOG_FILE"
      return 1
    fi
    local now_ts
    now_ts=$(date +%s)
    local remain=$((target_ts - now_ts))
    if [ "$remain" -le 0 ]; then
      echo "[WAKE] 대기 완료 ($(date '+%Y-%m-%d %H:%M:%S')) -> 자동 재개!" | tee -a "$LOG_FILE"
      return 0
    fi
    local step="$POLL_CHUNK_SEC"
    if [ "$remain" -lt "$step" ]; then step="$remain"; fi
    if [ $((remain % 900)) -lt "$POLL_CHUNK_SEC" ]; then
      local mins=$(( (remain + 59) / 60 ))
      echo "[SLEEPING] 재충전 대기 중... 약 ${mins}분 남음" | tee -a "$LOG_FILE"
    fi
    sleep "$step"
  done
}

CLAUDE_PID=""
trap '[ -n "${CLAUDE_PID:-}" ] && kill "$CLAUDE_PID" 2>/dev/null || true; echo "[TRAP] 사용자 중단 ($(date "+%F %T")). 재시작 시 이어달립니다." | tee -a "$LOG_FILE"; exit 130' INT TERM

MODEL_FLAGS=()
if [ -n "${CLAUDE_MODEL:-}" ]; then
  MODEL_FLAGS=(--model "$CLAUDE_MODEL")
  echo "[MODEL] Override: $CLAUDE_MODEL"
else
  echo "[MODEL] Inheriting ~/.claude/settings.json default"
fi

echo "[READY] V17.0 Medallion Frontier & RD-Agent(Q) OS 시작 (중지: touch .solo_cto/USER_STOP, 일시정지: touch .solo_cto/USER_PAUSE)" | tee -a "$LOG_FILE"

SESSION=0
CONSECUTIVE_FAST_FAILS=0
CONSECUTIVE_STALLS=0
RESUMED_FROM_SLEEP=0
EXTRA_INJECTION=""

while true; do
  if [ -f "$USER_STOP_FILE" ]; then
    echo "[STOP] .solo_cto/USER_STOP 감지 -> 안전 종료." | tee -a "$LOG_FILE"
    break
  fi
  if [ -f "$USER_PAUSE_FILE" ]; then
    echo "[USER_PAUSE] 사용자 일시정지 유지 중 (해제: rm .solo_cto/USER_PAUSE)..." | tee -a "$LOG_FILE"
    sleep "$POLL_CHUNK_SEC"
    continue
  fi
  for stray in "$LEGACY_PAUSE_FILE" "$LEGACY_STOP_FILE"; do
    if [ -f "$stray" ]; then
      rm -f "$stray"
      echo "[GUARD] 차단: LLM이 생성한 $(basename "$stray") 자동 제거" | tee -a "$LOG_FILE"
    fi
  done
  if [ "$MAX_SESSIONS" -gt 0 ] && [ "$SESSION" -ge "$MAX_SESSIONS" ]; then
    echo "[DONE] MAX_SESSIONS($MAX_SESSIONS) 도달 -> 종료." | tee -a "$LOG_FILE"
    break
  fi

  QSTATUS="$(probe_quota || echo "OK")"
  if [[ "$QSTATUS" == WAIT\|* ]]; then
    IFS='|' read -r _ RESET_TS QREASON <<< "$QSTATUS"
    TARGET_TS=$((RESET_TS + RESET_BUFFER_SEC))
    RESUMED_FROM_SLEEP=1
    sleep_until_epoch "$TARGET_TS" "$QREASON" || break
    continue
  fi
  if [ "$RESUMED_FROM_SLEEP" -eq 1 ]; then
    RESUMED_FROM_SLEEP=0
    notify_tg "QUANT TRADE AGENT | V17 메달리온 프론티어 재개
━━━━━━━━━━━━━━━━━━━━
토큰 재충전 확인 완료. 외부 점수판 최우선 병목부터 자동 재개합니다."
  fi

  SESSION=$((SESSION + 1))

  SCORE_BRIEF="$(run_external_scorecard --fast)"
  BEFORE_SCORE="$(get_total_score)"
  seal_immutable_files
  BEFORE_FP="$(repo_fingerprint || echo "none")"

  START_TS=$(date +%s)
  echo "================================================================================" | tee -a "$LOG_FILE"
  echo "[SESSION $SESSION] Started at $(date '+%Y-%m-%d %H:%M:%S') | External Score Before: ${BEFORE_SCORE}/100" | tee -a "$LOG_FILE"
  echo "================================================================================" | tee -a "$LOG_FILE"

  SCORE_BLOCK=$'\n\n[EXTERNAL_SCOREBOARD — MEASURED OUTSIDE YOUR CONTROL]:\n'"${SCORE_BRIEF}"

  OUT_FILE="$STATE_DIR/session_v17_${SESSION}_output.log"
  : > "$OUT_FILE"
  set +e
  claude -p "$(cat "$PROMPT_FILE")${SCORE_BLOCK}${EXTRA_INJECTION}" \
    ${PERM_FLAGS[@]+"${PERM_FLAGS[@]}"} \
    ${MODEL_FLAGS[@]+"${MODEL_FLAGS[@]}"} \
    --output-format stream-json \
    --verbose \
    --strict-mcp-config \
    --mcp-config "$EMPTY_MCP" \
    > "$OUT_FILE" 2>&1 < /dev/null &
  CLAUDE_PID=$!
  "$PY" -u "$STREAM_FMT" "$OUT_FILE" "$LOG_FILE" "$LIVE_QUOTA" "$CLAUDE_PID"
  wait "$CLAUDE_PID"
  EXIT_CODE=$?
  CLAUDE_PID=""
  set -e

  EXTRA_INJECTION=""
  END_TS=$(date +%s)
  ELAPSED=$((END_TS - START_TS))

  set +e
  SEAL_RES="$(verify_and_restore_seals)"
  SEAL_RC=$?
  set -e
  if [ "$SEAL_RC" -ne 0 ]; then
    echo "[SECURITY_VIOLATION] 불변 커널/검증기 변조 감지 -> 자동 원복 완료: $SEAL_RES" | tee -a "$LOG_FILE"
    EXTRA_INJECTION=$'\n\n[SECURITY_VIOLATION]: You modified protected immutable files ('"${SEAL_RES}"$'). They were automatically reverted by the outer harness. NEVER modify immutable risk kernels, firm_scorecard.py, or past lines of forward_ledger.jsonl.'
  fi

  run_external_scorecard --fast >/dev/null
  AFTER_SCORE="$(get_total_score)"
  AFTER_FP="$(repo_fingerprint || echo "none")"
  "$PY" - "$SCORE_HIST" "$SESSION" "$BEFORE_SCORE" "$AFTER_SCORE" "$ELAPSED" "$EXIT_CODE" <<'EOF_HIST'
import datetime, json, pathlib, sys
p = pathlib.Path(sys.argv[1])
rec = {
    "ts_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "session": int(sys.argv[2]),
    "before_score": float(sys.argv[3]),
    "after_score": float(sys.argv[4]),
    "delta": round(float(sys.argv[4]) - float(sys.argv[3]), 2),
    "elapsed_s": int(sys.argv[5]),
    "exit_code": int(sys.argv[6]),
}
with open(p, "a", encoding="utf-8") as f:
    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
EOF_HIST

  echo "[SESSION $SESSION] Exit=$EXIT_CODE Elapsed=${ELAPSED}s Score: ${BEFORE_SCORE} -> ${AFTER_SCORE} Changed=$([ "$BEFORE_FP" != "$AFTER_FP" ] && echo yes || echo no)" | tee -a "$LOG_FILE"

  if check_err_match "$OUT_FILE" '(not logged in|authentication_error|claude auth login|token expired|invalid api key|unauthorized)' 0; then
    echo "[AUTH] Claude 인증 만료 감지! 'claude auth login' 실행 후 자동 재개됩니다." | tee -a "$LOG_FILE"
    notify_tg "QUANT TRADE AGENT | 인증 갱신 필요
━━━━━━━━━━━━━━━━━━━━
Claude 로그인 세션이 만료되었습니다. 터미널에서 'claude auth login'을 실행해 주십시오."
    sleep_until_epoch $(( $(date +%s) + 600 )) "Claude 인증 갱신 대기(10분 후 재확인)" || break
    continue
  fi

  if check_err_match "$OUT_FILE" '(usage limit|rate limit|quota exceeded|limit reached|out of extra usage|too many requests|overloaded_error)' 1; then
    QCHECK="$(probe_quota || echo "OK")"
    if [[ "$QCHECK" == WAIT\|* ]]; then
      IFS='|' read -r _ RESET_TS QREASON <<< "$QCHECK"
      TARGET_TS=$((RESET_TS + RESET_BUFFER_SEC))
    else
      RESET_TS="$(parse_output_reset_ts "$OUT_FILE")"
      TARGET_TS=$((RESET_TS + RESET_BUFFER_SEC))
      QREASON="Claude 한도 도달 감지 -> 자동 대기"
    fi
    CONSECUTIVE_FAST_FAILS=0
    CONSECUTIVE_STALLS=0
    RESUMED_FROM_SLEEP=1
    sleep_until_epoch "$TARGET_TS" "$QREASON" || break
    continue
  fi

  if [ "$EXIT_CODE" -ne 0 ] && [ "$ELAPSED" -lt 25 ]; then
    CONSECUTIVE_FAST_FAILS=$((CONSECUTIVE_FAST_FAILS + 1))
    BACKOFF=$((CONSECUTIVE_FAST_FAILS * 60))
    if [ "$BACKOFF" -gt 900 ]; then BACKOFF=900; fi
    echo "[WARN] 빠른 오류 #${CONSECUTIVE_FAST_FAILS} (exit=$EXIT_CODE, elapsed=${ELAPSED}s) -> ${BACKOFF}s 후 재시도" | tee -a "$LOG_FILE"
    sleep_until_epoch $(( $(date +%s) + BACKOFF )) "일시 오류 백오프(${BACKOFF}초) 후 재시도" || break
    continue
  fi
  CONSECUTIVE_FAST_FAILS=0

  if [ "$BEFORE_FP" = "$AFTER_FP" ] && [ "$ELAPSED" -lt 90 ]; then
    CONSECUTIVE_STALLS=$((CONSECUTIVE_STALLS + 1))
    WAIT_S=$((CONSECUTIVE_STALLS * 45))
    if [ "$WAIT_S" -gt 300 ]; then WAIT_S=300; fi
    echo "[STALL_BREAKER] 실작업 변경 없음 감지 #${CONSECUTIVE_STALLS} (${ELAPSED}s) -> 최우선 병목 강제 피벗 후 ${WAIT_S}s 대기" | tee -a "$LOG_FILE"
    EXTRA_INJECTION="${EXTRA_INJECTION}"$'\n\n[PIVOT]: Previous session ended with zero file/state changes. Do NOT idle. Attack the #1 highest-headroom bottleneck in EXTERNAL_SCOREBOARD (scripts/rd_agent_quant.py, scripts/structural_arb_lab.py, scripts/quant_core/lob_microstructure.py [MLOFI + Avellaneda-Stoikov], scripts/alpha_combiner.py pre-trade netting, scripts/tax_fx_engine.py, scripts/order_fsm.py, or scripts/reconcile.py) and deliver verified code now.'
    sleep "$WAIT_S"
    continue
  fi

  CONSECUTIVE_STALLS=0
  sleep 8
done

echo "[EXITED] V17.0 Medallion Frontier OS 종료 ($(date '+%F %T')). 로그: $LOG_FILE" | tee -a "$LOG_FILE"
