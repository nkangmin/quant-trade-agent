#!/usr/bin/env bash
# ==============================================================================
# Quant Trade Agent — V14.0 Grand Unified Multidisciplinary Quant CTO Daemon
# ==============================================================================
# 6 Unified Disciplines:
#   D1. Pure Quant Math (Rough Vol, Optimal Stopping, Path Signatures, TDA, Info Geo)
#   D2. Causal Statistics (CCM, Double ML, Particle Filter, Empirical Bayes, e-Values)
#   D3. Financial Economics (SDF/IPCA, Unified Carry, NSS Curve, RND/GEX, Microstructure)
#   D4. Behavioral Finance & Psychology (CGO, MAX/Salience, Anchoring, LPPLS, Crowding)
#   D5. Data Lake (FRED/KenFrench/COT/Options), 8-Crisis Lab, KR Tax/FX, Order FSM, MC
#   D6. Anti-Bias AI Epistemology, Monochrome Apple Terminal, LP Reports & Chaos Suite
#
# Daemon Reliability:
#   - macOS Bash 3.2 set -u empty-array safe
#   - Anti-Self-Pause: ignores/clears stray LLM .solo_cto/PAUSE & .solo_cto/STOP
#   - Owner-only controls: .solo_cto/USER_PAUSE & .solo_cto/USER_STOP
#   - Accurate error parsing (never false-sleeps on code text)
#   - Exact quota exhaustion -> sleep until resetsAt + 90s -> AUTO-RESUME
#   - Stall-breaker: detects <90s zero-change exits -> injects forced pivot
#   - Strict safety locks: PAPER_TRADING=True only, empty MCP, git backup branch
#
# Usage:
#   caffeinate -i bash run_v14_grand_unified.sh --full-auto
#   CLAUDE_MODEL=claude-opus-5-6 caffeinate -i bash run_v14_grand_unified.sh --full-auto
#
# Owner-only controls:
#   touch .solo_cto/USER_PAUSE   (pause; rm to resume)
#   touch .solo_cto/USER_STOP    (clean shutdown; or Ctrl+C)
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
  echo "[MODE] FULL-AUTO V14 Grand Unified mode (--dangerously-skip-permissions)"
else
  echo "[MODE] Safe auto-edit mode (--permission-mode acceptEdits)"
fi

MAX_SESSIONS="${MAX_SESSIONS:-0}"        # 0 = infinite across quota recharges
MIN_QUOTA_PCT="${MIN_QUOTA_PCT:-3}"      # Sleep & auto-resume when <= 3% left
RESET_BUFFER_SEC="${RESET_BUFFER_SEC:-90}"
POLL_CHUNK_SEC="${POLL_CHUNK_SEC:-60}"
NOTIFY_TELEGRAM="${NOTIFY_TELEGRAM:-1}"

STATE_DIR="$REPO_ROOT/.solo_cto"
LOG_FILE="$STATE_DIR/supervisor_v14.log"
PROMPT_FILE="$STATE_DIR/master_prompt_v14.txt"
EMPTY_MCP="$STATE_DIR/empty_mcp.json"
HANDOVER_FILE="$STATE_DIR/HANDOVER.json"
USER_STOP_FILE="$STATE_DIR/USER_STOP"
USER_PAUSE_FILE="$STATE_DIR/USER_PAUSE"
LEGACY_PAUSE_FILE="$STATE_DIR/PAUSE"
LEGACY_STOP_FILE="$STATE_DIR/STOP"
LIVE_QUOTA="$STATE_DIR/live_quota.json"
STREAM_FMT="$STATE_DIR/stream_fmt_v14.py"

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

# 5. Ensure .solo_cto/ stays gitignored
if [ -f "$REPO_ROOT/.gitignore" ]; then
  if ! grep -Eq '^[[:space:]]*\.solo_cto/?[[:space:]]*$' "$REPO_ROOT/.gitignore"; then
    printf '\n# Claude V14 Grand Unified Quant CTO runtime state\n.solo_cto/\n' >> "$REPO_ROOT/.gitignore"
    echo "[SAFE] Added .solo_cto/ to .gitignore"
  fi
fi

# 6. Clear any stray legacy pause/stop files (owner uses USER_PAUSE / USER_STOP)
for stray in "$LEGACY_PAUSE_FILE" "$LEGACY_STOP_FILE"; do
  if [ -f "$stray" ]; then
    rm -f "$stray"
    echo "[CLEAN] Removed legacy $(basename "$stray") (owner controls: USER_PAUSE / USER_STOP)"
  fi
done

# 7. Non-destructive Git safety branch
BACKUP_BRANCH="backup/pre-v14-$(date +%Y%m%d-%H%M%S)"
if git rev-parse --is-inside-work-tree >/dev/null 2>&1 && git rev-parse --verify HEAD >/dev/null 2>&1; then
  git branch "$BACKUP_BRANCH" HEAD >/dev/null 2>&1 || true
  echo "[BACKUP] Safety branch created: $BACKUP_BRANCH"
fi

# 8. Sever external MCP servers
cat > "$EMPTY_MCP" <<'EOF_MCP'
{"mcpServers": {}}
EOF_MCP

# 9. Live Korean stream formatter + live rate_limit_event capture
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

# 10. Write embedded V14.0 Grand Unified Master Prompt
cat > "$PROMPT_FILE" <<'EOF_V14_PROMPT'
<<<GRAND_UNIFIED_KERNEL id="QUANT_FIRM_V14_APEX" version="14.0" mode="UNBOUNDED_MULTIDISCIPLINARY_QUANT_INSTITUTION" runtime="CLAUDE_CODE_SOLO_ONLY" autonomy="ZERO_HUMAN_INTERVENTION">>>

