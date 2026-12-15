"""과최적화 검증 실험실: DSR, CPCV, PBO, Reality Check/SPA, 비용 스트레스, 봉인 홀드아웃, 종합 gauntlet.

수익률은 모두 기간별(예: 일간) 단순 수익률 1차원 배열이며, Sharpe 는 연율화하지 않은 기간 단위다.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from itertools import combinations
from math import comb, e, sqrt
from pathlib import Path

import numpy as np
from scipy.stats import kurtosis, norm, skew

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import experiments  # noqa: E402

EULER_GAMMA = 0.5772156649015329


def _arr(r) -> np.ndarray:
    return np.asarray(r, dtype=float).ravel()


def sharpe(r) -> float:
    r = _arr(r)
    if len(r) < 2:
        return 0.0
    sd = r.std(ddof=1)
    return float(r.mean() / sd) if sd > 1e-15 else 0.0


def expected_max_sr(n_trials: int, sr_var: float) -> float:
    if n_trials <= 1:
        return 0.0
    return float(sqrt(sr_var) * ((1 - EULER_GAMMA) * norm.ppf(1 - 1.0 / n_trials)
                                 + EULER_GAMMA * norm.ppf(1 - 1.0 / (n_trials * e))))


def deflated_sharpe(r, n_trials: int | None = None, sr_var: float | None = None) -> float:
    """DSR 확률(0~1). n_trials 가 None 이면 experiments 장부의 시행 수를 쓴다."""
    r = _arr(r)
    t = len(r)
    if t < 3:
        return 0.0
    if n_trials is None:
        n_trials = max(1, int(experiments.summary()["tried"]))
    sr = sharpe(r)
    if sr_var is None:
        sr_var = 1.0 / (t - 1)
    sr0 = expected_max_sr(int(n_trials), sr_var)
    g3 = float(skew(r))
    g4 = float(kurtosis(r, fisher=False))
    denom = 1.0 - g3 * sr + (g4 - 1.0) / 4.0 * sr * sr
    if denom <= 1e-12:
        return 0.0
    return float(norm.cdf((sr - sr0) * sqrt(t - 1) / sqrt(denom)))


def cpcv_splits(n: int, n_groups: int, k_test: int, purge: int = 0, embargo: int = 0):
    """조합 퍼지 교차검증 분할. [(train_idx, test_idx), ...] (C(N,k) 개).

    train 에서는 테스트 구간 앞 purge 개와 뒤 purge+embargo 개를 제거한다."""
    if not (1 <= k_test < n_groups <= n):
        raise ValueError("1 <= k_test < n_groups <= n 이어야 합니다")
    bounds = np.linspace(0, n, n_groups + 1).astype(int)
    out = []
    for combo in combinations(range(n_groups), k_test):
        test_mask = np.zeros(n, bool)
        banned = np.zeros(n, bool)
        for g in combo:
            a, b = bounds[g], bounds[g + 1]
            test_mask[a:b] = True
            banned[max(0, a - purge):min(n, b + purge + embargo)] = True
        out.append((np.flatnonzero(~banned), np.flatnonzero(test_mask)))
    return out


def cpcv_paths_oos_sharpe(returns, n_groups: int, k_test: int, purge: int = 0, embargo: int = 0) -> dict:
    """분할별 OOS Sharpe 와, 각 그룹을 서로 다른 분할에서 이어 붙인 경로별 Sharpe (경로 수 = C(N,k)*k/N)."""
    r = _arr(returns)
    n = len(r)
    bounds = np.linspace(0, n, n_groups + 1).astype(int)
    splits = cpcv_splits(n, n_groups, k_test, purge, embargo)
    combos = list(combinations(range(n_groups), k_test))
    split_sr = [sharpe(r[te]) for _, te in splits]
    n_paths = comb(n_groups, k_test) * k_test // n_groups
    used = [0] * n_groups
    paths = [[] for _ in range(n_paths)]
    for combo in combos:
        for g in combo:
            if used[g] < n_paths:
                paths[used[g]].append(r[bounds[g]:bounds[g + 1]])
                used[g] += 1
    path_sr = [sharpe(np.concatenate(p)) for p in paths if p]
    return {"split_sharpe": split_sr, "path_sharpe": path_sr, "n_splits": len(splits), "n_paths": n_paths}


def pbo(perf_matrix, n_slices: int = 8) -> float:
    """CSCV 과최적화 확률. 행=시간, 열=전략 후보. 표본내 최고가 표본외 중앙값 이하일 확률."""
    m = np.asarray(perf_matrix, dtype=float)
    t, k = m.shape
    n_slices = min(n_slices, t - t % 2)
    if k < 2 or n_slices < 2:
        raise ValueError("후보 2개 이상, 시간 2행 이상 필요")
    bounds = np.linspace(0, t, n_slices + 1).astype(int)
    slices = [m[bounds[i]:bounds[i + 1]] for i in range(n_slices)]

    def sr_cols(x):
        sd = x.std(axis=0, ddof=1)
        return np.where(sd > 1e-15, x.mean(axis=0) / np.where(sd > 1e-15, sd, 1), 0.0)

    logits = []
    for combo in combinations(range(n_slices), n_slices // 2):
        rest = [i for i in range(n_slices) if i not in combo]
        is_sr = sr_cols(np.vstack([slices[i] for i in combo]))
        oos_sr = sr_cols(np.vstack([slices[i] for i in rest]))
        best = int(np.argmax(is_sr))
        rank = (oos_sr < oos_sr[best]).sum() + 1 + 0.5 * ((oos_sr == oos_sr[best]).sum() - 1)
        w = rank / (k + 1)
        logits.append(np.log(w / (1 - w)))
    return float(np.mean(np.array(logits) <= 0))


def _stationary_idx(t: int, n_boot: int, block: int, rng) -> np.ndarray:
    p = 1.0 / max(1, block)
    idx = np.empty((n_boot, t), dtype=np.int64)
    idx[:, 0] = rng.integers(0, t, n_boot)
    jump = rng.random((n_boot, t)) < p
    fresh = rng.integers(0, t, (n_boot, t))
    for i in range(1, t):
        idx[:, i] = np.where(jump[:, i], fresh[:, i], (idx[:, i - 1] + 1) % t)
    return idx


def _boot_means(x: np.ndarray, n_boot: int, block: int, seed: int) -> np.ndarray:
    t = x.shape[0]
    idx = _stationary_idx(t, n_boot, block, np.random.default_rng(seed))
    return np.stack([x[idx[b]].mean(axis=0) for b in range(n_boot)])


def whites_reality_check(excess_returns_matrix, n_boot: int = 500, block: int = 10, seed: int = 0) -> dict:
    """귀무: 어떤 후보도 벤치마크를 못 이긴다. 행=시간, 열=후보(벤치마크 대비 초과수익)."""
    x = np.asarray(excess_returns_matrix, dtype=float)
    if x.ndim == 1:
        x = x[:, None]
    t = x.shape[0]
    mean = x.mean(axis=0)
    stat = float(np.max(sqrt(t) * mean))
    bm = _boot_means(x, n_boot, block, seed)
    boot = np.max(sqrt(t) * (bm - mean), axis=1)
    return {"stat": stat, "p_value": float((np.sum(boot >= stat) + 1) / (n_boot + 1)), "best": int(np.argmax(mean))}


def hansen_spa(excess_returns_matrix, n_boot: int = 500, block: int = 10, seed: int = 0) -> dict:
    """Hansen SPA: 표준화 통계와 열등 후보 재중심화(consistent p-value)."""
    x = np.asarray(excess_returns_matrix, dtype=float)
    if x.ndim == 1:
        x = x[:, None]
    t = x.shape[0]
    mean = x.mean(axis=0)
    bm = _boot_means(x, n_boot, block, seed)
    omega = np.maximum((sqrt(t) * (bm - mean)).std(axis=0, ddof=1), 1e-12)
    stat = float(max(0.0, np.max(sqrt(t) * mean / omega)))
    thr = omega / sqrt(t) * sqrt(2 * np.log(np.log(max(t, 3))))
    mu_c = np.where(mean >= -thr, 0.0, mean)  # 열등 후보는 0 으로 올리지 않음
    boot = np.maximum(0.0, np.max(sqrt(t) * (bm - mean + mu_c) / omega, axis=1))
    return {"stat": stat, "p_value": float((np.sum(boot >= stat) + 1) / (n_boot + 1)), "best": int(np.argmax(mean / omega))}


def block_bootstrap_ci(r, stat=np.mean, block: int = 10, n: int = 1000, alpha: float = 0.05, seed: int = 0):
    r = _arr(r)
    idx = _stationary_idx(len(r), n, block, np.random.default_rng(seed))
    vals = np.array([stat(r[i]) for i in idx])
    return float(np.quantile(vals, alpha / 2)), float(np.quantile(vals, 1 - alpha / 2))


def cost_stress(gross_returns, turnover, cost_bps: float, mults=(0.5, 1, 2, 3)) -> dict:
    g = _arr(gross_returns)
    to = np.broadcast_to(_arr(turnover), g.shape) if np.ndim(turnover) == 0 or len(_arr(turnover)) == 1 else _arr(turnover)
    out = {}
    for m in mults:
        net = g - to * cost_bps / 1e4 * m
        out[m] = {"sharpe": sharpe(net), "cum_return": float(np.prod(1 + net) - 1)}
    return out


class HoldoutGuard:
    """봉인된 마지막 구간. open() 은 단 1회만 허용하고, 열람 기록을 json 경로에 남긴다."""

    def __init__(self, n: int, frac: float, log_path):
        self.n = int(n)
        self.start = int(round(n * (1 - frac)))
        self.log_path = Path(log_path)
        self._opened = False

    @property
    def dev_idx(self) -> np.ndarray:
        return np.arange(0, self.start)

    def _log(self) -> list:
        try:
            return json.loads(self.log_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def open(self, reason: str = "") -> np.ndarray:
        if self._opened or any(x.get("start") == self.start and x.get("n") == self.n for x in self._log()):
            raise RuntimeError("봉인 홀드아웃은 이미 열람되었습니다 (1회만 허용)")
        self._opened = True
        rows = self._log()
        rows.append({"ts": datetime.now().isoformat(timespec="seconds"), "n": self.n, "start": self.start, "reason": str(reason)[:200]})
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        return np.arange(self.start, self.n)


holdout_guard = HoldoutGuard


def sealed_holdout(n: int, frac: float, log_path):
    """(개발구간 인덱스, 가드) 를 돌려준다. 홀드아웃 인덱스는 guard.open() 으로만 얻는다."""
    g = HoldoutGuard(n, frac, log_path)
    return g.dev_idx, g


def gauntlet(returns, turnover, perf_matrix, excess_matrix=None, cost_bps: float = 5.0, n_trials: int | None = None,
             guard: HoldoutGuard | None = None, dsr_min: float = 0.95, pbo_max: float = 0.5, spa_alpha: float = 0.05,
             n_boot: int = 300, block: int = 10, seed: int = 0, gross_returns=None) -> dict:
    """gross_returns 를 주면 returns 는 '1x 비용 차감 순수익'으로 보고, 비용 검사는 gross-k·cost 로 정확히 계산한다(1x/2x 이중 차감 없음).
    주지 않으면(하위호환) returns 를 비용 차감 전 수익으로 간주해 returns-k·cost 로 계산한다."""
    r = _arr(returns)
    gr = None if gross_returns is None else _arr(gross_returns)
    if gr is not None and len(gr) != len(r):
        raise ValueError("gross_returns 길이가 returns 와 다름")
    to = _arr(turnover)
    pm = np.asarray(perf_matrix, dtype=float)
    ex = pm if excess_matrix is None else np.asarray(excess_matrix, dtype=float)
    if n_trials is None:
        n_trials = max(1, int(experiments.summary()["tried"]), pm.shape[1])
    dev = guard.dev_idx if guard is not None else np.arange(len(r))
    rd = r[dev]
    to_d = to[dev] if len(to) == len(r) else to
    checks, reasons = {}, []

    d = deflated_sharpe(rd, n_trials)
    checks["dsr"] = {"value": d, "ok": d > dsr_min}
    p = pbo(pm[dev] if len(pm) == len(r) else pm)
    checks["pbo"] = {"value": p, "ok": p < pbo_max}
    s = hansen_spa(ex[dev] if len(ex) == len(r) else ex, n_boot, block, seed)
    checks["spa"] = {"value": s["p_value"], "ok": s["p_value"] < spa_alpha}
    c2 = cost_stress(gr[dev] if gr is not None else rd, to_d, cost_bps, mults=(2,))[2]["sharpe"]
    checks["cost2x"] = {"value": c2, "ok": c2 > 0}
    if guard is None:
        checks["holdout"] = {"value": None, "ok": False}
    else:
        h = guard.open("gauntlet")
        to_h = to[h] if len(to) == len(r) else to
        hs = cost_stress(gr[h] if gr is not None else r[h], to_h, cost_bps, mults=(1,))[1]["sharpe"]
        checks["holdout"] = {"value": hs, "ok": hs > 0}
    names = {"dsr": "DSR 미달", "pbo": "PBO 과다", "spa": "SPA 귀무 기각 실패", "cost2x": "2배 비용 순 Sharpe<=0", "holdout": "홀드아웃 실패/미실시"}
    reasons = [names[k] for k, v in checks.items() if not v["ok"]]
    return {"checks": checks, "passed": not reasons, "reasons": reasons, "n_trials": int(n_trials)}
