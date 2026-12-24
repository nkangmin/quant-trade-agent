"""Yahoo 근월 연결 선물의 롤 점프 검출. 신호·변동성 추정용 수익률 뷰만 만든다.

가격·장부·체결·손익에는 쓰지 않는다. 날짜 t 의 값은 t 까지의 자료만 쓴다(z 의 중앙값·MAD 는 t 직전까지).
표시 조건: 예정 롤 구간 AND |ETF 대용 수익률과의 차의 robust z| > z_thresh AND |차 - 중앙값| > min_gap.
대용 수익률이 없는 날은 대조할 수 없으므로 표시하지 않고 원값을 둔다.

  python scripts/quant_core/futures_hygiene.py      # 저장된 실자료의 표시 건수
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

PROXY = {"ES": "SPY", "NQ": "QQQ", "YM": "DIA", "RTY": "IWM", "GC": "GLD", "CL": "USO", "ZB": "TLT", "ZN": "IEF"}


def roll_window(root: str, dates) -> np.ndarray:
    """달력만으로 정한 예정 롤 구간(근사). Yahoo 가 실제로 갈아타는 날은 공개돼 있지 않아 넉넉히 잡는다."""
    d = pd.DatetimeIndex(dates)
    m, day = d.month.to_numpy(), d.day.to_numpy()
    if root in ("ES", "NQ", "YM", "RTY"):          # 3·6·9·12월 셋째 금요일 -11일 ~ +3일
        first = d.to_period("M").to_timestamp()
        third = 1 + (4 - first.day_of_week.to_numpy()) % 7 + 14
        return np.isin(m, (3, 6, 9, 12)) & (day >= third - 11) & (day <= third + 3)
    if root in ("ZB", "ZN"):                       # 첫 인도통지일 전후(2·5·8·11월 말 ~ 인도월 초)
        return (np.isin(m, (2, 5, 8, 11)) & (day >= 20)) | (np.isin(m, (3, 6, 9, 12)) & (day <= 5))
    if root == "CL":                               # 매월 만기(25일 3영업일 전) 부근
        return (day >= 15) & (day <= 26)
    if root == "GC":                               # 월말·월초
        return (day >= 22) | (day <= 3)
    raise ValueError(f"지원하지 않는 선물: {root}")


def clean_returns(root: str, fut_close: pd.Series, proxy_close: pd.Series, window: int = 60,
                  min_periods: int = 40, z_thresh: float = 5.0, min_gap: float = 0.003) -> pd.DataFrame:
    """열: raw, proxy, residual, z, in_roll_window, flagged, clean. clean 은 표시된 날만 대용 수익률로 바꾼다."""
    fut = fut_close.astype(float)
    if not (fut.index.is_monotonic_increasing and fut.index.is_unique and proxy_close.index.is_unique):
        raise ValueError("날짜는 중복 없이 오름차순이어야 한다")
    px = proxy_close.astype(float).reindex(fut.index)          # 같은 날짜만. 앞뒤 값으로 채우지 않는다
    raw = fut / fut.shift(1) - 1.0
    proxy = px / px.shift(1) - 1.0
    raw, proxy = raw.where(np.isfinite(raw)), proxy.where(np.isfinite(proxy))   # 가격 0 → inf 방지
    resid = raw - proxy
    past = resid.to_numpy()
    med, mad = np.full(len(past), np.nan), np.full(len(past), np.nan)
    for i in range(len(past)):
        w = past[max(0, i - window):i]                         # 오늘은 제외
        w = w[np.isfinite(w)]
        if len(w) >= min_periods:
            med[i] = np.median(w)
            mad[i] = 1.4826 * np.median(np.abs(w - med[i]))
    dev = past - med
    with np.errstate(divide="ignore", invalid="ignore"):
        z = np.where(mad > 0, dev / mad, np.nan)
    in_roll = roll_window(root, fut.index)
    # MAD 가 0 이면 z 를 정할 수 없으므로 min_gap 만으로 판정한다
    extreme = (np.abs(z) > z_thresh) | (mad == 0)
    flagged = in_roll & extreme & (np.abs(dev) > min_gap)
    clean = np.where(flagged, proxy.to_numpy(), raw.to_numpy())
    return pd.DataFrame({"raw": raw, "proxy": proxy, "residual": resid, "z": z,
                         "in_roll_window": in_roll, "flagged": flagged, "clean": clean}, index=fut.index)


def discrepancy_report(view: pd.DataFrame, z_thresh: float = 5.0) -> dict:
    """원자료와 정리본의 차이. outliers_outside_window 는 바꾸지 않은 이상치 수(점검용)."""
    f = view[view["flagged"]]
    v = view.dropna(subset=["raw", "clean"])
    return {"rows": len(view),
            "flagged": len(f),
            "outliers_outside_window": int(((view["z"].abs() > z_thresh) & ~view["in_roll_window"]).sum()),
            "unchecked": int((view["raw"].notna() & view["proxy"].isna()).sum()),
            "cum_return_raw": float(np.prod(1 + v["raw"]) - 1),
            "cum_return_clean": float(np.prod(1 + v["clean"]) - 1),
            "vol_raw": float(v["raw"].std() * np.sqrt(252)),
            "vol_clean": float(v["clean"].std() * np.sqrt(252)),
            "events": [{"date": str(t.date()), "raw": float(r.raw), "proxy": float(r.proxy), "z": float(r.z)}
                       for t, r in f.iterrows()]}


def run_stored(loader=None) -> dict:
    """저장된 일봉으로 8개 선물을 점검한다. 파일이 없는 선물은 {'error': ...}."""
    if loader is None:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from cross_asset_data import load as loader
    out = {}
    for root, etf in PROXY.items():
        try:
            fut = loader(root, "cme_futures")["close"].dropna().sort_index()
            px = loader(etf, "cross_asset")["close"].dropna().sort_index()
        except FileNotFoundError as e:
            out[root] = {"error": type(e).__name__}
            continue
        out[root] = discrepancy_report(clean_returns(root, fut, px))
    return out


if __name__ == "__main__":
    for root, rep in run_stored().items():
        print(root, {k: (round(v, 4) if isinstance(v, float) else v) for k, v in rep.items() if k != "events"})