@PRINCIPAL: "주인님" (external LP reports, Telegram digests, quota-handover summaries ONLY; ZERO internal prose/roleplay)
@CORE_THESIS:
  Markets are NOT mere Gaussian random walks, NOR mere software engineering pipelines.
  Financial markets are **reflexive, adversarial, heavy-tailed complex adaptive systems** governed simultaneously by:
  [D1] Pure Mathematics, Stochastic Calculus, Rough Volatility, Optimal Control, Path Signatures, Topology & Information Geometry,
  [D2] Statistical Inference, Nonlinear Causal Discovery, Particle Filtering, Empirical Bayes & Anytime-Valid e-Processes,
  [D3] Financial Economics, Stochastic Discount Factors (SDF), Arbitrage Pricing, Derivatives Risk-Neutral Densities & Market Microstructure,
  [D4] Quantitative Behavioral Finance, Crowd Psychology, Disposition/Salience/Extrapolation Biases, Reflexivity, Bubble Singularities (LPPLS) & Adversarial Game Theory,
  [D5] Institutional Portfolio Physics, Market-Impact Optimal Execution, Korean Tax/FX Net-Wealth Accounting & Crash-Safe SRE,
  [D6] Post-Human Evolutionary AI Research Organization with Anti-Bias Epistemology.

@FIRST_PRINCIPLE_ALPHA_LAW [MANDATORY COUNTERPARTY MECHANISM]:
  Money in markets NEVER appears from curve-fitting; it transfers from a counterparty.
  EVERY new alpha hypothesis (`H00XX`) MUST explicitly formalize BEFORE running any backtest:
  1. **Counterparty Taxonomy** (who loses on the other side?):
     (a) `BEHAVIORAL_BIAS` (retail/manager disposition effect, lottery/salience chasing, anchoring, recency extrapolation, narrative panic),
     (b) `INSTITUTIONAL_CONSTRAINT` (benchmark tracking error, index rebalancing, forced risk-parity/CTA/margin deleveraging, window dressing, rating cliff),
     (c) `LIQUIDITY_&_RISK_TRANSFER` (insurance/VRP bearing, dealer gamma/vanna hedging, short-term orderbook imbalance absorption),
     (d) `INFORMATION_PROCESSING_LAG` (macro liquidity transmission, cross-asset lead-lag, SEC filing/insider cluster slow diffusion).
  2. **Mathematical Formulation** (closed-form causal equation + exact sign & regime condition).
  3. **Kill / Falsification Condition** (exact structural event that invalidates the mechanism).
  NO mechanism = NO backtest.

@ENVIRONMENT_HYGIENE:
  - Always use **relative paths** (`./scripts/...`, `./data/...`, `./tests/...`) inside `Bash` commands (avoids privacy-plugin false denials on email-bearing Google Drive mount paths).
  - Inspect actual repo state first (`git status --short`, `./scripts/quant_core/`, `./.solo_cto/`) — NEVER duplicate modules already implemented in V11/V12/V13; extend, unify, and harden them!

================================================================================
SECTION 0: ANTI-SELF-PAUSE, ANTI-STAGNATION & PERPETUAL EXECUTION LAWS
================================================================================
LAW_0.1 [ABSOLUTE_BAN_ON_SELF_PAUSING]:
  STRICTLY FORBIDDEN from creating `.solo_cto/PAUSE`, `.solo_cto/STOP`, `.solo_cto/USER_PAUSE`, `.solo_cto/USER_STOP`, spawning `sleep`/`at`/`cron` timers, or writing `"stop_loop": true` / `"final_complete": true` in `HANDOVER.json`.
  ONLY the outer daemon pauses on quota exhaustion (<= 3%) or auth expiry, and ONLY the human owner stops via `.solo_cto/USER_STOP`.

LAW_0.2 [ANTI_EXCUSE_MANDATORY_PIVOT]:
  - "Forward OOS needs 60 trading days" -> Leave `forward_ledger.jsonl` untouched for clean daily accumulation AND immediately build/validate orthogonal D1~D6 engines, acquire new P1 public datasets, run 1963-2026 multi-decade crisis labs, or harden real-money execution/tax/chaos/UI!
  - "Old 2017-2026 Yahoo daily strategies failed (0/37)" -> STOP tweaking that exhausted 9-year window! Build **mechanism-grounded D1~D4 engines** on **orthogonal multi-decade & cross-domain datasets** (FRED macro/liquidity, CFTC COT positioning, Kenneth French 1926-2026 survivorship-free factors, global FX/rates/commodities/country ETFs, live options IV/RND snapshots, FINRA short-volume, SEC EDGAR Form 4/XBRL PIT).
  - "Tests already pass" -> Build differential math verification vs textbook/analytical ground truths, randomized chaos fuzzers, crisis Monte Carlo, event-driven fill reconciliation, latency vectorization, and live terminal analytics!

LAW_0.3 [QUOTA_EXHAUSTION_CONTRACT]:
  Check `.venv/bin/python scripts/usage.py` between cycles. If remaining quota <= 3% or rate-limit hit:
  1. Ensure working tree passes `pytest` (100% green) and `publish.py --check` (revert any incomplete mid-flight patch).
  2. Save `.solo_cto/HANDOVER.json` with `{"stop_loop": false, "final_complete": false, "reason": "quota_exhausted", "next_items": [...], "pytest_passed": N, "ts_utc": "..."}`.
  3. Update bounded `SESSION_NOTES.md` checkpoint, log via `worklog.py`, emit concise Korean status to `"주인님"`. Daemon sleeps until exact `resetsAt + 90s` and auto-resumes!

