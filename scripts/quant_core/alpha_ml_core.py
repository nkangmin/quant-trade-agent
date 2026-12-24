"""알파 ML 코어: 삼중장벽 라벨, 고유도 가중, 잔차화, 앙상블 랭커, 워크포워드. numpy/pandas 만, 인과적."""
from __future__ import annotations

import numpy as np
import pandas as pd


# ---------------------------------------------------------------- 라벨·표본
def triple_barrier(close, horizon: int, up: float = 2.0, dn: float = 2.0, vol_span: int = 20) -> dict:
    """t 진입 삼중장벽(종가 기준). 장벽 = 배수 x t 까지의 EWMA 일변동성.

    label +1/-1(장벽), 0(만기), NaN(미확정). t1 = 확정 시점 인덱스(-1 미확정), ret = 확정 수익률.
    """
    if horizon < 1:
        raise ValueError("horizon must be >= 1")
    c = np.asarray(close, float)
    c = np.where(np.isfinite(c) & (c > 0), c, np.nan)
    one = c.ndim == 1
    C = c[:, None] if one else c
    T, N = C.shape
    df = pd.DataFrame(C)
    vol = df.pct_change(fill_method=None).ewm(span=vol_span, min_periods=vol_span).std().to_numpy()
    path = np.full((horizon, T, N), np.nan)
    for h in range(1, min(horizon, T - 1) + 1):
        path[h - 1, :-h] = C[h:] / C[:-h] - 1
    u, d = path >= up * vol, path <= -dn * vol
    hit = u | d
    anyhit = hit.any(0)
    first = np.where(anyhit, hit.argmax(0), horizon - 1)
    t1 = np.arange(T)[:, None] + first + 1
    done = (anyhit | (t1 < T)) & np.isfinite(vol)
    ret = np.take_along_axis(path, first[None], 0)[0]
    done &= np.isfinite(ret)
    # 확정 전 구간에 결측 가격이 있으면 장벽 접촉 여부를 모르므로 미확정
    done &= ~(np.isnan(path) & (np.arange(horizon)[:, None, None] <= first)).any(0)
    isu = np.take_along_axis(u, first[None], 0)[0]
    label = np.where(anyhit, np.where(isu, 1.0, -1.0), 0.0)
    out = {"label": np.where(done, label, np.nan), "t1": np.where(done, t1, -1), "ret": np.where(done, ret, np.nan)}
    return {k: v[:, 0] for k, v in out.items()} if one else out


def _events(t0, t1):
    a, b = np.asarray(t0, float), np.asarray(t1, float)
    if a.shape != b.shape or not (np.isfinite(a).all() and np.isfinite(b).all()) or (a < 0).any() or (b <= a).any():
        raise ValueError("t0, t1 must be finite, same length, 0 <= t0 and t1 > t0")
    return a.astype(int), b.astype(int)


def uniqueness_weights(t0, t1) -> np.ndarray:
    """한 종목 사건의 평균 고유도. 사건 i 는 수익 구간 (t0, t1] 을 차지한다(t1 > t0)."""
    t0, t1 = _events(t0, t1)
    if t0.size == 0:
        return np.zeros(0)
    diff = np.zeros(t1.max() + 2)
    np.add.at(diff, t0 + 1, 1)
    np.add.at(diff, t1 + 1, -1)
    conc = np.cumsum(diff)
    inv = np.concatenate([[0.0], np.cumsum(np.where(conc > 0.5, 1.0 / np.maximum(conc, 1), 0.0))])
    return (inv[t1 + 1] - inv[t0 + 1]) / (t1 - t0)


def sequential_bootstrap(t0, t1, size: int | None = None, seed: int = 0) -> np.ndarray:
    """이미 뽑힌 표본과 덜 겹치는 사건일수록 높은 확률로 뽑는다(AFML 4장). 반환: 사건 인덱스."""
    t0, t1 = _events(t0, t1)
    n = len(t0)
    if n == 0:
        return np.zeros(0, int)
    bars = np.arange(t1.max() + 1)[:, None]
    ind = ((bars > t0) & (bars <= t1)).astype(float)
    length = ind.sum(0)
    conc = np.zeros(len(bars))
    rng = np.random.default_rng(seed)
    out = np.empty(n if size is None else size, int)
    for k in range(len(out)):
        u = (ind / (conc[:, None] + 1)).sum(0) / length
        out[k] = rng.choice(n, p=u / u.sum())
        conc += ind[:, out[k]]
    return out


