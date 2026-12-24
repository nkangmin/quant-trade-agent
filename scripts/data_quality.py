"""가격 이상 격리와 상장폐지 충격 스트레스. 원본은 고치지 않고 새 객체를 돌려준다.

판정은 각 행과 그 앞의 행만 쓴다(뒤 값이 앞 판정을 바꾸지 않는다).
"""
from __future__ import annotations

import math

import pandas as pd

# Shumway(1997): 성과 사유 상장폐지 수익률 누락분 NYSE/AMEX 약 -30%, Nasdaq 은 -55% (Shumway·Warther 1999)
SHUMWAY_SHOCK = -0.30


def quarantine(df: pd.DataFrame, *, price: str = "close", date: str = "date",
               max_jump: float = 0.5, stale_run: int | None = 5, confirm: int = 3):
    """(정상 행, 격리 행+reason). 입력 순서를 그대로 본다(정렬하지 않는다).

    reason: bad_date, non_positive(NaN·0·음수), duplicate_date, non_monotonic, extreme_jump, stale.
    - 급변: 마지막 정상가 대비 |수익률| > max_jump. 새 수준이 confirm 번 이어지면 그 번째부터 받아들인다(분할 등).
    - 정체: 같은 값이 stale_run 번째부터 격리. None 이면 끈다.
    """
    days = pd.to_datetime(df[date], errors="coerce")
    values = pd.to_numeric(df[price], errors="coerce")
    reasons: list[str] = []
    seen: set = set()
    latest = anchor = prev = None
    run = 0
    pending: list[float] = []
    for d, v in zip(days, values):
        reason = ""
        if pd.isna(d):
            reason = "bad_date"
        elif not (math.isfinite(v) and v > 0):
            reason = "non_positive"
        elif d in seen:
            reason = "duplicate_date"
        elif latest is not None and d < latest:
            reason = "non_monotonic"
        else:
            seen.add(d)
            latest = d
            same = run + 1 if v == prev else 1
            if anchor is not None and abs(v / anchor - 1) > max_jump:
                if pending and abs(v / pending[-1] - 1) > max_jump:
                    pending = []
                pending.append(v)
                if len(pending) < confirm:
                    reason = "extreme_jump"
            if not reason:
                if anchor is not None and abs(v / anchor - 1) > max_jump:   # 새 수준을 받아들일 때는 대기 중 같은 값도 센다
                    same = next((i for i, x in enumerate(reversed(pending)) if x != v), len(pending))
                run, prev = same, v   # 격리한 튀는 값은 정체 계수를 끊지 않는다
                pending = []
                anchor = v
                if stale_run is not None and run >= stale_run:
                    reason = "stale"
        reasons.append(reason)
    mask = pd.Series(reasons, index=df.index) == ""
    bad = df[~mask].copy()
    bad["reason"] = [r for r in reasons if r]
    return df[mask].copy(), bad


def delisting_stress(prices: pd.Series, shock: float = SHUMWAY_SHOCK, delisted_on=None) -> pd.Series:
    """delisted_on(없으면 마지막 날)까지 자르고 다음 영업일에 마지막 값*(1+shock) 를 붙인 새 계열."""
    if not -1.0 <= shock <= 0.0:
        raise ValueError("shock 은 -1 이상 0 이하")
    s = prices.dropna()
    if delisted_on is not None:
        s = s[s.index <= pd.Timestamp(delisted_on)]
    if s.empty:
        raise ValueError("상장폐지 전 가격 없음")
    if not s.index.is_monotonic_increasing or s.index.has_duplicates:
        raise ValueError("날짜가 중복되거나 비단조: quarantine 먼저")
    last = pd.Series([s.iloc[-1] * (1.0 + shock)], index=[s.index[-1] + pd.offsets.BDay(1)], name=s.name)
    return pd.concat([s, last])


def lake_report(root=None, gap_factor: float = 3.0) -> dict:
    """데이터 레이크 계열 점검(읽기 전용). {계열: 요약}. errors 가 비어 있지 않으면 쓰면 안 되는 계열이다.

    gaps 는 관측 간격이 중앙값의 gap_factor 배(최소 7일)를 넘는 횟수(경고일 뿐, 휴장·발표 중단도 걸린다).
    """
    try:
        from scripts import data_lake
    except ImportError:   # python scripts/data_quality.py 직접 실행
        import data_lake
    root = root or data_lake.lake_dir()
    out = {}
    for name in sorted(data_lake.manifest(root)):
        try:
            df = data_lake.load_series(name, root)   # sha256 확인 포함
        except (OSError, ValueError) as e:
            out[name] = {"rows": 0, "errors": [f"load: {type(e).__name__}"], "gaps": 0, "last": None}
            continue
        d, a = df["date"], df["available_at"]
        entry = data_lake.manifest(root)[name]
        bad = {
            "row_count": int(len(df) != entry.get("rows")),
            "missing": int(df[["date", "value", "available_at"]].isna().any(axis=1).sum()),
            "duplicate_date": int(d.duplicated().sum()),
            "non_monotonic": int((d.diff() < pd.Timedelta(0)).sum()),
            "available_before_date": int((a <= d).sum()),
        }
        step = d.diff().dt.days
        out[name] = {"rows": len(df), "errors": [f"{k}={v}" for k, v in bad.items() if v],
                     "gaps": int((step > max(gap_factor * step.median(), 7)).sum()) if len(df) > 2 else 0,
                     "last": None if df.empty else str(d.max().date())}
    return out


def main(argv=None) -> int:
    report = lake_report()
    if not report:
        print("레이크 계열이 없습니다")
        return 1
    for name, r in report.items():
        if r["errors"] or r["gaps"]:
            print(f"{name}: rows={r['rows']} last={r['last']} gaps={r['gaps']} {' '.join(r['errors'])}")
    failed = sum(bool(r["errors"]) for r in report.values())
    print(f"계열 {len(report)}개, 오류 {failed}개")
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
