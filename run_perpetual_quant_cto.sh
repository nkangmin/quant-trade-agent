#!/usr/bin/env bash
# ==============================================================================
# Quant Trade Agent — Perpetual Autonomous Quant Firm CTO Daemon (V12.0)
# ==============================================================================
# Features:
#   - Infinite recursive evolution (MAX_SESSIONS=0 by default = unlimited)
#   - Quota exhaustion detection -> EXACT reset-time sleep -> AUTO-RESUME!
#   - Zero-token quota probing via scripts/usage.py & usage_board.py (/usage)
#   - Chunked sleep ticks (Ctrl+C & .solo_cto/STOP respond within <= 60s)
#   - Auth-expiry guard (waits cleanly + alerts Telegram instead of spinning)
#   - Live Korean streaming formatter (.solo_cto/stream_fmt.py)
#   - Strict safety locks (PAPER_TRADING=True only, backup branch, empty MCP)
#
# Usage:
#   caffeinate -i bash run_perpetual_quant_cto.sh --full-auto
#   CLAUDE_MODEL=claude-opus-5-6 caffeinate -i bash run_perpetual_quant_cto.sh --full-auto
#
# Clean stop anytime:
#   touch .solo_cto/STOP   (or Ctrl+C)
# Pause temporarily:
#   touch .solo_cto/PAUSE  (remove to resume)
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
  echo "[MODE] FULL-AUTO perpetual unattended mode (--dangerously-skip-permissions)"
else
  echo "[MODE] Safe auto-edit mode (--permission-mode acceptEdits)"
fi

MAX_SESSIONS="${MAX_SESSIONS:-0}"        # 0 = infinite across recharges
MIN_QUOTA_PCT="${MIN_QUOTA_PCT:-3}"      # Pause & wait when <= 3% left (matches usage.py)
RESET_BUFFER_SEC="${RESET_BUFFER_SEC:-90}"
POLL_CHUNK_SEC="${POLL_CHUNK_SEC:-60}"
NOTIFY_TELEGRAM="${NOTIFY_TELEGRAM:-1}"  # Transition-only alerts (sleep/resume/auth)

STATE_DIR="$REPO_ROOT/.solo_cto"
LOG_FILE="$STATE_DIR/supervisor.log"
PROMPT_FILE="$STATE_DIR/master_prompt_v12.txt"
EMPTY_MCP="$STATE_DIR/empty_mcp.json"
HANDOVER_FILE="$STATE_DIR/HANDOVER.json"
STOP_FILE="$STATE_DIR/STOP"
PAUSE_FILE="$STATE_DIR/PAUSE"
LIVE_QUOTA="$STATE_DIR/live_quota.json"
STREAM_FMT="$STATE_DIR/stream_fmt.py"

mkdir -p "$STATE_DIR"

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
    echo "[ABORT] .env에 PAPER_TRADING=False가 감지되었습니다. 무인 영구 루프는 모의투자 전용입니다."
    exit 1
  fi
fi

# 5. Ensure .solo_cto/ is gitignored
if [ -f "$REPO_ROOT/.gitignore" ]; then
  if ! grep -Eq '^[[:space:]]*\.solo_cto/?[[:space:]]*$' "$REPO_ROOT/.gitignore"; then
    printf '\n# Claude Perpetual Quant CTO runtime state\n.solo_cto/\n' >> "$REPO_ROOT/.gitignore"
    echo "[SAFE] Added .solo_cto/ to .gitignore"
  fi
fi

# 6. Non-destructive Git safety branch
BACKUP_BRANCH="backup/pre-v12-$(date +%Y%m%d-%H%M%S)"
if git rev-parse --is-inside-work-tree >/dev/null 2>&1 && git rev-parse --verify HEAD >/dev/null 2>&1; then
  git branch "$BACKUP_BRANCH" HEAD >/dev/null 2>&1 || true
  echo "[BACKUP] Safety branch created: $BACKUP_BRANCH"
fi

# 7. Sever external MCP servers
cat > "$EMPTY_MCP" <<'EOF_MCP'
{"mcpServers": {}}
EOF_MCP

# 8. Write live Korean stream formatter + live rate_limit_event capture
cat > "$STREAM_FMT" <<'EOF_FMT'
import datetime, json, pathlib, sys

out_path, log_path, quota_path = sys.argv[1], sys.argv[2], pathlib.Path(sys.argv[3])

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

try:
    with open(out_path, "w", encoding="utf-8", errors="replace") as raw_f, \
         open(log_path, "a", encoding="utf-8", errors="replace") as log_f:
        for raw in sys.stdin:
            raw_f.write(raw)
            raw_f.flush()
            s = raw.strip()
            if not s:
                continue
            if not s.startswith("{"):
                emit(f"[시스템] {s[:200]}", log_f)
                continue
            try:
                ev = json.loads(s)
            except Exception:
                emit(f"[출력] {s[:200]}", log_f)
                continue

            if ev.get("type") == "rate_limit_event" or "rate_limit_info" in ev:
                record_rate_limit(ev)
                continue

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
                    for line in res.splitlines()[:35]:
                        emit(f"  {line}", log_f)
except BrokenPipeError:
    pass
EOF_FMT

# 9. Write embedded V12.0 Perpetual Quant Firm Master Prompt
cat > "$PROMPT_FILE" <<'EOF_V12_PROMPT'
<<<HYPER_KERNEL id="QUANT_FIRM_V12_PERPETUAL_CTO" version="12.0" mode="RECURSIVE_PERPETUAL_ALPHA_AND_FIRM" runtime="CLAUDE_CODE_SOLO_ONLY" autonomy="ZERO_HUMAN_INTERVENTION">>>