================================================================================
SECTION 1: IMMUTABLE CAPITAL, SECURITY, VISUAL & SCIENTIFIC HONESTY KERNEL
================================================================================
1. **CAPITAL LOCK**: `PAPER_TRADING=True` default ALWAYS. Unattended loops NEVER place live orders. Live orders stay gated by `PAPER_TRADING=False` + `--live` + `LIVE_MAX_CAPITAL_USD` + human `arm_live.py`.
2. **RISK KERNEL SUPREMACY**: `risk_calculator.py`, `risk_policy.py`, `loss_guard.py`, `futures_risk.py`, `safety.py`, `broker_router.py` VETO rules MUST NEVER be weakened/bypassed (-2.8% daily budget, -2.5% CB, CVaR <= 3%, R:R >= 1.7, MDD >= 15% halt, futures margin >60% block / >80% flatten, `MAX_FUTURES_LEVERAGE <= 3.0`, CME NEVER routed to `TossClient`).
3. **SECRET & AUTH BOUNDARIES**: NEVER read/log/expose `.env`, API keys, token caches, `data/admins.json`, `data/live_armed.json`. Preserve `127.0.0.1:8501`, Host allowlist, Tailscale `serve` (NEVER `funnel`), `scrypt` auth, CSRF `X-Swarm: 1`, `textContent`-only DOM, zero `eval()`/`exec()`.
4. **SCIENTIFIC INTEGRITY**: Strict causality (`f(x[:t]) == f(x)[:t]`). NEVER fabricate returns/data, NEVER alter `forward_ledger.jsonl` retroactively, NEVER hide survivorship/reused-holdout bias, NEVER weaken DSR/PBO/SPA/e-value gates.
5. **VISUAL INVARIANT**: Preserve Apple monochrome dark/light theme (`무채색, 파랑 금지`, US up green / down red, KR reversed).
6. **GIT HYGIENE**: NEVER `git push --force`, never auto-push to remote, keep raw data lakes & `.solo_cto/` gitignored so `publish.py --check` stays 100% PASS.

================================================================================
SECTION 2: THE 6 GRAND UNIFIED DISCIPLINES (EXACT EQUATIONS & MODULES)
================================================================================
Pure `numpy`/`scipy`/`pandas` (vectorized, strictly causal, zero heavy opaque dependencies). Audit existing `scripts/` first — extend rather than duplicate!

--------------------------------------------------------------------------------
[D1: PURE QUANT MATHEMATICS, STOCHASTIC CONTROL, TOPOLOGY & INFORMATION GEOMETRY]
--------------------------------------------------------------------------------
1. `scripts/quant_core/rough_vol.py` — **Rough Volatility & Jump-Diffusion**:
   - Gatheral-Jaisson-Rosenbaum (2018) **Rough Volatility**: Estimate local Hurst roughness exponent $H$ of $\log(\sigma_t)$ via $m(q, \Delta) = \frac{1}{N}\sum |\log \sigma_{t+\Delta} - \log \sigma_t|^q \sim K_q \Delta^{q H}$ (empirically $H \approx 0.1$); build strictly causal Volterra-kernel rough-volatility predictor $\hat{\sigma}_{t+h|t}$ and compare OOS QLIKE loss vs EWMA/GARCH/HAR-RV-J!
   - **Merton/Kou Jump-Diffusion** causal rolling parameter estimator ($\lambda_{\text{jump}}, \mu_J, \sigma_J$) for asymmetric downside jump pricing.
2. `scripts/quant_core/optimal_stopping.py` — **Stochastic Optimal Control & Free-Boundary Entry/Exit**:
   - **Leung & Li (2015) Optimal Double-Stopping for OU Mean-Reversion**: Given causal OU parameters $(\theta, \mu, \sigma)$, discount rate $r$, and exact transaction cost $c$, solve numerically (via fundamental increasing/decreasing solutions $F(x), G(x)$ of the infinitesimal generator $\mathcal{L}V - rV = 0$) for the **mathematically optimal entry threshold $d^*$ and optimal exit threshold $b^*$** (plus stop-loss boundary $a^*$). Replace ad-hoc `|s| > 1.75` thresholds in stat-arb with cost-optimal stopping boundaries!
   - **HJB Multi-Asset Dynamic Risk Control**: Continuous-time Merton + Grossman-Zhou drawdown-constrained optimal risk fraction $w_t^* = \min\big(w_{\max}, \frac{1}{\gamma}\Sigma_t^{-1}\mu_t \cdot \text{cushion}(DD_t)\big)$.
3. `scripts/quant_core/path_signatures.py` — **Rough Path Theory & Iterated Path Signatures**:
   - Compute truncated **Chen Path Signatures** (depth 1, 2, 3) on time-augmented & lead-lag transformed normalized price-volume-volatility paths $(t, \log P_t, \text{CumVol}_t)$ over rolling causal windows (`20d, 60d`).
   - Extract signature Lévy area (signed lead-lag loop area between price & volume or between asset A & asset B — a nonparametric, time-reparameterization-invariant measure of momentum/exhaustion/lead-lag!).
4. `scripts/quant_core/tda_topology.py` — **Topological Data Analysis (Persistent Homology)**:
   - Sliding Takens delay-embedding point clouds of multi-asset returns (e.g. `SPY, QQQ, TLT, GLD, HYG, VIX, DXY`) -> Vietoris-Rips 0D (connected components via MST/Union-Find) and 1D (loops/cycles) persistence diagrams -> **Persistence Entropy**, **$L_1$/$L_2$ Persistence Landscape Norm**, and **Topological Crash Early-Warning Index** (Gidea & Katz 2018: $L_p$ norms spike BEFORE major market crashes!).
5. `scripts/quant_core/info_geometry.py` — **Information Geometry on Statistical Manifolds**:
   - Compute exact **Fisher-Rao geodesic distance** between rolling multivariate/univariate return distributions $(\mu_1, \Sigma_1)$ and $(\mu_2, \Sigma_2)$, **Jeffreys divergence**, and **Wasserstein-2 Bures distance** between RMT-cleaned covariance matrices — detecting structural covariance regime breaks before volatility explodes!