# ---------------------------------------------------------------- 잔차·모멘텀
def _zrow(v: np.ndarray, m: np.ndarray) -> np.ndarray:
    z = v[m] - v[m].mean()
    s = z.std()
    return z / s if s > 1e-12 else z * 0


def residualize(returns, market, sector=None, size=None, window: int = 60, ridge: float = 1.0) -> dict:
    """날짜별 단면 릿지로 베타·섹터·규모·변동성 노출을 제거. 노출은 모두 t-1 까지의 값.

    returns[T,N], market[T], sector[N] 코드, size[T,N] (예: log 시총). 반환 resid, beta, vol [T,N].
    """
    if window < 2:
        raise ValueError("window must be >= 2")
    R = pd.DataFrame(np.asarray(returns, float))
    m = pd.Series(np.asarray(market, float))
    roll = dict(window=window, min_periods=window)
    mm = m.rolling(**roll).mean()
    var = (m * m).rolling(**roll).mean() - mm ** 2
    cov = R.mul(m, axis=0).rolling(**roll).mean() - R.rolling(**roll).mean().mul(mm, axis=0)
    beta = cov.div(var.where(var > 1e-16), axis=0).shift(1).to_numpy()
    vol = R.rolling(**roll).std().shift(1).to_numpy()
    Y = R.to_numpy()
    T, N = Y.shape
    cols = [beta, vol]
    if size is not None:
        cols.append(pd.DataFrame(np.asarray(size, float)).shift(1).to_numpy())
    dummies = np.zeros((N, 0))
    if sector is not None:
        _, code = np.unique(np.asarray(sector), return_inverse=True)
        dummies = np.eye(code.max() + 1)[code]
    resid = np.full((T, N), np.nan)
    for t in range(T):
        ok = np.isfinite(Y[t])
        for c in cols:
            ok &= np.isfinite(c[t])
        if ok.sum() < len(cols) + dummies.shape[1] + 2:
            continue
        X = np.column_stack([np.ones(ok.sum())] + [_zrow(c[t], ok) for c in cols] + [dummies[ok]])
        pen = np.full(X.shape[1], ridge + 1e-10)
        pen[0] = 0
        resid[t, ok] = Y[t, ok] - X @ np.linalg.solve(X.T @ X + np.diag(pen), X.T @ Y[t, ok])
    return {"resid": resid, "beta": beta, "vol": vol}


def residual_momentum(returns, factors, reg_window: int = 756, lookback: int = 252, skip: int = 21,
                      ridge: float = 1e-8) -> np.ndarray:
    """Blitz-Huij-Martens(2011): 직전 reg_window 요인회귀 잔차의 [t-lookback+1, t-skip] 합 / 표준편차.

    창에 결측이 있는 종목은 NaN. factors[T] 또는 [T,F] (시장, 규모, 가치 ...).
    """
    R = np.asarray(returns, float)
    F = np.asarray(factors, float)
    F = F[:, None] if F.ndim == 1 else F
    T, N = R.shape
    if not (0 <= skip and lookback - skip >= 2 and lookback <= reg_window and reg_window > F.shape[1] + 1):
        raise ValueError("need 0 <= skip <= lookback-2, lookback <= reg_window, reg_window > factors+1")
    if len(F) != T:
        raise ValueError("factors length != returns length")
    out = np.full((T, N), np.nan)
    for t in range(reg_window - 1, T):
        w = slice(t - reg_window + 1, t + 1)
        X = np.column_stack([np.ones(reg_window), F[w]])
        ok = np.isfinite(R[w]).all(0)
        if not ok.any() or not np.isfinite(X).all():
            continue
        pen = np.eye(X.shape[1]) * ridge
        pen[0, 0] = 0
        Y = R[w][:, ok]
        e = (Y - X @ np.linalg.solve(X.T @ X + pen, X.T @ Y))[reg_window - lookback:reg_window - skip]
        sd = e.std(0, ddof=1)
        out[t, ok] = np.where(sd > 1e-12, e.sum(0) / np.where(sd > 1e-12, sd, 1), np.nan)
    return out