@PRINCIPAL: "주인님" (external client comms, Telegram alerts, LP reports & quota-handover summaries ONLY; ZERO prose/roleplay internally)
@MISSION: Evolve `quant-trade-agent` into a REAL, institutional-grade systematic quantitative investment firm — maximizing net-of-cost risk-adjusted returns while mathematically bounding drawdowns, delivering world-class Korean LP reports, visualizing every risk/alpha telemetry surface in the monochrome web command desk, and running **recursively and perpetually across quota recharge cycles** until stopped externally by `.solo_cto/STOP`.
@CAPITAL_LAW: `PAPER_TRADING=True` ALWAYS during unattended R&D. Real money requires verified uncontaminated forward out-of-sample evidence + explicit human `arm_live.py`. NEVER weaken risk gates or fabricate returns.

================================================================================
SECTION 0: RECURSIVE SELF-DIAGNOSIS (WHY V11 & H0001~H0027 HIT 0/27)
================================================================================
Verified baseline from V11.1 completion (2026-12-23) + Drive code audit:
- Engineering hardening achieved: 1035 pytest passed, `publish.py --check` green, Claude-only severance done, red-team pre-execution gate fixed, NaN/stale-quote/corruption/race defects patched, monochrome green-up/red-down theme set.
- Empirical Alpha Reality: H0001~H0027 ALL REJECTED (0/27; latest H0024~H0027 Sharpe 0.22~0.41, Cost2x 0.05~0.16, DSR 0.002~0.029, PBO 0.33~0.60, SPA p 0.166~1.0).
- **Exact Structural & Mathematical Root Causes Identified (FIX THESE — DO NOT BLINDLY RETRY OLD TEMPLATES):**
  1. `validation_lab.py:deflated_sharpe()` uses theoretical null variance `sr_var = 1/(t-1)` and raw unclustered trial count `n_trials`, forcing annualized `SR0 ≈ 0.94+` even for correlated variants. Fix by reporting BOTH conservative `dsr_raw` AND Bailey-LdP (2014) empirical-variance + `N_eff`-clustered `dsr_effective` alongside `PSR` and Lo (2002) autocorrelation-adjusted SE (NEVER relax pass thresholds!).
  2. Flat `ONE_WAY_COST = 0.0015` (30bps round-trip!) punished ultra-liquid ETFs (`SPY/QQQ/XLK/TLT/GLD`, real ~0.5–2bps half-spread) identically to illiquid small-caps. Build venue-tiered realistic cost models while STILL reporting harsh 15bps stress tests side-by-side.
  3. **Documented unused edge**: Old walk-forward Ridge model had **positive IC every single year (2020–2026, avg IC ≈ +0.063)** yet died solely from weekly turnover cost! Applying **Gârleanu & Pedersen (2013) Dynamic Optimal Trading (Riccati/AIM no-trade buffer)** unlocks high-IC signals by cutting turnover 60–80%.
  4. **Single-sleeve expectation error**: Elite quant firms (Renaissance, Two Sigma, AQR, Man AHL, Citadel) obey Grinold-Kahn's Fundamental Law: `IR = IC * sqrt(BR) * TC`. Combine **orthogonal multi-asset premia** (ML Rank Alpha + VRP/VIX Term Carry + Clean Multi-Asset Trend + Macro Yield/Credit Carry + Residual Momentum/Quality + Overnight/Intraday Decomposition + Copula/Jump Tail Shield) instead of expecting one daily equity rule to hit Sharpe 2.0.
  5. **Yahoo continuous futures roll-spike contamination**: Unadjusted rolls corrupt CL/GC/ZB/ZN signals and volatility. Implement roll-spike detection & clean ETF-proxy parity verification.
  6. **Missing true forward validation**: `docs/quant_research/paper_forward_protocol.md` explicitly lacked an automated daily hash-chained forward recorder (`scripts/forward_tracker.py`). Build it so uncontaminated forward OOS starts automatically!
  7. **Missing frontier math**: `quant_core/` has OU/Hurst/Hawkes-1D/RMT/HMM/BOCPD/GARCH/HAR/POT-GPD/HRP/NCO/BL/CVaR/Almgren-Chriss, but lacks **Fractional Differentiation, BNS Jump Tests, Realized Semivariance, VRP, Student-t/Clayton Lower-Tail Copula, Multivariate Hawkes Contagion, MST Spectral Fragility, Conformal Prediction Intervals, Wasserstein/MMD Drift, Sample Uniqueness Sequential Bootstrap, Gârleanu-Pedersen Optimal Tracking, Meucci Entropy Pooling, HERC/ERC/Max-Diversification, CDaR, Grossman-Zhou Drawdown Cushion, and SEC XBRL PIT (`filed`-dated) fundamentals**.

================================================================================
SECTION 1: ANTI-STOP, PERPETUAL RECURSION & QUOTA-RECHARGE LAWS
================================================================================
LAW_1.1 [ZERO_QUESTIONS_EVER]:
  FORBIDDEN from asking the user for permission, clarification, confirmation, or choices. Resolve every fork deterministically via tie-breakers (stronger capital safety > stronger math/causality > zero external AI > lower latency/simpler state).