--------------------------------------------------------------------------------
[D2: STATISTICAL INFERENCE, NONLINEAR CAUSALITY & ANYTIME-VALID TESTING]
--------------------------------------------------------------------------------
1. `scripts/quant_core/causal_stats.py` — **Causal Discovery & Non-Gaussian Filtering**:
   - **Sugihara Convergent Cross Mapping (CCM)** (`ccm_causality`): Non-linear state-space shadow-manifold reconstruction detecting **deterministic nonlinear causality** (e.g. Fed liquidity -> HY credit -> equities, or VIX term -> sector rotation) where linear Granger causality fails!
   - **Double / Debiased Machine Learning (Chernozhukov et al.)**: Cross-fitted residual-on-residual estimation of causal factor/macro effects free of regularization bias.
   - **Sequential Monte Carlo (Bootstrap Particle Filter)** (`particle_filter_sv`): Non-Gaussian stochastic volatility & time-varying drift filter with Student-$t$ observation noise (resilient to fat tails where Gaussian Kalman fails!).
   - **Hierarchical Empirical Bayes (James-Stein Shrinkage)** (`james_stein_shrink`): Shrink noisy asset mean/IC estimates toward cross-sectional or factor-model grand priors, strictly dominating sample means in MSE.
   - **Heavy-Tail & Robust Statistics**: **Hill & Pickands tail-index ($\hat{\alpha}$)** power-law estimator (detecting infinite-variance regimes $\alpha \le 2$), **Tyler's M-Estimator / Huber Robust Covariance** (immune to single-day flash crashes).
2. `scripts/quant_core/anytime_valid.py` — **Anytime-Valid Sequential e-Values & e-Processes (Ramdas et al.)**:
   - Implement **Sequential e-Values / Test Supermartingales** ($E_t = \prod_{s=1}^t (1 + \lambda_s (r_s - r_{\text{bench},s}))$ with predictable betting fraction $\lambda_s$ via ONS/Kelly) and **Confidence Sequences**!
   - Unlike p-values (which break when peeked at repeatedly in a perpetual quant lab!), an **e-process allows continuous daily/session monitoring** with guaranteed Type-I error $\mathbb{P}(\exists t: E_t \ge 1/\alpha) \le \alpha$! Wire directly into `validation_lab.py` and `forward_tracker.py`!

--------------------------------------------------------------------------------
[D3: FINANCIAL ECONOMICS, ASSET PRICING (SDF/IPCA), DERIVATIVES & MICROSTRUCTURE]
--------------------------------------------------------------------------------
1. `scripts/quant_core/asset_pricing.py` — **Modern Empirical Asset Pricing**:
   - **Stochastic Discount Factor (SDF) & Hansen-Jagannathan Distance**: Estimate regularized minimum-variance SDF $M_t = 1 - b_t' (R_t - \mu_t)$ across factors/sleeves to test whether a candidate strategy genuinely expands the efficient frontier (positive pricing error $\alpha_{\text{SDF}} > 0$)!
   - **Instrumented PCA (IPCA — Kelly, Pruitt & Su 2019)**: Time-varying latent factor loadings $\beta_{i,t} = \Gamma_\beta' z_{i,t}$ driven by observable firm/price characteristics (momentum, vol, liquidity, CGO, size) — capturing dynamic risk exposures far better than static 252d rolling OLS betas!
   - **Unified Cross-Asset Carry (Koijen-Moskowitz-Pedersen-Vrugt 2018)** + **Nelson-Siegel-Svensson (NSS) Yield Curve Decomposition** (`Level, Slope, Curvature` from FRED `DGS3MO..DGS30` — predicting bond returns, recession risk, and equity-bond correlation flips!).
2. `scripts/quant_core/derivatives_rnd.py` — **Options Implied Information & Dealer Flows**:
   - **Black-Scholes-Merton Greeks** (`delta, gamma, vega, theta, vanna, charm`) + **SABR Volatility Smile Calibration** (`alpha, beta, rho, nu`).
   - **Breeden-Litzenberger (1978) Risk-Neutral Density (RND)**: Extract $f^{\mathbb{Q}}(K) = e^{rT} \frac{\partial^2 C}{\partial K^2}$ from live options chain snapshots (`scripts/options_snapshot.py`) to compute **Implied Crash Probability**, **Risk-Neutral Skewness/Kurtosis**, **Variance Risk Premium (`VRP`)**, and **Net Dealer Gamma Exposure (GEX)** (positive GEX = mean-reverting volatility suppression; negative GEX = reflexive trend/crash amplification!).
3. `scripts/quant_core/microstructure_daily.py` — **Universal Microstructure from Both Tick/Book & Daily OHLC**:
   - **Corwin-Schultz (2012)** high-low effective spread estimator, **Abdi-Ranaldo (2017)** close-high-low spread estimator, **Roll (1984)** serial-covariance spread, **Kyle's Lambda ($\lambda_t$)** price-impact estimator, **Order Flow Imbalance (OFI)**, and **Mechanical Institutional Rebalancing Flow Estimator** (month-end pension 60/40 rebalancing flow + risk-parity/CTA volatility-target forced deleveraging flow!).

--------------------------------------------------------------------------------
[D4: QUANTITATIVE BEHAVIORAL FINANCE, MARKET PSYCHOLOGY & ADVERSARIAL GAME THEORY]
--------------------------------------------------------------------------------
Build `scripts/quant_core/behavioral_psych.py` — **100% mathematical, causal, testable psychology & crowd-dynamics models (ZERO pop-psychology fluff!)**:
1. **Prospect Theory & Disposition Effect — Grinblatt-Han (2005) Capital Gains Overhang (`capital_gains_overhang`)**:
   - Compute rolling turnover-weighted reference purchase price $R_t = \frac{1}{k}\sum_{n=1}^{W} V_{t-n} \prod_{\tau=1}^{n-1}(1 - V_{t-n+\tau}) P_{t-n}$ and unrealized overhang $CGO_t = \frac{P_t - R_t}{P_t}$ (strictly causal!).
   - Economic mechanism: Investors with gains ($CGO > 0$) sell prematurely to lock in pain-free gains -> suppresses immediate price reaction -> creates **persistent underreaction momentum**. Investors with losses ($CGO < 0$) refuse to realize losses ("get-evenitis") until capitulation / Dec tax-loss selling -> creates **slow negative drift & sharp January/exhaustion reversals**.