def overnight_intraday(open_, close, window: int = 21) -> dict:
    """야간(전일 종가->시가)·장중(시가->종가) 분해와 창 누적 로그수익. t 값은 t 종가에 확정."""
    o = np.asarray(open_, float)
    c = np.asarray(close, float)
    o, c = np.where(o > 0, o, np.nan), np.where(c > 0, c, np.nan)   # 0 이하 가격은 결측
    prev = np.full_like(c, np.nan)
    prev[1:] = c[:-1]
    on, intra = o / prev - 1, c / o - 1
    cum = lambda v: pd.DataFrame(np.log1p(v)).rolling(window, min_periods=window).sum().to_numpy().reshape(v.shape)
    return {"overnight": on, "intraday": intra, "overnight_cum": cum(on), "intraday_cum": cum(intra)}


# ---------------------------------------------------------------- 모형 (입력 X 에는 절편 없음)
def _design(X):
    return np.column_stack([np.ones(len(X)), X])


def _wls(A, y, w, l2):
    pen = np.eye(A.shape[1]) * (l2 + 1e-10)
    pen[0, 0] = 0
    Aw = A * w[:, None]
    return np.linalg.solve(Aw.T @ A / w.sum() + pen, Aw.T @ y / w.sum())


def fit_ridge(X, y, w, l2: float = 1e-3):
    return _wls(_design(X), y, w, l2)


def fit_huber(X, y, w, l2: float = 1e-3, k: float = 1.345, iters: int = 20):
    A = _design(X)
    b = _wls(A, y, w, l2)
    for _ in range(iters):
        r = y - A @ b
        scale = max(np.median(np.abs(r - np.median(r))) / 0.6745, 1e-12)
        new = _wls(A, y, w * np.minimum(1.0, k * scale / np.maximum(np.abs(r), 1e-12)), l2)
        done = np.max(np.abs(new - b)) < 1e-9
        b = new
        if done:
            break
    return b


def fit_elasticnet(X, y, w, lam: float = 1e-3, l1_ratio: float = 0.5, iters: int = 500):
    """0.5*가중MSE + lam*(l1_ratio*|b|1 + (1-l1_ratio)/2*|b|^2), FISTA. 절편은 벌점 없음."""
    ws = w / w.sum()
    xm, ym = ws @ X, ws @ y
    Xc = X - xm
    G = (Xc * ws[:, None]).T @ Xc + lam * (1 - l1_ratio) * np.eye(X.shape[1])
    g = (Xc * ws[:, None]).T @ (y - ym)
    L = max(np.linalg.eigvalsh(G)[-1], 1e-12)
    b = z = np.zeros(X.shape[1])
    s = 1.0
    for _ in range(iters):
        v = z - (G @ z - g) / L
        new = np.sign(v) * np.maximum(np.abs(v) - lam * l1_ratio / L, 0)
        s2 = (1 + np.sqrt(1 + 4 * s * s)) / 2
        z = new + (s - 1) / s2 * (new - b)
        done = np.max(np.abs(new - b)) < 1e-10
        b, s = new, s2
        if done:
            break
    return np.concatenate([[ym - xm @ b], b])


def _sigmoid(v):
    return 1 / (1 + np.exp(-np.clip(v, -30, 30)))


def fit_logistic(X, y, w, l2: float = 1e-2, iters: int = 25):
    A = _design(X)
    pen = np.eye(A.shape[1]) * l2
    pen[0, 0] = 1e-10
    b = np.zeros(A.shape[1])
    ws = w / w.sum()
    for _ in range(iters):
        p = _sigmoid(A @ b)
        H = (A * (ws * np.maximum(p * (1 - p), 1e-6))[:, None]).T @ A + pen
        step = np.linalg.solve(H, A.T @ (ws * (p - y)) + pen @ b)
        b = b - step
        if np.max(np.abs(step)) < 1e-8:
            break
    return b


def purged_kfold(times, horizon: int, n_splits: int = 5, embargo: int = 0):
    """시간 블록 K-fold. 라벨 [s, s+horizon] 이 시험 구간과 겹치면 제거(purge), 그 뒤 embargo 일도 제거."""
    times = np.asarray(times, int)
    for block in np.array_split(np.unique(times), n_splits):
        if not block.size:
            continue
        a, b = block[0], block[-1]
        test = (times >= a) & (times <= b)
        train = (times + horizon < a) | (times > b + horizon + embargo)
        yield np.flatnonzero(train), np.flatnonzero(test)