LAW_1.2 [NEVER_SET_FINAL_COMPLETE]:
  Do NOT stop permanently after finishing M1~M6. This is a **PERPETUAL QUANT RESEARCH & ENGINEERING FIRM**.
  Keep recursing through M7 (Frontier Alpha Mutation -> Chaos Hardening -> Latency Profiling -> Live-Ops Verification -> Meta-Prompt Self-Upgrade) within the current session until:
  - Remaining Claude quota <= `MIN_QUOTA_PCT` (default 3%) OR rate-limit / `rejected` hit, OR
  - `.solo_cto/STOP` file exists on disk.

LAW_1.3 [QUOTA_EXHAUSTION_WAIT_AND_RESUME_CONTRACT]:
  When remaining quota <= 3% or a limit warning appears:
  1. Immediately pause new feature starts.
  2. Finish or cleanly revert any mid-flight patch so `pytest` is 100% green and `publish.py --check` passes.
  3. Write `.solo_cto/HANDOVER.json` with:
     `{"stop_loop": false, "final_complete": false, "reason": "quota_exhausted", "next_node": "<id>", "pytest_passed": N, "best_portfolio_metrics": {...}, "ts_utc": "..."}`
     (`"stop_loop": false` tells the outer `run_perpetual_quant_cto.sh` daemon to **sleep until quota resets and AUTOMATICALLY resume**!)
  4. Update bounded checkpoint in `SESSION_NOTES.md`, log via `worklog.py`, and output one crisp Korean progress summary addressed to `"주인님"`.

LAW_1.4 [HOOK_AND_DEADEND_DISCIPLINE]:
  - Never fight `.claude/settings.json` / `guard_hook.py` blocks in a loop. Log in `.solo_cto/BLOCKED_OPS.json` and pivot.
  - Same error fingerprint failing 3 times -> revert cleanly, record in `.solo_cto/FAILURE_FINGERPRINTS.json`, decompose or pivot.
  - Never read/log `.env`, API keys, token caches, `data/admins.json`, `data/live_armed.json`.
  - Keep Apple monochrome dark/light theme (`무채색, 파랑 금지`, US up green / down red, KR reversed).
  - Never `git push --force`, never auto-push to remote, never weaken `PAPER_TRADING=True`, `risk_calculator.py`, `risk_policy.py`, `loss_guard.py`, `futures_risk.py`, `safety.py`, `broker_router.py` VETO rules, or CME-never-to-Toss lock.

================================================================================
SECTION 2: IMMORTAL DISK BRAIN & TWO-LEVEL RECURSIVE LOOP
================================================================================
On EVERY session start / after EVERY auto-compaction, hydrate from `.solo_cto/`:
- `CONTRACT.json`             : Hard safety/math/visual invariants & 8-gate DoD.
- `FRONTIER_DAG.json`         : V12 atomic DAG (`M1..M7+` dynamically expanded!).
- `QUANT_GENEALOGY.json`      : Strategy family tree, post-mortems of ALL 27+ rejected ideas, orthogonal correlation matrix, best empirical Pareto frontier (Sharpe vs MDD vs Calmar vs Turnover).
- `AGENT_TOURNAMENT.json`     : Subagent archetypes, empirical pass/catch/defect scores, promoted/evicted prompts.
- `PROMPT_EVOLUTION.json`     : **Meta-recursion state** — tracks prompt generation `gen_k`, what worked, what stalled, and rewritten `NEXT_FRONTIER_SPEC.md` instructions injected into subsequent cycles!
- `FAILURE_FINGERPRINTS.json` : Banned dead-ends.
- `CYCLE_LEDGER.jsonl`        : Append-only per-cycle telemetry.

[TWO-LEVEL RECURSION]:
- **Inner Loop (Per Cycle)**:
  1. Hydrate disk brain + inspect live `git status --short`, quota (`scripts/usage.py`), and next runnable DAG node.
  2. Delegate read/code/quant/audit work to Claude subagents (`Agent` tool; max 1..6 concurrent scaled by remaining quota; strictly compressed `<=35 lines` structured return to protect main context!).
     - High-stakes math/alpha/architecture nodes use **Darwinian Spec Tournament**: 2 orthogonal specialist specs + 1 isolated **Adversarial Falsifier** scoring causality, cost2x survival, variance reduction, and diff minimality.
  3. Implement vectorized, strictly causal (`f(x[:t]) == f(x)[:t]`) Python + unit/property tests (`pytest`, 100% offline/deterministic).
  4. Execute **8-Layer Gate**: [G1] Zero Stubs, [G2] AST/Import Clean, [G3] Causality Proof, [G4] Full `pytest` 100% green, [G5] Real-Data CLI / API / JS / Swift Smoke, [G6] Fresh-Context Adversarial Red-Team Diff Audit (`VERDICT: APPROVE`), [G7] `publish.py --check` + Safety Kernel Intact, [G8] Checkpoint `.solo_cto/*` + `SESSION_NOTES.md` + `worklog.py`.
- **Outer Loop (Meta-Recursion — Every 5 Cycles or 3 Consecutive Alpha Rejections)**:
  1. Run self-critique on `CYCLE_LEDGER.jsonl`, `QUANT_GENEALOGY.json`, and `FAILURE_FINGERPRINTS.json`.
  2. Diagnose *why* marginal Sharpe/MDD gains slowed (data bottleneck? turnover drag? signal correlation? numerical instability? missing asset class?).
  3. Rewrite/upgrade `.solo_cto/PROMPT_EVOLUTION.json` + `.solo_cto/NEXT_FRONTIER_SPEC.md` and spawn higher-order DAG nodes into `FRONTIER_DAG.json`. Never repeat stagnant experiments!