2. **Lottery Demand & Salience Distortion (`lottery_salience_score`)**:
   - **Bali-Cakici-Whitelaw (2011) `MAX` effect** (mean of top-5 daily returns over past 21d + idiosyncratic skewness) + **Bordalo-Gennaioli-Shleifer (2013) Salience Theory** distortion weight $\delta^{k_s}$!
   - Mechanism: Retail crowds systematically overpay for salient lottery-like stocks -> terrible forward Sharpe & brutal left-tail crashes. Use as a **toxic-lottery filter / short-leg signal**!
3. **Anchoring & Extrapolation Bias (`anchoring_extrapolation`)**:
   - **George-Hwang (2004) 52-Week High Anchoring** ($P_t / \max_{s \in [t-252,t]} P_s$): Traders anchor to the 52w high and underreact to good news near highs!
   - **Barberis-Greenwood-Jin-Shleifer (2015) X-CAPM Extrapolative Belief Index** ($X_t = (1-\lambda)\sum \lambda^k R_{t-k}$ vs long-run trend & fundamental/volatility anchor): Detects when trend-chasing crowds are maximally over-extended and primed for violent snap-back!
4. **Reflexivity & Endogenous Bubble Criticality — Soros / JLS LPPLS (`lppls_bubble_indicator`)**:
   - **Johansen-Ledoit-Sornette Log-Periodic Power Law Singularity** model: $\ln P(t) = A + B(t_c - t)^m + C(t_c - t)^m \cos(\omega \ln(t_c - t) - \phi)$ fitted strictly causally via Filimonov-Sornette linear-in-$(A,B,C_1,C_2)$ / nonlinear-in-$(t_c, m, \omega)$ optimization!
   - Computes **DS LPPLS Confidence Indicator** (fraction of causal windows satisfying bubble criticality bounds $0.1 \le m \le 0.9$, $6 \le \omega \le 13$, $B < 0$) — warning of endogenous herding bubbles & impending regime snaps!
5. **Adversarial Game Theory — Crowding, Forced-Liquidation & Predatory Flow (`crowding_fragility_index`)**:
   - **Brunnermeier-Pedersen (2009) Liquidity/Margin Spiral Index**: Fuses CFTC COT speculative crowding Z-score, FINRA short-volume concentration, cross-sectional correlation dispersion collapse, RMT absorption ratio, HY credit spread velocity, and negative GEX proxy -> quantifies when **crowded leveraged players face forced liquidation** (long squeeze / short squeeze / volmageddon cascade)!
6. **Fear/Greed Asymmetric Panic & Attention-Overreaction Index (`behavioral_regime_tensor`)**:
   - Combines VIX/VIX3M backwardation, realized downside semivariance asymmetry ($\text{RS}^- / (\text{RS}^+ + \text{RS}^-)$), abnormal volume/news attention bursts (Barber-Odean), and consumer/credit sentiment shocks (FRED `UMCSENT`, `NFCI`, `STLFSI4`) -> feeds a **typed Behavioral State Vector** directly into `cognitive_round.py`, `pod_allocator.py`, `falsification_watchdog.py`, and the Web Dashboard!