class EnsembleRanker:
    """ridge+huber+elasticnet 평균 점수 x 로지스틱 메타라벨 확률.

    메타라벨은 purged K-fold 의 표본외 점수로만 학습한다(1 = 방향 적중). y 는 0 중심 가정.
    """
    BASE = (fit_ridge, fit_huber, fit_elasticnet)

    def __init__(self, n_splits: int = 5, embargo: int = 5):
        self.n_splits, self.embargo = n_splits, embargo

    def fit(self, X, y, times, horizon: int, sample_weight=None):
        X, y = np.asarray(X, float), np.asarray(y, float)
        w = np.ones(len(y)) if sample_weight is None else np.asarray(sample_weight, float)
        if not (np.isfinite(X).all() and np.isfinite(y).all() and np.isfinite(w).all() and (w >= 0).all() and w.sum() > 0):
            raise ValueError("X, y, sample_weight must be finite (weights >= 0, sum > 0)")
        oof = np.full((len(y), len(self.BASE)), np.nan)
        for tr, te in purged_kfold(times, horizon, self.n_splits, self.embargo):
            if len(tr) <= X.shape[1] + 1:
                continue
            for j, f in enumerate(self.BASE):
                oof[te, j] = _design(X[te]) @ f(X[tr], y[tr], w[tr])
        self.coef_ = np.array([f(X, y, w) for f in self.BASE])
        ok = np.isfinite(oof).all(1)
        self.meta_ = None
        if ok.sum() > X.shape[1] + 10:
            side = np.sign(oof[ok].mean(1))
            hit = (side * y[ok] > 0).astype(float)
            self.meta_ = fit_logistic(np.column_stack([X[ok], np.abs(oof[ok])]), hit, w[ok])
        return self

    def predict(self, X) -> np.ndarray:
        X = np.asarray(X, float)
        base = _design(X) @ self.coef_.T
        score = base.mean(1)
        if self.meta_ is None:
            return score
        return score * _sigmoid(_design(np.column_stack([X, np.abs(base)])) @ self.meta_)


def _xs_rank(a: np.ndarray) -> np.ndarray:
    """날짜별 단면 백분위 순위 - 평균(0 중심). a[T,N]."""
    r = pd.DataFrame(a).rank(axis=1, pct=True)
    return r.sub(r.mean(axis=1), axis=0).to_numpy()


def walk_forward_scores(features, fwd_returns, horizon: int, min_train: int = 252, train_window: int | None = 756,
                        refit: int = 21, n_splits: int = 5, embargo: int = 5, delay: int = 0) -> np.ndarray:
    """표본외 점수 [T,N]. features[t] 는 t 까지 정보, fwd_returns[s] 는 s+delay+horizon 에 확정.

    블록 [k, k+refit) 모형은 s+horizon+delay < k 인 라벨만 학습한다. 진입을 하루 늦추면 delay=1.
    특징·라벨은 날짜별 단면 순위. 특징 결측 종목은 NaN.
    """
    F = np.asarray(features, float)
    T, N, K = F.shape
    Z = np.stack([_xs_rank(F[:, :, k]) for k in range(K)], axis=2)
    Y = _xs_rank(np.asarray(fwd_returns, float))
    okx = np.isfinite(Z).all(2)
    oky = okx & np.isfinite(Y)
    span = horizon + delay
    out = np.full((T, N), np.nan)
    for k in range(min_train + span, T, refit):
        end = k - span                                   # s < end  <=>  s+span < k
        start = 0 if train_window is None else max(0, end - train_window)
        s, i = np.nonzero(oky[start:end])
        if len(np.unique(s)) < min_train:
            continue
        s = s + start
        days = np.arange(start, end)
        u = uniqueness_weights(days, days + horizon)
        model = EnsembleRanker(n_splits, embargo).fit(Z[s, i], Y[s, i], s, span, u[s - start])
        stop = min(k + refit, T)
        mask = okx[k:stop]
        block = np.full(mask.shape, np.nan)
        if mask.any():
            block[mask] = model.predict(Z[k:stop][mask])
        out[k:stop] = block
    return out