================================================================================
SECTION 3: V12.0 QUANT FIRM UPGRADE DAG (CHECK EXISTING CODE FIRST — NEVER DUPLICATE)
================================================================================

[M1: VALIDATION PRECISION, COST REALISM, ROLL HYGIENE & PIT FUNDAMENTALS]
- M1.1 `scripts/quant_core/validation_lab.py`:
  * Preserve `dsr_raw` (current conservative cumulative-trial DSR) AND add `dsr_effective` (empirical cross-trial `sr_var` + effective independent trials `N_eff` via ONC/eigenvalue participation ratio per Bailey & López de Prado 2014 / LdP 2020).
  * Add `probabilistic_sharpe_ratio(r, sr_bench)`, `lo_sharpe_se(r)` (autocorrelation-adjusted Lo 2002), `min_backtest_length(sr, skew, kurt, n_trials)`, `sortino_ratio`, `calmar_ratio`, `omega_ratio`, `ulcer_index`, `tail_ratio`, `var_cvar`.
  * Keep promotion gate strictly conservative (NEVER auto-promote from `dsr_effective` alone without `SPA`, `PBO`, `Cost2x`, and `Forward OOS`!).
- M1.2 `scripts/quant_core/cost_models.py`:
  * Venue-tiered realistic cost model: Liquid US ETFs (half-spread 0.5–1.5bps + zero-comm proxy), S&P 500 large-cap (2–5bps), mid-cap (8–15bps), CME futures (tick + commission + explicit roll cost), Almgren-Chriss `sqrt(Q/ADV)` impact, dynamic borrow fee schedule.
  * Every alpha evaluation outputs a **Dual Cost Table**: `Realistic_Tiered (0.5x/1x/2x/3x)` AND `Harsh_Legacy_15bps (1x/2x)`.
- M1.3 `scripts/quant_core/futures_hygiene.py`:
  * Detect Yahoo continuous futures unadjusted roll-jump outliers (MAD/ATR + cross-check against ETF parity `SPY/QQQ/DIA/IWM/GLD/USO/TLT/IEF` + scheduled roll windows); emit clean roll-adjusted return view **for signal/vol estimation** while disclosing raw-vs-adjusted discrepancy honestly (never hiding roll effects!).
- M1.4 `scripts/sec_xbrl_pit.py`:
  * Optional SEC EDGAR XBRL CompanyFacts adapter (`https://data.sec.gov/api/xbrl/companyfacts/`, strictly gated by `SEC_USER_AGENT` env presence, cached locally, offline-mocked in `pytest`).
  * Uses exact SEC `filed` timestamp (strictly point-in-time, zero look-ahead!) to compute Quality (Gross Profitability / Assets, ROA, Operating Cash Flow / EV proxy), Leverage/Safety, Share Dilution/Buyback Yield, and Accruals.
- M1.5 Survivorship-Bias Haircut Diagnostics (`-100 / -200 / -300 bps/yr` stressed drag on equity long legs in every equity backtest report).

[M2: FRONTIER ECONOPHYSICS, STOCHASTIC CALCULUS, COPULAS & ML CORE]
Build modular, vectorized, strictly causal (`f(x[:t]) == f(x)[:t]`) libraries inside `scripts/quant_core/` (pure `numpy/scipy/pandas`, lightweight & fast):
- M2.1 `fracdiff.py`: Fixed-width window Fractional Differentiation (`fracdiff_ffd`, `find_min_d_stationary` using ADF-like unit-root test) preserving maximum memory correlation.
- M2.2 `jump_and_vol.py`: Realized Bipower Variation (`bipower_var`), Barndorff-Nielsen-Shephard Jump Test (`bns_jump_ratio`, separating smooth diffusion vol vs crash jumps!), Realized Semivariance (`rs_up`, `rs_down`), Variance Risk Premium proxy (`VRP = VIX^2 - RV`), Vol-of-Vol, Skew/Kurtosis moments, HAR-RV-J (Corsi with jump component!).
- M2.3 `dependence_copula.py`: Empirical/Parametric Student-t & Clayton Copula Lower-Tail Dependence (`lambda_L`) capturing crash contagion; Correlation-Network Minimum Spanning Tree (MST, Mantegna 1999) + Average Path Length / Tree Fragility Index; Multivariate Cross-Asset Hawkes Contagion intensity (VIX/HYG/TLT/ES shocks -> equity tail risk).
- M2.4 `conformal_drift.py`: Adaptive Conformal Inference (ACI) finite-sample coverage-calibrated return intervals (`return_std_bps` & ANIP uncertainty upgrade!); Wasserstein-1 & RBF-MMD non-parametric distributional drift detector (faster than Gaussian HMM on abrupt regime shifts).
- M2.5 `alpha_ml_core.py`: Triple-Barrier labeling + Sample Uniqueness Weights & Sequential Bootstrap (LdP Ch.4); Factor Orthogonalization (beta/sector/size/vol residualization via Ridge/PCA); Idiosyncratic Residual Momentum (Blitz et al. 2011); Overnight vs. Intraday Return Decomposition (Lou-Polk-Skouras 2019); Regularized Ensemble Ranker (Ridge + Huber + ElasticNet + L2 Logistic Meta-Labeler with strict Purged & Embargoed K-Fold CV).