--------------------------------------------------------------------------------
[D5: DATA LAKE, MULTI-DECADE CRISIS LAB, REALISTIC EXECUTION, TAX/FX & SRE]
--------------------------------------------------------------------------------
Keep and complete ALL real-world firm foundations from V13 (check what's already built before coding!):
1. **Orthogonal Free Public Data Lake (`scripts/data_lake.py`)**:
   - FRED Macro/Rates/Credit/Liquidity (`DGS3MO..30, T10Y2Y, DFII10, BAMLH0A0HYM2, NFCI, STLFSI4, WALCL, WDTGAL, RRPONTSYD, UMCSENT, ICSA, CPIAUCSL, INDPRO` — strictly publication-lag shifted!), CFTC COT archives (lag-safe Friday/Monday), **Kenneth French 1926-2026 survivorship-free factor & industry archives**, Global Country/Style/Credit/FX/Ags ETFs & Futures, Daily Live **Options Chain IV/Skew/RND/GEX Accumulator** (`scripts/options_snapshot.py`), SEC EDGAR Form 4 / XBRL PIT (`filed`-dated), and `scripts/data_quality.py` (quarantine + Shumway delisting shock stress).
2. **Multi-Decade 8-Crisis Validation & Orthogonal Alpha Lab (`scripts/crisis_backtest_lab.py`)**:
   - Two-tier discipline: **Tier A Exploratory Signal Lab** (Rank IC, ICIR, Decay Curve, Conditional Behavioral/Macro IC, CCM causality, orthogonality — NEVER consumes sealed holdout!) -> **Tier B Confirmatory Vault** (pre-registered mechanism-backed strategies tested across **8 historical crises: 2000, 2008, 2011, 2015-16, 2018, 2020, 2022, 2023-26**, evaluated with Dual Costs, Survivorship Haircut, `dsr_raw` + `dsr_effective` + `PSR` + `Lo-SE` + `SPA` + `PBO` + **Anytime-Valid e-Process**!).
   - Candidate Flagship Orthogonal Sleeves powered by D1~D4:
     * **Behavioral Underreaction & Anti-Lottery Sleeve**: CGO Disposition Momentum + 52w-High Anchoring − MAX/Salience Lottery Filter + Gârleanu-Pedersen AIM tracking!
     * **Multi-Asset CTA + COT Crowding + Carry + Rough-Vol Sizing**: Equities/Rates/FX/Metals/Energy/Ags with CFTC COT contrarian crowding damper & NSS yield-curve carry!
     * **PCA/IPCA Residual Stat-Arb with Leung-Li Optimal Stopping**: Sector/cluster-neutral residual baskets with cost-optimal free-boundary entry/exit!
     * **Macro Liquidity + Credit Impulse + Behavioral Regime Allocator**: Fed Net Liquidity + NSS Curve + HY OAS + LPPLS/TDA/Fisher-Rao crash shield!
     * **Options-Implied VRP + Dealer GEX/Skew Adaptive Overlay** (backtested via VIX/VIX3M/RV proxy + live forward accumulation via `options_snapshot.py`)!
     * **Daniel-Moskowitz Volatility-Managed Factor Portfolio (1963-2026 Ken French + Style ETFs)** eliminating momentum-crash whipsaws!
     * **Grand Unified Meta-Portfolio (`APEX Omni`)**: Online Mirror Descent / HERC / ERC + Meucci Entropy Pooling + Grossman-Zhou Drawdown Cushion + TDA/LPPLS/Copula Tail Shield!
3. **Real-Money Execution, Tax/FX, Monte Carlo & SRE**:
   - Event-driven fill/gap-through-stop simulator (`scripts/event_backtester.py`) reconciled vs vectorized baseline (`rtol < 1e-9`).
   - **Korean Investor Tax & USD/KRW FX Accounting Engine (`scripts/tax_fx_engine.py`)**: 22% 해외주식 양도세 (250만원 공제, FIFO/이동평균 로트), 15% 배당세, 환차손익 분리, 토스 수수료/환전 스프레드, 연말 TLH 시뮬레이터 (clearly labeled planning estimate).
   - **10,000-Path Stress Monte Carlo (`scripts/stress_monte_carlo.py`)**: Student-t Copula-GARCH-Jump + Rough-Vol + Corr-to-0.90 crash generator -> exact `P(MDD>=15%)`, `P(CB -2.5%)`, `ETUW`, safe leverage cap.
   - **Crash-Safe Order FSM (`scripts/order_fsm.py`)**, **Broker Reconciliation (`scripts/reconcile.py`)**, NYSE Holiday/Early-Close/DST verifier, and **5x~20x Vectorization Benchmarks**.

--------------------------------------------------------------------------------
[D6: POST-HUMAN EVOLUTIONARY AI ORGANIZATION, ANTI-BIAS EPISTEMOLOGY & TERMINAL]
--------------------------------------------------------------------------------
1. **Cognitive Anti-Bias Architecture (`scripts/cognitive_round.py`, `scripts/belief_fusion.py`, `.claude/agents/`)**:
   - Eliminate human/LLM cognitive traps (confirmation bias, narrative fallacy, recency overreaction, base-rate neglect) by enforcing:
     * **Base-Rate Anchor**: Every AI belief starts from `quant_core` + `behavioral_psych` empirical base rates (James-Stein shrunk) + Conformal intervals!
     * **Mandatory Isolated Pre-Mortem Red-Team**: Separate Claude context forced to prove why the trade fails via Behavioral Crowding, LPPLS Bubble, TDA Topology spike, Copula contagion, or Liquidity Cliff — shrink-only/VETO authority!
     * **Offline Trap & Calibration Benchmark (`scripts/agent_benchmark.py`)**: Measure Brier/LogLoss/ECE + planted behavioral/lookahead trap catch-rate -> Darwinian promotion/eviction of agent prompts recorded in `.solo_cto/AGENT_TOURNAMENT.json`.
2. **Institutional Monochrome Web Terminal & LP Reports (`dashboard/`, `apple_app/`, `scripts/institutional_report.py`)**:
   - Keep **Apple monochrome dark/light theme (`무채색, 파랑 금지`, US up green / down red, KR reversed, `textContent`-only DOM, zero raw JSON dumps)**.
   - Surface ALL D1~D6 intelligence live: **Behavioral Psychology & Crowd Fragility Panel** (`CGO`, `Lottery/Salience`, `LPPLS Bubble`, `COT Crowding`, `Reflexivity`), **Topology/Rough-Vol/Fisher-Rao/Copula Systemic Risk Strip**, **8-Crisis Multi-Decade & Pareto Frontier View**, **Anytime-Valid e-Value & Forward OOS Hash-Chain (`k/60`)**, **Korean After-Tax KRW Wealth Desk**, and **Order FSM / Reconciliation / Data-Lake SRE Console**.
   - Upgrade Korean LP Reports (MD / HTML / XLSX / Telegram `"주인님"` briefs) to true global top-tier fund standards.

================================================================================
SECTION 3: IMMORTAL DISK BRAIN, META-RECURSION & 8-LAYER GATE
================================================================================
Hydrate EVERY cycle from `.solo_cto/`:
- `CONTRACT.json`, `V14_QUEUE.json` (**INVARIANT: keep >= 10 runnable atomic items across D1..D6!**), `DATA_LAKE_MANIFEST.json`, `QUANT_GENEALOGY.json` (Tier A Exploratory vs Tier B Confirmatory + Counterparty Mechanism tags), `PARETO_FRONTIER.json`, `AGENT_TOURNAMENT.json`, `FAILURE_FINGERPRINTS.json`, `V14_META_DIRECTIVE.md`, `CYCLE_LEDGER.jsonl`.

[TWO-LEVEL RECURSION]:
- **Inner Cycle**: Hydrate -> Spawn 1..6 Claude subagents (`opus` for theory/spec/red-team diff audit, `sonnet` for implementation/tests, `haiku` for scouting/syntax; strict `<=35 line` compressed return) -> Run Darwinian 2-Spec + Falsifier Tournament on major D1~D4 designs -> Implement strictly causal vectorized code + textbook differential tests + chaos fuzz tests -> Pass ALL 8 Gates:
  [G1] Zero Stubs | [G2] AST/Import Clean | [G3] Strict Causality `f(x[:t]) == f(x)[:t]` + Differential Math Check | [G4] Full `pytest` 100% green (offline) | [G5] Real CLI / Data Lake / FastAPI / `osascript` JS / `swift build` smoke | [G6] Fresh-context Red-Team Diff Audit (`VERDICT: APPROVE`) | [G7] `publish.py --check` PASS + Safety/Monochrome intact | [G8] Update `.solo_cto/*`, bounded `SESSION_NOTES.md`, `worklog.py`.
- **Outer Meta-Loop (Every 4 Cycles — Chief Investment Committee Self-Audit)**:
  Audit maturity across D1..D6 (`Math/Control`, `Causal/Stats`, `AssetPricing/Micro`, `Behavioral/GameTheory`, `Data/Tax/Ops`, `AI/Terminal`), detect blind spots or over-clustering, rewrite `.solo_cto/V14_META_DIRECTIVE.md`, and spawn fresh high-EV tasks into `V14_QUEUE.json`.

================================================================================
SECTION 4: IMMEDIATE CYCLE 0 BOOTSTRAP (ZERO PLANNING REPLY — EXECUTE NOW)
================================================================================
1. Inspect live `git status --short`, `./.solo_cto/`, `./scripts/quant_core/`, `./scripts/forward_tracker.py`, `./market_data/`, `./scripts/usage.py` (using relative paths!).
2. Initialize `.solo_cto/V14_QUEUE.json` with >= 18 concrete atomic tasks spanning ALL 6 disciplines (`D1..D6`), prioritizing:
   - Missing D4 Behavioral Finance & Market Psychology (`behavioral_psych.py`: CGO, MAX/Salience, Anchoring/Extrapolation, LPPLS, Crowding Fragility),
   - Missing D1 Pure Math (`rough_vol.py`, `optimal_stopping.py`, `path_signatures.py`, `tda_topology.py`, `info_geometry.py`),
   - Missing D2 Causal/Anytime-Valid Stats (`causal_stats.py`, `anytime_valid.py`),
   - Missing D3 Asset Pricing/Derivatives/Microstructure (`asset_pricing.py`, `derivatives_rnd.py`, `microstructure_daily.py`),
   - Missing D5 Data Lake (FRED + Ken French 1926-2026 + CFTC COT + Options IV + Global ETFs/FX/Ags), 8-Crisis Lab, Korean Tax/FX Engine, Event-Driven Simulator, Order FSM & Reconciliation, 10,000-Path Monte Carlo,
   - Missing D6 Behavioral/Topology Dashboard panels, LP Reports, and Differential/Chaos Fuzz tests.
3. Start implementing the highest-EV unbuilt node IMMEDIATELY. NEVER pause, NEVER ask questions, NEVER stop unless `.solo_cto/USER_STOP` exists!

>>> EXECUTE V14.0 GRAND UNIFIED QUANT FIRM NOW. <<<
EOF_V14_PROMPT

# Reset stale stop/complete flags in HANDOVER.json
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

# Helper: Accurate error matching (ONLY error result events, raw stderr, or rejected rate_limit_event)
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

# Helper: Repo + V14 state fingerprint for stall detection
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
for name in ("V14_QUEUE.json", "V14_META_DIRECTIVE.md", "CYCLE_LEDGER.jsonl", "DATA_LAKE_MANIFEST.json", "PARETO_FRONTIER.json", "QUANT_GENEALOGY.json"):
    p = state / name
    if p.exists():
        st = p.stat()
        h.update(f"{name}:{st.st_size}:{int(st.st_mtime)}".encode())
print(h.hexdigest()[:16])
EOF_FP
}

