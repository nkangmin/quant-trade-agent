"""RD-Agent(Q) 를 본뜬 닫힌 연구 고리(결정적, LLM·주문 없음). PAPER 연구 전용.

가설(메커니즘 선언) → 지식 숲에 저장 → 워크포워드 백테스트 → 판정 → UCB1 밴딧이 다음 팔(특징/모형/회전율)을 고른다.
데이터는 홀드아웃 경계(SPY 달력의 75%, 첫 실행 때 고정) 앞에서 잘라 읽는다. 봉인 홀드아웃은 열지 않으므로
gauntlet 의 홀드아웃 관문은 항상 미실시이고 최종 판정은 REJECTED 가 상한이다(개발구간 통과 여부는 따로 적는다).

  .venv/bin/python scripts/rd_agent_quant.py [--trials 12] [--max-seconds 600]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import cross_asset_data  # noqa: E402
import experiments  # noqa: E402
from alpha_combiner import CRISES, UNIVERSE  # noqa: E402
from quant_core import validation_lab as vl  # noqa: E402
from quant_core.alpha_ml_core import _xs_rank  # noqa: E402
from quant_core.cost_models import HARSH_ONE_WAY_BPS  # noqa: E402

HOLDOUT_FRAC = 0.25
LAG = 1                      # 결정 i → 체결 i+1 → 수익 i+2
HORIZON, REFIT, TRAIN_WINDOW, MIN_TRAIN, EMBARGO = 5, 63, 756, 200, 5
EVAL_START = 400             # 모든 시행이 같은 행에서 평가되도록 고정
TOP_K = 6
CRISIS_MDD_MAX = 0.15
ARMS = ("features", "model", "turnover")
BASE_CONFIG = {"features": "momentum", "model": "ridge", "rebalance": 5, "trade_rate": 1.0, "band": 0.0}
MUTATIONS = {
    "features": [{"features": f} for f in ("momentum_reversal", "momentum_risk", "momentum_volume", "all")],
    "model": [{"model": m} for m in ("kernel_ridge", "shallow_tree", "regime_ridge", "ridge")],
    "turnover": [{"rebalance": 21}, {"trade_rate": 0.25}, {"band": 0.02}, {"rebalance": 21, "trade_rate": 0.5},
                 {"trade_rate": 0.5}],
}
# 백테스트 전에 선언하는 것: 반대편에서 누가 왜 잃는가
MECHANISMS = {
    "root": "자산배분의 느린 재조정자와 손실회피 매도자가 추세 초입의 반대편에서 늦게 따라온다",
    "momentum_reversal": "급한 환매·강제청산 매도자가 즉시성의 대가를 단기 반전 매수자에게 낸다",
    "momentum_risk": "레버리지 제약 투자자가 고변동 자산에 웃돈을 내고 위험 대비 낮은 수익을 받는다",
    "momentum_volume": "거래 급증을 뒤쫓는 주목 매수자가 정보가 이미 반영된 가격을 산다",
    "all": "한 가지 신호만 보는 참여자가 신호가 엇갈릴 때 반대편에 선다",
    "kernel_ridge": "선형 모멘텀 규칙 추종자가 극단 구간의 비선형 되돌림에서 손실을 본다",
    "shallow_tree": "문턱 조건(급락·급등)에서 기계적으로 손절·추격하는 참여자가 잃는다",
    "regime_ridge": "국면이 바뀌어도 같은 규칙을 유지하는 위험목표·추세 자금이 전환기에 잃는다",
    "ridge": "느린 재조정자가 횡단면 상대강도의 반대편에 선다",
    "turnover": "매일 재조정하는 참여자가 잡음에 스프레드를 내며 느린 거래자에게 비용을 이전한다",
}
FEATURE_SETS = {"momentum": ("mom21", "mom63", "mom126"),
                "momentum_reversal": ("mom21", "mom63", "mom126", "rev5"),
                "momentum_risk": ("mom21", "mom63", "mom126", "vol63", "high126"),
                "momentum_volume": ("mom21", "mom63", "mom126", "volz"),
                "all": ("mom21", "mom63", "mom126", "rev5", "vol63", "high126", "volz")}


def forest_path() -> Path:
    return common.DATA / "research" / "knowledge_forest.json"


def result_path() -> Path:
    return common.DATA / "research" / "rd_agent_result.json"


class CorruptForest(RuntimeError):
    pass


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def load_forest(path: Path) -> dict:
    """없으면 빈 숲. 깨졌으면 멈춘다(덮어쓰지 않는다)."""
    if not path.exists():
        return {"version": 1, "cutoff": None, "nodes": []}
    try:
        f = json.loads(path.read_text(encoding="utf-8"))
        ids = set()
        for n in f["nodes"]:
            if not (n["mechanism"].strip() and n["arm"] in (*ARMS, "root") and isinstance(n["config"], dict)
                    and (n["parent"] is None or n["parent"] in ids)):
                raise ValueError("노드 형식")
            ids.add(n["id"])
        f["cutoff"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise CorruptForest(f"지식 숲이 깨졌습니다. 백업에서 복구하세요: {path} ({e})") from e
    return f


def declare(forest: dict, path: Path, parent, arm: str, mechanism: str, config: dict) -> dict:
    """백테스트 전에 가설을 저장한다. 메커니즘이 없으면 거부."""
    if not isinstance(mechanism, str) or not mechanism.strip():
        raise ValueError("반대편 메커니즘 선언 없이는 백테스트할 수 없습니다")
    node = {"id": f"N{len(forest['nodes']) + 1:04d}", "parent": parent, "arm": arm, "mechanism": mechanism,
            "config": dict(config), "declared_at": datetime.now().isoformat(timespec="seconds"),
            "result": None, "reward": None, "verdict": "PENDING"}
    forest["nodes"].append(node)
    _write_json(path, forest)
    return node


def ucb1(stats: dict[str, list[float]], available=ARMS) -> str:
    """stats: 팔 → 보상 목록. 안 써 본 팔 먼저, 그다음 평균 + sqrt(2 ln N / n)."""
    for a in available:
        if not stats.get(a):
            return a
    total = sum(len(stats[a]) for a in available)
    return max(available, key=lambda a: np.mean(stats[a]) + math.sqrt(2 * math.log(total) / len(stats[a])))


def cutoff_date(index: pd.DatetimeIndex) -> pd.Timestamp:
    """저장소 규약: 마지막 25% 는 봉인 홀드아웃. 반환일부터는 읽지 않는다."""
    return index[int(round(len(index) * (1 - HOLDOUT_FRAC)))]


def load_panel(cutoff: str | None = None, loader=cross_asset_data.load) -> tuple[dict, str]:
    bars = {s: loader(s) for s in UNIVERSE}
    cut = pd.Timestamp(cutoff) if cutoff else cutoff_date(bars["SPY"].index)
    cal = bars["SPY"].index[bars["SPY"].index < cut]
    panel = {f: pd.DataFrame({s: b.loc[b.index < cut, f] for s, b in bars.items()}).reindex(cal)
             for f in ("close", "volume")}
    bil = loader("BIL")["close"]
    panel["rf"] = bil[bil.index < cut].reindex(cal).ffill().pct_change(fill_method=None).fillna(0.0)
    return panel, str(cut.date())


def features(panel: dict, name: str) -> np.ndarray:
    C, V = panel["close"], panel["volume"]
    r = C.pct_change(fill_method=None)
    lv = np.log1p(V)
    make = {"mom21": lambda: C / C.shift(21) - 1, "mom63": lambda: C / C.shift(63) - 1,
            "mom126": lambda: C / C.shift(126) - 1, "rev5": lambda: -(C / C.shift(5) - 1),
            "vol63": lambda: -r.rolling(63).std(), "high126": lambda: C / C.rolling(126).max(),
            "volz": lambda: (lv - lv.rolling(63).mean()) / lv.rolling(63).std().replace(0, np.nan)}
    return np.stack([_xs_rank(make[k]().to_numpy()) for k in FEATURE_SETS[name]], axis=2)


def _ridge(X, y, lam: float = 10.0):
    A = np.column_stack([np.ones(len(X)), X])
    P = lam * np.eye(A.shape[1])
    P[0, 0] = 0.0
    b = np.linalg.solve(A.T @ A + P, A.T @ y)
    return lambda Z: b[0] + Z @ b[1:]


def _kernel_ridge(X, y, lam: float = 5.0, n_max: int = 700):
    idx = np.unique(np.linspace(0, len(X) - 1, min(n_max, len(X))).astype(int))
    S, ys = X[idx], y[idx]
    gamma = 2.0 / X.shape[1]

    def k(a, b):
        return np.exp(-gamma * np.maximum((a * a).sum(1)[:, None] + (b * b).sum(1)[None] - 2 * a @ b.T, 0))

    alpha = np.linalg.solve(k(S, S) + lam * np.eye(len(S)), ys - ys.mean())
    return lambda Z: ys.mean() + k(Z, S) @ alpha


def _tree(X, y, depth: int = 3, min_leaf: int = 200):
    best = None
    if depth and len(y) >= 2 * min_leaf:
        for j in range(X.shape[1]):
            for t in np.unique(np.quantile(X[:, j], (0.2, 0.4, 0.6, 0.8))):
                m = X[:, j] <= t
                n = int(m.sum())
                if min_leaf <= n <= len(y) - min_leaf:
                    gain = y[m].sum() ** 2 / n + y[~m].sum() ** 2 / (len(y) - n)
                    if best is None or gain > best[0]:
                        best = (gain, j, t, m)
    if best is None:
        v = float(y.mean())
        return lambda Z: np.full(len(Z), v)
    _, j, t, m = best
    left, right = _tree(X[m], y[m], depth - 1, min_leaf), _tree(X[~m], y[~m], depth - 1, min_leaf)

    def predict(Z):
        out, lm = np.empty(len(Z)), Z[:, j] <= t
        out[lm], out[~lm] = left(Z[lm]), right(Z[~lm])
        return out

    return predict


def scores(panel: dict, config: dict) -> np.ndarray:
    """워크포워드 점수 [T,N]. 결정일 k 의 모형은 라벨이 k-EMBARGO 까지 확정된 행(s+LAG+HORIZON)만 학습."""
    F = features(panel, config["features"])
    C = panel["close"]
    Y = _xs_rank((C.shift(-(LAG + HORIZON)) / C.shift(-LAG) - 1).to_numpy())
    T, N, _ = F.shape
    okx = np.isfinite(F).all(2)
    spy = C["SPY"]
    bull = (spy > spy.rolling(200, min_periods=100).mean()).to_numpy()
    fit = {"ridge": _ridge, "regime_ridge": _ridge, "kernel_ridge": _kernel_ridge, "shallow_tree": _tree}[config["model"]]
    out = np.full((T, N), np.nan)
    for k in range(EVAL_START - LAG - 1, T, REFIT):
        end = k - LAG - HORIZON - EMBARGO + 1          # s < end
        start = max(0, end - TRAIN_WINDOW)
        s, i = np.nonzero(okx[start:end] & np.isfinite(Y[start:end]))
        s = s + start
        if len(np.unique(s)) < MIN_TRAIN:
            continue
        stop = min(k + REFIT, T)
        block = np.arange(k, stop)
        groups = [(np.ones(len(s), bool), np.ones(len(block), bool))]
        if config["model"] == "regime_ridge" and min(bull[s].sum(), (~bull[s]).sum()) >= 500:
            groups = [(bull[s] == g, bull[block] == g) for g in (True, False)]
        for tr, days in groups:
            model = fit(F[s[tr], i[tr]], Y[s[tr], i[tr]])
            rows = block[days]
            a, b = np.nonzero(okx[rows])
            if len(a):
                out[rows[a], b] = model(F[rows[a], b])
    return out


def weights(score: np.ndarray, config: dict) -> np.ndarray:
    """상위 TOP_K 동일비중(롱 전용). 재조정 주기·부분 체결·무거래 구간 적용. W[i] 는 i 종가 결정."""
    T, N = score.shape
    W = np.zeros((T, N))
    cur = np.zeros(N)
    for i in range(T):
        ok = np.flatnonzero(np.isfinite(score[i]))
        if i % config["rebalance"] == 0 and len(ok) >= TOP_K:
            aim = np.zeros(N)
            aim[ok[np.argsort(-score[i, ok], kind="stable")[:TOP_K]]] = 1.0 / TOP_K
            step = config["trade_rate"] * (aim - cur) if cur.any() else aim - cur
            step[np.abs(step) < config["band"]] = 0.0
            cur = cur + step
            cur = cur / max(1.0, cur.sum())            # 레버리지 금지
        W[i] = cur
    return W


def backtest(panel: dict, config: dict) -> dict:
    """평가 행(EVAL_START~)의 비용 전 수익·회전율·순수익. 비투자분은 BIL."""
    W = weights(scores(panel, config), config)
    # 중간 결측은 직전 종가로 이어 공백 동안의 수익이 복귀일에 반영되게 한다
    R = np.nan_to_num(panel["close"].ffill().pct_change(fill_method=None).to_numpy())
    rf = panel["rf"].to_numpy()
    held = np.zeros_like(W)
    held[LAG + 1:] = W[:-(LAG + 1)]
    gross = (held * R).sum(1) + (1 - held.sum(1)) * rf
    # 비중 표류를 목표로 되돌리는 거래에도 비용을 물린다
    drifted = np.zeros_like(held)
    drifted[1:] = held[:-1] * (1 + R[:-1]) / (1 + gross[:-1])[:, None]
    turn = np.abs(held - drifted).sum(1)
    g, to = gross[EVAL_START:], turn[EVAL_START:].copy()
    to[0] = held[EVAL_START].sum()                     # 시작 시 진입 비용
    return {"gross": g, "turnover": to, "net": g - to * HARSH_ONE_WAY_BPS / 1e4}


def metrics(bt: dict, rf: np.ndarray) -> dict:
    ann = math.sqrt(252)
    net2 = bt["gross"] - 2 * bt["turnover"] * HARSH_ONE_WAY_BPS / 1e4
    return {"sharpe_excess_ann": vl.sharpe(bt["net"] - rf) * ann,
            "sharpe_2x_cost_ann": vl.sharpe(net2 - rf) * ann,
            "cagr": float(np.prod(1 + bt["net"]) ** (252 / len(bt["net"])) - 1),
            "turnover_per_year": float(bt["turnover"].mean() * 252)}


def crisis_table(net: pd.Series, spy: pd.Series) -> dict:
    def one(r):
        w = np.cumprod(1 + r.to_numpy())
        return {"return": float(w[-1] - 1), "mdd": float((1 - w / np.maximum(np.maximum.accumulate(w), 1)).max())}

    return {k: ({**one(net[a:b]), "spy": one(spy[a:b]), "days": len(net[a:b])} if len(net[a:b]) > 20 else None)
            for k, (a, b) in CRISES.items()}


def _next_config(forest: dict, arm: str):
    done = [n for n in forest["nodes"] if n["result"]]
    if not done:
        return None
    best = max(done, key=lambda n: n["result"]["sharpe_excess_ann"])
    used = [n["config"] for n in forest["nodes"]]
    for m in MUTATIONS[arm]:
        cfg = {**best["config"], **m}
        if cfg not in used:
            key = "turnover" if arm == "turnover" else next(iter(m.values()))
            return best, cfg, MECHANISMS[key]
    return None


def _score(node: dict, parent: dict | None) -> None:
    """보상은 부모 대비 개발구간 2배비용 Sharpe 개선, 판정은 1배비용 Sharpe 개선 여부."""
    m, base = node["result"], parent["result"] if parent else None
    if base:
        node["reward"] = 0.5 + 0.5 * math.tanh(m["sharpe_2x_cost_ann"] - base["sharpe_2x_cost_ann"])
    node["verdict"] = "IMPROVED_DEV" if not base or m["sharpe_excess_ann"] > base["sharpe_excess_ann"] else "NOT_IMPROVED"


def run_cycle(panel: dict, cutoff: str, trials: int = 12, max_seconds: float = 600, fpath: Path | None = None,
              rpath: Path | None = None) -> dict:
    t0 = time.monotonic()
    fpath, rpath = fpath or forest_path(), rpath or result_path()
    forest = load_forest(fpath)
    if forest["cutoff"] not in (None, cutoff):
        raise ValueError(f"홀드아웃 경계가 숲과 다릅니다: {forest['cutoff']} != {cutoff}")
    if panel["close"].index.max() >= pd.Timestamp(cutoff):
        raise ValueError("홀드아웃 구간 데이터가 들어왔습니다")
    forest["cutoff"] = cutoff
    idx = panel["close"].index[EVAL_START:]
    rf = panel["rf"].to_numpy()[EVAL_START:]
    cache, ran, longest = {}, 0, 0.0
    byid: dict = {}
    for n in forest["nodes"]:     # 계산이 고쳐졌으면 옛 지표·보상·판정으로 팔과 부모를 고르지 않는다(새 시행 아님)
        if n["result"]:
            cache[n["id"]] = backtest(panel, n["config"])
            n["result"] = metrics(cache[n["id"]], rf)
            byid[n["id"]] = n
            _score(n, byid.get(n["parent"]))
    if byid:
        _write_json(fpath, forest)
    while ran < trials and time.monotonic() - t0 + 1.5 * longest < max_seconds * 0.85:   # 15% 는 판정 몫
        done = [n for n in forest["nodes"] if n["result"]]
        if not done:
            parent, arm, cfg, mech = None, "root", dict(BASE_CONFIG), MECHANISMS["root"]
        else:
            avail = [a for a in ARMS if _next_config(forest, a)]
            if not avail:
                break
            arm = ucb1({a: [n["reward"] for n in done if n["arm"] == a] for a in ARMS}, avail)
            best, cfg, mech = _next_config(forest, arm)
            parent = best["id"]
        node = declare(forest, fpath, parent, arm, mech, cfg)
        experiments.log(f"rd_agent_quant:{node['id']}", 1, [], f"{arm} {json.dumps(cfg, sort_keys=True)}")
        t1 = time.monotonic()
        bt = backtest(panel, cfg)
        cache[node["id"]] = bt
        m = metrics(bt, rf)
        node["result"] = m
        _score(node, next((n for n in forest["nodes"] if n["id"] == parent), None))
        _write_json(fpath, forest)
        ran += 1
        longest = max(longest, time.monotonic() - t1)

    done = [n for n in forest["nodes"] if n["result"]]
    if not done:
        raise RuntimeError("완료된 시행이 없습니다")
    for n in done:                                     # 이전 주기 시행도 PBO·SPA·N_eff 에 넣는다(새 시행 아님)
        if n["id"] not in cache:
            cache[n["id"]] = backtest(panel, n["config"])
    best = max(done, key=lambda n: n["result"]["sharpe_excess_ann"])
    b = cache[best["id"]]
    matrix = np.column_stack([cache[n["id"]]["net"] for n in done])
    n_trials = max(int(experiments.summary()["tried"]), len(forest["nodes"]))
    spy = panel["close"]["SPY"].pct_change(fill_method=None).fillna(0.0)
    enough = matrix.shape[1] >= 2
    g = vl.gauntlet(b["net"], b["turnover"], matrix if enough else np.column_stack([matrix, rf]),
                    cost_bps=HARSH_ONE_WAY_BPS, n_trials=n_trials, gross_returns=b["gross"],
                    benchmark_returns={"SPY": spy.to_numpy()[EVAL_START:]}, risk_free_returns=rf, n_boot=1000)
    dsr_eff = vl.dsr_effective(b["net"] - rf, matrix - rf[:, None])
    crises = crisis_table(pd.Series(b["net"], idx), spy.iloc[EVAL_START:])
    checks = dict(g["checks"])
    if not enough:                                     # 시행 1개로는 PBO·SPA 가 뜻이 없다
        checks["pbo"] = checks["spa"] = {"value": None, "ok": False}
    checks["dsr_effective_n"] = {"value": dsr_eff, "ok": bool(enough and dsr_eff > 0.95)}
    checks["crisis_mdd"] = {"value": max((c["mdd"] for c in crises.values() if c), default=None),
                            "ok": all(c is not None and c["mdd"] < CRISIS_MDD_MAX for c in crises.values())}
    checks = {k: {**v, "ok": bool(v["ok"])} for k, v in checks.items()}
    dev_pass = all(v["ok"] for k, v in checks.items() if k != "holdout")
    flags = ["SURVIVORSHIP_BIAS: 지금 상장된 ETF 목록을 고른 것", "HOLDOUT_NOT_OPENED",
             "DEV_DATA_SEEN_BY_EARLIER_LABS", "EFFECTIVE_N_USES_THIS_ENGINE_TRIALS_ONLY"]
    out = {"ts": datetime.now().isoformat(timespec="seconds"),
           "verdict": "PASSED" if all(v["ok"] for v in checks.values()) else "REJECTED",
           "dev_gates_passed": dev_pass, "cutoff_exclusive": cutoff,
           "eval_window": [str(idx[0].date()), str(idx[-1].date()), len(idx)],
           "trials_this_run": ran, "trials_in_forest": len(forest["nodes"]), "n_trials_for_dsr": n_trials,
           "n_effective": vl.effective_trials(matrix - rf[:, None]), "best": best, "gates": checks, "crises": crises,
           "arm_pulls": {a: sum(n["arm"] == a for n in done) for a in ARMS}, "flags": flags,
           "runtime_seconds": round(time.monotonic() - t0, 1)}
    _write_json(rpath, out)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--trials", type=int, default=12)
    ap.add_argument("--max-seconds", type=float, default=600)
    a = ap.parse_args(argv)
    panel, cut = load_panel(load_forest(forest_path())["cutoff"])
    out = run_cycle(panel, cut, a.trials, a.max_seconds)
    print(json.dumps({k: out[k] for k in ("verdict", "dev_gates_passed", "trials_this_run", "n_trials_for_dsr",
                                          "n_effective", "eval_window", "gates", "arm_pulls", "runtime_seconds")}
                     | {"best": out["best"]["config"], "metrics": out["best"]["result"]}, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