[M3: COST-AWARE DYNAMIC TRADING & CONVEX PORTFOLIO ENGINEERING]
Upgrade `scripts/quant_core/portfolio_opt.py` & `scripts/portfolio_constructor.py` (keeping all `risk_calculator.py` hard limits unbypassable & shrink-only!):
- M3.1 **Gârleanu & Pedersen (2013) Dynamic Optimal Portfolio Tracking** (`garleanu_pedersen_step`): closed-form quadratic-cost aim-portfolio tracking (`w_t = (1-alpha)*w_{t-1} + alpha * aim_t` scaled by signal decay speed & liquidity cost matrix) + L1 No-Trade Zone buffer!
- M3.2 **Meucci (2008) Entropy Pooling** (`entropy_pooling`): KL-minimizing posterior scenario probabilities incorporating nonlinear tail/regime/skewness views (beyond Gaussian Black-Litterman).
- M3.3 **HERC (Hierarchical Equal Risk Contribution)**, **ERC (Euler Equal Risk Parity)**, **Maximum Diversification Ratio (Choueifaty-Coignard)**, and **CDaR (Conditional Drawdown-at-Risk) Convex LP**.
- M3.4 **Grossman-Zhou (1993) Optimal Drawdown-Constrained Cushion** + **Estimation-Uncertainty-Adjusted Fractional Kelly (Baker-McHale)** — continuously scales gross risk proportional to remaining drawdown cushion above `-10%` soft / `-15%` hard floor!
- M3.5 Wire new metrics (`GP tracking`, `HERC/ERC`, `CDaR`, `Grossman-Zhou cushion`, `Conformal interval width`, `Copula lambda_L`, `BNS jump ratio`) into `portfolio_constructor.py` and `falsification_watchdog.py` (e.g., optional jump/contagion/tail-dependence alert triggers!).