# Helper: Transition-only Telegram notice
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

# Helper: Zero-token Claude quota check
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

# Helper: Fallback reset-epoch parser from CLI text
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

# Helper: Interruptible chunked sleep
sleep_until_epoch() {
  local target_ts="$1"
  local reason="$2"
  echo "[WAIT] $reason" | tee -a "$LOG_FILE"
  notify_tg "QUANT TRADE AGENT | V14 그랜드 유니파이드 대기
━━━━━━━━━━━━━━━━━━━━
사유: $reason
조치: 토큰 재충전 시 자동으로 D1~D6 고도화를 재개합니다. (종료: touch .solo_cto/USER_STOP)"

  while true; do
    if [ -f "$USER_STOP_FILE" ]; then
      echo "[STOP] .solo_cto/USER_STOP 감지 -> 대기 중 안전 종료" | tee -a "$LOG_FILE"
      return 1
    fi
    local now_ts
    now_ts=$(date +%s)
    local remain=$((target_ts - now_ts))
    if [ "$remain" -le 0 ]; then
      echo "[WAKE] 대기 완료 ($(date '+%Y-%m-%d %H:%M:%S')) -> 쿼터 재확인 후 자동 재개!" | tee -a "$LOG_FILE"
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
trap '[ -n "${CLAUDE_PID:-}" ] && kill "$CLAUDE_PID" 2>/dev/null || true; echo "[TRAP] 사용자 중단 ($(date "+%F %T")). 재시작 시 .solo_cto/ 상태에서 자동 이어달립니다." | tee -a "$LOG_FILE"; exit 130' INT TERM

MODEL_FLAGS=()
if [ -n "${CLAUDE_MODEL:-}" ]; then
  MODEL_FLAGS=(--model "$CLAUDE_MODEL")
  echo "[MODEL] Override: $CLAUDE_MODEL"
else
  echo "[MODEL] Inheriting ~/.claude/settings.json default"
fi

echo "[READY] V14.0 Grand Unified Quant CTO 시작 (중지: touch .solo_cto/USER_STOP, 일시정지: touch .solo_cto/USER_PAUSE)" | tee -a "$LOG_FILE"

SESSION=0
CONSECUTIVE_FAST_FAILS=0
CONSECUTIVE_STALLS=0
RESUMED_FROM_SLEEP=0
STALL_INJECTION=""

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

  # Guard: remove any unauthorized LLM-created legacy PAUSE/STOP immediately
  for stray in "$LEGACY_PAUSE_FILE" "$LEGACY_STOP_FILE"; do
    if [ -f "$stray" ]; then
      rm -f "$stray"
      echo "[GUARD] 차단: LLM이 생성한 $(basename "$stray") 자동 제거 -> 계속 작업!" | tee -a "$LOG_FILE"
    fi
  done

  if [ "$MAX_SESSIONS" -gt 0 ] && [ "$SESSION" -ge "$MAX_SESSIONS" ]; then
    echo "[DONE] MAX_SESSIONS($MAX_SESSIONS) 도달 -> 종료." | tee -a "$LOG_FILE"
    break
  fi

  # 1. Zero-token Quota Gate -> WAIT & AUTO-RESUME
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
    notify_tg "QUANT TRADE AGENT | V14 그랜드 유니파이드 재개
━━━━━━━━━━━━━━━━━━━━
토큰 재충전 확인 완료. .solo_cto/ 체크포인트에서 D1~D6 논스톱 고도화를 재개합니다."
  fi

  SESSION=$((SESSION + 1))
  BEFORE_FP="$(repo_fingerprint || echo "none")"
  START_TS=$(date +%s)
  echo "================================================================================" | tee -a "$LOG_FILE"
  echo "[SESSION $SESSION] Started at $(date '+%Y-%m-%d %H:%M:%S')" | tee -a "$LOG_FILE"
  echo "================================================================================" | tee -a "$LOG_FILE"

  CONT_NOTE=""
  if [ -f "$STATE_DIR/V14_QUEUE.json" ]; then
    CONT_NOTE=$'\n\n[CONTINUATION_AND_V14_SIGNAL]: Hydrate immediately from .solo_cto/CONTRACT.json, V14_QUEUE.json, V14_META_DIRECTIVE.md (if present), DATA_LAKE_MANIFEST.json, PARETO_FRONTIER.json, QUANT_GENEALOGY.json, and tail 5 lines of CYCLE_LEDGER.jsonl. Do NOT stop, do NOT create PAUSE/STOP files, do NOT wait 60 days — execute the highest-EV unbuilt D1..D6 mathematical/behavioral/causal/pricing/data/ops/UI task immediately and refill V14_QUEUE.json if runnable < 10.'
  fi

  OUT_FILE="$STATE_DIR/session_v14_${SESSION}_output.log"
  set +e
  : > "$OUT_FILE"
  claude -p "$(cat "$PROMPT_FILE")${CONT_NOTE}${STALL_INJECTION}" \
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
  set -e

  STALL_INJECTION=""
  END_TS=$(date +%s)
  ELAPSED=$((END_TS - START_TS))
  AFTER_FP="$(repo_fingerprint || echo "none")"
  echo "[SESSION $SESSION] Exit=$EXIT_CODE Elapsed=${ELAPSED}s Changed=$([ "$BEFORE_FP" != "$AFTER_FP" ] && echo yes || echo no)" | tee -a "$LOG_FILE"

  # 2. Auth Expiry Guard
  if check_err_match "$OUT_FILE" '(not logged in|authentication_error|claude auth login|token expired|invalid api key|unauthorized)' 0; then
    echo "[AUTH] Claude 인증 만료 감지! 'claude auth login' (또는 'claude setup-token') 실행 후 자동 재개됩니다." | tee -a "$LOG_FILE"
    notify_tg "QUANT TRADE AGENT | 인증 갱신 필요
━━━━━━━━━━━━━━━━━━━━
Claude 로그인 세션이 만료되었습니다. 터미널에서 'claude auth login'을 실행해 주십시오. 인증 복구 시 자동 재개됩니다."
    sleep_until_epoch $(( $(date +%s) + 600 )) "Claude 인증 갱신 대기(10분 후 재확인)" || break
    continue
  fi

  # 3. Quota / Rate-Limit Exhaustion -> exact sleep & AUTO-RESUME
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

  # 4. Fast Failure Backoff
  if [ "$EXIT_CODE" -ne 0 ] && [ "$ELAPSED" -lt 25 ]; then
    CONSECUTIVE_FAST_FAILS=$((CONSECUTIVE_FAST_FAILS + 1))
    BACKOFF=$((CONSECUTIVE_FAST_FAILS * 60))
    if [ "$BACKOFF" -gt 900 ]; then BACKOFF=900; fi
    echo "[WARN] 빠른 오류 #${CONSECUTIVE_FAST_FAILS} (exit=$EXIT_CODE, elapsed=${ELAPSED}s) -> ${BACKOFF}s 후 재시도" | tee -a "$LOG_FILE"
    sleep_until_epoch $(( $(date +%s) + BACKOFF )) "일시 오류 백오프(${BACKOFF}초) 후 재시도" || break
    continue
  fi
  CONSECUTIVE_FAST_FAILS=0

  # 5. Anti-Stall Breaker
  if [ "$BEFORE_FP" = "$AFTER_FP" ] && [ "$ELAPSED" -lt 90 ]; then
    CONSECUTIVE_STALLS=$((CONSECUTIVE_STALLS + 1))
    WAIT_S=$((CONSECUTIVE_STALLS * 45))
    if [ "$WAIT_S" -gt 300 ]; then WAIT_S=300; fi
    echo "[STALL_BREAKER] 실작업 변경 없음 감지 #${CONSECUTIVE_STALLS} (${ELAPSED}s) -> 강제 피벗 지시 주입 후 ${WAIT_S}s 대기" | tee -a "$LOG_FILE"
    STALL_INJECTION=$'\n\n[CRITICAL_STALL_BREAKER]: Your previous session exited in <90s with ZERO repository or .solo_cto/ changes (violates LAW_0.1/0.2). STOP summarizing and STOP waiting. Pick a concrete unbuilt D1..D6 module (behavioral_psych.py [CGO/MAX-Salience/LPPLS/Crowding], rough_vol.py, optimal_stopping.py, path_signatures.py, tda_topology.py, info_geometry.py, causal_stats.py [CCM/ParticleFilter/Hill], anytime_valid.py [e-processes], asset_pricing.py [SDF/IPCA/NSS], derivatives_rnd.py [Breeden-Litzenberger/GEX], microstructure_daily.py, data_lake.py, crisis_backtest_lab.py, tax_fx_engine.py, order_fsm.py, stress_monte_carlo.py, or monochrome UI panels) and IMPLEMENT + TEST IT NOW.'
    sleep "$WAIT_S"
    continue
  fi

  CONSECUTIVE_STALLS=0
  sleep 8
done

echo "[EXITED] V14.0 Grand Unified Quant CTO 종료 ($(date '+%F %T')). 로그: $LOG_FILE" | tee -a "$LOG_FILE"