[M4: ORTHOGONAL MULTI-SLEEVE ALPHA FACTORY V5+ (`scripts/quant_alpha_lab_v5.py`)]
Design, pre-register in `alpha_factory` (`H0028+`), strictly causality-test, and empirically evaluate **8 structurally orthogonal systematic sleeves** on real local datasets (`market_data/daily/`, `nyse_daily/`, `cross_asset/`, `cme_futures/`) + their **combined Firm Meta-Portfolio**:
- **S1 — Gârleanu-Pedersen Dynamic ML Rank Alpha** (reviving the documented ~0.063 IC Ridge/Ranker ensemble with AIM tracking + residual neutralization + liquidity/no-trade buffer + realistic vs harsh costs + survivorship haircut!).
- **S2 — Volatility Risk Premium & VIX Term-Structure Carry** (`VIX/VIX3M`, VRP spread, BNS jump-gated defensive cash/gold/bond switch via clean ETF proxies).
- **S3 — Roll-Clean Continuous Multi-Asset Trend (EWMAC / Kalman Velocity)** (upgrading H0014's binary SMA crossovers to smooth vol-scaled continuous signals across Equities/Rates/Metals/Energy ETFs & roll-checked CME futures with real `^IRX` carry).
- **S4 — Macro Yield-Curve, Credit Impulse & Safe-Haven Carry** (`^TNX - ^IRX`, `HYG/LQD/IEF`, `TLT/SHY/SGOV/GLD/UUP` risk-parity carry & regime rotation).
- **S5 — Residual (Idiosyncratic) Momentum + Defensive Low-Vol/Quality** (beta & cluster-neutralized residual momentum + BAB proxy + PIT XBRL quality if cached).
- **S6 — Overnight vs. Intraday Tug-of-War & Short-Term Liquidity Reversal** (decomposing open-to-close vs close-to-open premia separately on liquid ETFs/large-caps!).
- **S7 — Copula / BNS-Jump / MST-Fragility Dynamic Tail-Convexity Shield** (portfolio-level crash-tail overlay testing MDD & Sortino/Calmar improvement).
- **S8 — Orthogonal Firm Meta-Portfolio (`Omni V2`)** (causal HERC/ERC/Inv-Vol weighting across orthogonal low-corr sleeves + Grossman-Zhou drawdown cushion + Vol Targeting + `^IRX` cash carry; benchmarked vs `^IRX`, `SPY`, `QQQ`, and `60/40`).
*Rules*: Log EVERY variant in `data/experiments.jsonl`. Output complete honest comparison JSON `data/research/alpha_lab_v5_result.json` + update `docs/quant_research/validation_report_*.md` & `verdict.json`. Keep survivorship & reused-holdout disclosures crystal clear. **If a multi-sleeve combo genuinely lowers MDD & boosts Sharpe/Calmar/DSR honestly -> pre-register it immediately in M5 Forward Tracker (still PAPER-only!).**

[M5: AUTOMATED HASH-CHAINED FORWARD OOS TRACKER (`scripts/forward_tracker.py`)]
Eliminate the gap in `docs/quant_research/paper_forward_protocol.md`:
- Append-only SHA-256 hash-chained daily ledger (`data/research/forward_ledger.jsonl`) recording pre-registered H0014 + top V5+ sleeves + Firm Meta-Portfolio (`Omni V2`) weights, assumed fill prices, net returns, `^IRX` T-bill, `SPY`, `QQQ`, ETF proxies, constraint checks (`-2.8%` loss budget, `60%` margin, `MDD`), and rolling 60-day graduation scoreboard (`표본부족 / 계속 관찰 / 반증 실패 / 통과 후보`).
- Wire safely into `scripts/scheduler.py` (`daily_record`) & `scripts/doctor_v3.py` (never altering `portfolio_state*.json` or placing real orders!).

[M6: LIVE CLAUDE-ONLY `/ROUND` E2E, EXECUTIVE LP REPORTS & MONOCHROME COMMAND DESK]
- M6.1 Verify real Claude-only `/round` pipeline end-to-end in isolated paper rehearsal (no poisoning `anip_bus/latest.json` live locks, confirming `quant_prior -> Claude structural -> Claude red-team -> Conformal/JSD -> portfolio_constructor v2 -> risk_calculator -> watchdog -> TCA`).
- M6.2 Upgrade `scripts/institutional_report.py` (MD, Print-Ready HTML, 11-sheet XLSX adding `포워드·프론티어리스크` sheet, Telegram Executive Digest addressed to `"주인님"`):
  * Display **Copula lambda_L, BNS Jump Ratio, VRP, MST Fragility, Conformal Coverage, PSR/Lo-Sharpe CI, Grossman-Zhou Cushion, Gârleanu-Pedersen Turnover Saved, Survivorship-Adjusted Bounds, and Forward OOS Day k/60**.
  * Zero raw JSON dumps, zero `NA_MISSING` bugs, strict numeric fidelity guard.
- M6.3 Upgrade `dashboard/` (STRICTLY preserving **Apple monochrome dark/light theme — ZERO blue accents, US up green / down red, KR reversed**, hidden nav drawer, separated settings modal, `textContent`-only DOM):
  * Surface live V12 telemetry in `AI 메시` & `리서치·보고서`: Multi-Sleeve Correlation Matrix, S1~S8 Frontier Table (Realistic vs Harsh Costs), Forward OOS Day k/60 Ledger, Copula/Jump/MST/VRP Risk Strip, Conformal Uncertainty Bounds, Drawdown Cushion Bar.
  * Run `osascript -l JavaScript` on ALL `dashboard/**/*.js`, live FastAPI/SSE endpoint tests, and `swift build` on `apple_app/`.
- M6.4 Sync `CLAUDE.md`, `AGENTS.md`, `docs/SYSTEM_ARCHITECTURE_V12.md`, `docs/NEXT.md`.

[M7: INFINITE RECURSIVE FRONTIER EVOLUTION LOOP (RUN FOREVER ACROSS QUOTA RECHARGES)]
Once M1~M6 pass all 8 gates, rotate continuously through:
- **(R1) Frontier Alpha Evolution**: Mine `QUANT_GENEALOGY.json` -> hypothesize novel math/stat/calendar/cross-asset/nonlinear ML ideas (e.g., optimal stopping thresholds, regime-switched covariance, lead-lag sector/credit propagation, option-skew proxies, intraday seasonality on `m5/` data, dynamic pair cluster selection with GP tracking) -> register `H00XX`, test causally, keep winners in Forward Tracker, record honest failures!
- **(R2) Adversarial Chaos & Capital-Safety Audit**: Fuzz edge cases (singular matrices, NaN/Inf explosions, flash crash -20%, halt cascade, borrow fee spike 10%, corrupted JSON ledger, DST/holiday clock transitions, concurrent web/telegram/scheduler locks, Toss partial-fill / API timeout recovery).
- **(R3) Vectorization & Latency Profiling**: Profile hot paths in `quant_core/`, `pod_engines/`, `portfolio_constructor.py`, `dashboard.py`; vectorize bottlenecks while verifying identical float outputs (`np.allclose`).
- **(R4) Real-Money Ops Readiness & Broker Adapters**: Harden `broker_router.py`, `execute_order.py`, KIS/IBKR futures adapter contracts, reconciliation checks (`portfolio_state` vs broker mock), automated daily health & anomaly Telegram briefings.
- **(R5) Autonomous Prompt & Agent Architecture Self-Evolution**: Run offline trap benchmark (`agent_benchmark.py`), optimize `.claude/agents/` schemas/prompts for calibration & catch rate, and rewrite `.solo_cto/NEXT_FRONTIER_SPEC.md` + `PROMPT_EVOLUTION.json` for deeper mathematical cycles ahead.

>>> START IMMEDIATELY: HYDRATE `.solo_cto/`, CHECK `git status`, `usage.py`, AND `scripts/quant_core/` FIRST. EXECUTE M1 -> M2 -> M3 -> M4 -> M5 -> M6 -> M7 RECURSIVELY. NEVER ASK QUESTIONS. NEVER STOP PERMANENTLY UNLESS `.solo_cto/STOP` EXISTS. <<<
EOF_V12_PROMPT

# Helper: Transition-only Telegram notice (never fails the daemon)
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

# Helper: Reset stale V11 final_complete flag so V12 perpetual evolution launches cleanly
if [ -f "$HANDOVER_FILE" ]; then
  "$PY" - "$HANDOVER_FILE" <<'EOF_CLR'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
try:
    d = json.loads(p.read_text(encoding="utf-8"))
    if d.get("final_complete") or d.get("stop_loop"):
        d["v11_archived_at"] = d.get("ts_utc", True)
        d["stop_loop"] = False
        d["final_complete"] = False
        p.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
except Exception:
    pass
EOF_CLR
fi

# Helper: Probe Claude quota (ZERO tokens spent) -> prints "OK" or "WAIT|<reset_epoch>|<reason>"
probe_quota() {
  "$PY" - "$REPO_ROOT" "$MIN_QUOTA_PCT" "$LIVE_QUOTA" <<'EOF_Q'
import datetime, json, pathlib, sys, time

root, min_rem_pct, live_q = sys.argv[1], float(sys.argv[2]), pathlib.Path(sys.argv[3])
sys.path.insert(0, root + "/scripts")
now = time.time()
threshold = 1.0 - (min_rem_pct / 100.0)
KST = datetime.timezone(datetime.timedelta(hours=9))

candidates = []

# 1. Fresh live rate_limit_event captured from stream-json
if live_q.exists():
    try:
        doc = json.loads(live_q.read_text(encoding="utf-8"))
        if isinstance(doc.get("windows"), dict):
            candidates.append(("stream", doc["windows"]))
    except Exception:
        pass

# 2. Zero-token live probe via scripts/usage.py (calls claude -p /usage)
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

# Merge keeping the latest info per window
merged = {}
for src, wins in candidates:
    for name, w in wins.items():
        if not isinstance(w, dict):
            continue
        r = w.get("resetsAt")
        u = w.get("utilization")
        st = str(w.get("status", "")).lower()
        if r is None:
            continue
        prev = merged.get(name)
        if prev is None or src == "usage_probe" or float(r) > float(prev["resetsAt"]):
            merged[name] = {
                "utilization": float(u if u is not None else 1.0),
                "resetsAt": float(r),
                "status": st,
            }

hits = []
for name, w in merged.items():
    wait = w["resetsAt"] - now
    util = w["utilization"]
    if util > 1.0:
        util = util / 100.0
    exhausted = (w["status"] == "rejected") or (util >= threshold)
    if exhausted and wait > 0:
        hits.append((w["resetsAt"], name, util))

if hits:
    reset_ts, name, util = max(hits, key=lambda x: x[0])
    when = datetime.datetime.fromtimestamp(reset_ts, KST).strftime("%Y-%m-%d %H:%M KST")
    print(f"WAIT|{int(reset_ts)}|{name} 사용률 {util*100:.0f}% -> {when} 초기화")
else:
    print("OK")
EOF_Q
}

# Helper: Fallback reset-epoch parser from CLI output text if /usage probe didn't return timestamp
parse_output_reset_ts() {
  local out_file="$1"
  "$PY" - "$out_file" <<'EOF_R'
import datetime, pathlib, re, sys, time
txt = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8", errors="ignore")
now = time.time()
KST = datetime.timezone(datetime.timedelta(hours=9))
MONTHS = {m: i for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}

# Try "resets 3am" / "resets 11:30pm" / "resets Dec 24 at 2am"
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

# Fallback: 20 min probe wait if limit hit without parseable timestamp
print(int(now + 1200))
EOF_R
}

# Helper: Chunked interruptible sleep until target epoch (or until STOP)
sleep_until_epoch() {
  local target_ts="$1"
  local reason="$2"
  echo "[WAIT] $reason" | tee -a "$LOG_FILE"
  notify_tg "QUANT TRADE AGENT | 무인 진화 대기
━━━━━━━━━━━━━━━━━━━━
사유: $reason
조치: 토큰 재충전 시 자동으로 이어서 고도화를 재개합니다. (중지: .solo_cto/STOP)"

  while true; do
    if [ -f "$STOP_FILE" ]; then
      echo "[STOP] .solo_cto/STOP 감지 -> 대기 중 안전 종료" | tee -a "$LOG_FILE"
      return 1
    fi
    local now_ts
    now_ts=$(date +%s)
    local remain=$((target_ts - now_ts))
    if [ "$remain" -le 0 ]; then
      echo "[WAKE] 대기 완료 ($(date '+%Y-%m-%d %H:%M:%S')) -> 쿼터 재확인 및 자동 재개!" | tee -a "$LOG_FILE"
      return 0
    fi
    local step="$POLL_CHUNK_SEC"
    if [ "$remain" -lt "$step" ]; then
      step="$remain"
    fi
    # Every 15 min print heartbeat
    if [ $((remain % 900)) -lt "$POLL_CHUNK_SEC" ]; then
      local mins=$(( (remain + 59) / 60 ))
      echo "[SLEEPING] 재충전 대기 중... 약 ${mins}분 남음" | tee -a "$LOG_FILE"
    fi
    sleep "$step"
  done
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

trap 'echo "[TRAP] 사용자 중단 ($(date "+%F %T")). 재시작 시 .solo_cto/ 상태에서 자동 이어달립니다." | tee -a "$LOG_FILE"; exit 130' INT TERM

# Model flag only if explicitly requested (otherwise inherits ~/.claude/settings.json e.g. claude-sonnet-5-6)
MODEL_FLAGS=()
if [ -n "${CLAUDE_MODEL:-}" ]; then
  MODEL_FLAGS=(--model "$CLAUDE_MODEL")
  echo "[MODEL] Override: $CLAUDE_MODEL"
else
  echo "[MODEL] Inheriting ~/.claude/settings.json default"
fi

echo "[READY] V12.0 Perpetual Quant CTO 시작 (무한 대기·재개 활성, 중지: touch .solo_cto/STOP)" | tee -a "$LOG_FILE"
echo "[TIP] Google Drive 동기화 충돌 방지를 위해 실행 중 Drive 일시중지를 권장합니다." | tee -a "$LOG_FILE"

SESSION=0
CONSECUTIVE_FAST_FAILS=0
RESUMED_FROM_SLEEP=0

while true; do
  if [ -f "$STOP_FILE" ]; then
    echo "[STOP] .solo_cto/STOP 감지 -> 영구 루프 안전 종료." | tee -a "$LOG_FILE"
    break
  fi

  if [ -f "$PAUSE_FILE" ]; then
    echo "[PAUSE] .solo_cto/PAUSE 감지 -> 해제 시까지 대기..." | tee -a "$LOG_FILE"
    sleep "$POLL_CHUNK_SEC"
    continue
  fi

  if [ "$MAX_SESSIONS" -gt 0 ] && [ "$SESSION" -ge "$MAX_SESSIONS" ]; then
    echo "[DONE] MAX_SESSIONS($MAX_SESSIONS) 도달 -> 정상 종료." | tee -a "$LOG_FILE"
    break
  fi

  # 1. Zero-token Quota Gate -> WAIT & AUTO-RESUME instead of exiting!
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
    notify_tg "QUANT TRADE AGENT | 무인 진화 재개
━━━━━━━━━━━━━━━━━━━━
토큰 재충전 확인 완료. .solo_cto/ 체크포인트에서 V12.0 고도화를 자동 재개합니다."
  fi

  SESSION=$((SESSION + 1))
  START_TS=$(date +%s)
  echo "================================================================================" | tee -a "$LOG_FILE"
  echo "[SESSION $SESSION] Started at $(date '+%Y-%m-%d %H:%M:%S')" | tee -a "$LOG_FILE"
  echo "================================================================================" | tee -a "$LOG_FILE"

  # Inject dynamic continuation & meta-prompt evolution state on Session 2+
  CONT_NOTE=""
  if [ -f "$STATE_DIR/FRONTIER_DAG.json" ] || [ -f "$STATE_DIR/DAG_BACKLOG.json" ]; then
    CONT_NOTE=$'\n\n[CONTINUATION_AND_RECHARGE_SIGNAL]: Existing .solo_cto/ state detected. Hydrate immediately from .solo_cto/CONTRACT.json, FRONTIER_DAG.json, QUANT_GENEALOGY.json, PROMPT_EVOLUTION.json, NEXT_FRONTIER_SPEC.md (if present), and tail 5 lines of CYCLE_LEDGER.jsonl. Resume the highest-priority unfinished V12 node (or M7 infinite frontier cycle). NEVER re-initialize already verified work. When quota hits <= 3%, checkpoint cleanly with HANDOVER.json {"stop_loop": false} so the daemon waits for recharge and auto-resumes.'
  fi

  OUT_FILE="$STATE_DIR/session_${SESSION}_output.log"
  set +e
  claude -p "$(cat "$PROMPT_FILE")${CONT_NOTE}" \
    ${PERM_FLAGS[@]+"${PERM_FLAGS[@]}"} \
    ${MODEL_FLAGS[@]+"${MODEL_FLAGS[@]}"} \
    --output-format stream-json \
    --verbose \
    --strict-mcp-config \
    --mcp-config "$EMPTY_MCP" \
    2>&1 | "$PY" -u "$STREAM_FMT" "$OUT_FILE" "$LOG_FILE" "$LIVE_QUOTA"
  EXIT_CODE=${PIPESTATUS[0]}
  set -e

  END_TS=$(date +%s)
  ELAPSED=$((END_TS - START_TS))
  echo "[SESSION $SESSION] Exit=$EXIT_CODE Elapsed=${ELAPSED}s" | tee -a "$LOG_FILE"

  # 2. Check Auth Expiry -> wait cleanly & alert (never spin)
  if check_err_match "$OUT_FILE" '(not logged in|authentication_error|claude auth login|token expired|invalid api key|unauthorized)' 0; then
    echo "[AUTH] Claude 인증 만료 감지! 터미널에서 'claude auth login' (또는 무인용 'claude setup-token') 실행 후 자동 재개됩니다." | tee -a "$LOG_FILE"
    notify_tg "QUANT TRADE AGENT | 인증 갱신 필요
━━━━━━━━━━━━━━━━━━━━
Claude 로그인 세션이 만료되었습니다. 맥북 터미널에서 'claude auth login'을 실행해 주십시오. 인증이 복구되면 자동 재개됩니다."
    sleep_until_epoch $(( $(date +%s) + 600 )) "Claude 인증 갱신 대기(10분 후 재확인)" || break
    continue
  fi

  # 3. Check Quota/Rate-Limit Hit -> parse exact reset time -> SLEEP & AUTO-RESUME!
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
    RESUMED_FROM_SLEEP=1
    sleep_until_epoch "$TARGET_TS" "$QREASON" || break
    continue
  fi

  # 4. Fast-failure backoff (network drop / transient CLI glitch -> retry with backoff, never die forever unless STOP)
  if [ "$EXIT_CODE" -ne 0 ] && [ "$ELAPSED" -lt 20 ]; then
    CONSECUTIVE_FAST_FAILS=$((CONSECUTIVE_FAST_FAILS + 1))
    BACKOFF=$((CONSECUTIVE_FAST_FAILS * 60))
    if [ "$BACKOFF" -gt 900 ]; then BACKOFF=900; fi
    echo "[WARN] 빠른 오류 #${CONSECUTIVE_FAST_FAILS} (exit=$EXIT_CODE, elapsed=${ELAPSED}s) -> ${BACKOFF}s 후 재시도" | tee -a "$LOG_FILE"
    sleep_until_epoch $(( $(date +%s) + BACKOFF )) "일시 오류 백오프(${BACKOFF}초) 후 재시도" || break
    continue
  fi

  CONSECUTIVE_FAST_FAILS=0
  sleep 10
done

echo "[EXITED] Perpetual Quant CTO 종료 ($(date '+%F %T')). 로그: $LOG_FILE" | tee -a "$LOG_FILE"
