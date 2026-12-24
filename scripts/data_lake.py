"""시점 기준(point-in-time) 데이터 레이크: FRED, Kenneth French 팩터, CFTC COT.

모든 행에는 available_at(그날부터 써도 되는 첫 영업일)이 있고 as_of(t) 는 available_at <= t 인 행만 준다.
지연은 일부러 늦게 잡았다(늦는 것은 안전, 이른 것은 미래 누설). FRED·French 는 현재 빈티지를 받으므로
revision_bias=True 인 계열은 '개정 편향 있음'(당시에 보이던 값이 아닐 수 있다).
저장: market_data/lake/<계열>.<sha>.csv + manifest.json (원자적 쓰기, sha256 검증).
"""
from __future__ import annotations

import fcntl
import hashlib
import io
import json
import math
import os
import sys
import uuid
import zipfile
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import pandas as pd
from pandas.tseries.holiday import GoodFriday, USFederalHolidayCalendar

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import free_data  # noqa: E402
from safety import NYSE_HOLIDAYS  # noqa: E402

FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}"
FRENCH_URL = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/{name}_CSV.zip"
# 선물 단독(legacy futures only) 공개 데이터셋
COT_URL = ("https://publicreporting.cftc.gov/resource/6dca-aqww.csv?cftc_contract_market_code={code}"
           "&$order=report_date_as_yyyy_mm_dd&$limit=50000")

# 계열별 지연: (단위, n, 개정 가능, 연방기관 발표(셧다운 영향)). bday=영업일, cal=달력일(관측일 기준)
FRED_LAGS = {
    "DGS10": ("bday", 2, False, False), "DGS2": ("bday", 2, False, False),
    "DTB3": ("bday", 2, False, False), "DFF": ("bday", 2, False, False),
    "T10Y2Y": ("bday", 2, False, False), "VIXCLS": ("bday", 2, False, False),
    "BAMLH0A0HYM2": ("bday", 2, False, False),
    "ICSA": ("cal", 6, True, True), "NFCI": ("cal", 6, True, False),
    "UNRATE": ("cal", 45, True, True), "PAYEMS": ("cal", 45, True, True),
    "CPIAUCSL": ("cal", 50, True, True), "INDPRO": ("cal", 50, True, False),
    "M2SL": ("cal", 60, True, False), "GDPC1": ("cal", 125, True, True),
}
FRENCH_SETS = {
    "ff3": "F-F_Research_Data_Factors_daily",
    "ff5": "F-F_Research_Data_5_Factors_2x3_daily",
    "mom": "F-F_Momentum_Factor_daily",
}
FRENCH_LAG_DAYS = 60  # 월 1회 갱신, 1~2개월 뒤 공개
COT_MARKETS = {"ES": "13874A", "NQ": "209742", "GC": "088691", "CL": "067651", "ZN": "043602"}
COT_FIELDS = {
    "open_interest": "open_interest_all",
    "noncomm_long": "noncomm_positions_long_all", "noncomm_short": "noncomm_positions_short_all",
    "comm_long": "comm_positions_long_all", "comm_short": "comm_positions_short_all",
}
# 2023년 ION 사이버 사고 (CFTC 8662-23: 밀린 보고는 3월 중순까지). 따라잡은 날은 늦게 잡는다. FRED 와 무관
COT_ONLY_DELAYS = ((date(2023, 1, 31), date(2023, 3, 7), date(2023, 3, 24)),)
# 셧다운으로 발표가 밀린 기간: (시작, 끝, 따라잡은 날). 보수적 근사치
SHUTDOWNS = (
    (date(2013, 10, 1), date(2013, 10, 22), date(2013, 11, 8)),
    (date(2018, 12, 24), date(2019, 2, 26), date(2019, 3, 11)),
    (date(2025, 9, 30), date(2025, 12, 23), date(2026, 1, 26)),
)
SPECIAL_CLOSURES = {date(2018, 12, 5), date(2025, 1, 9)}


def lake_dir() -> Path:
    """실제 저장소에서는 대용량 시장자료 폴더. DATA 를 바꾼 경우(테스트)는 그 아래."""
    if common.DATA == common.ROOT / "data":
        return common.ROOT / "market_data" / "lake"
    return common.DATA / "lake"


def get(url: str) -> bytes:
    import requests
    # FRED 는 사용자 정의 User-Agent 요청에 응답하지 않는 것으로 보여 requests 기본값(정직한 식별)을 쓴다
    r = requests.get(url, timeout=60, headers=None if "stlouisfed.org" in url else free_data.AGENT)
    r.raise_for_status()
    return r.content


def _day(x) -> date:
    return date.fromisoformat(str(x)[:10])


# ---------- 발표 지연 ----------
@lru_cache(maxsize=None)
def _holidays(year: int) -> frozenset:
    """연방 휴일 + 성금요일 + NYSE 휴장일. 휴일이 많을수록 늦어지므로 안전한 쪽."""
    a, b = f"{year}-01-01", f"{year}-12-31"
    days = {d.date() for d in USFederalHolidayCalendar().holidays(a, b)}
    days |= {d.date() for d in GoodFriday.dates(a, b)}
    days |= {_day(d) for d in NYSE_HOLIDAYS.get(year, ())}
    return frozenset(days | {d for d in SPECIAL_CLOSURES if d.year == year})


def is_business_day(d: date) -> bool:
    return d.weekday() < 5 and d not in _holidays(d.year)


def _roll(d: date) -> date:
    while not is_business_day(d):
        d += timedelta(1)
    return d


def add_business_days(d: date, n: int) -> date:
    for _ in range(n):
        d = _roll(d + timedelta(1))
    return d


def _after_shutdown(release: date) -> date:
    for start, end, caught_up in SHUTDOWNS:
        # 따라잡기 직후 밀린 발표(GDP 등)까지 30일 더 늦춘다: 늦는 쪽이 안전하다
        cap = caught_up + timedelta(60)   # 상한을 두어 관측일 순서와 공개일 순서가 뒤집히지 않게 한다
        if start <= release <= cap:
            return _roll(max(caught_up, min(release + timedelta(30), cap)))
    return release


def fred_available_at(sid: str, obs) -> date:
    unit, n, _, federal = FRED_LAGS[sid]  # 표에 없는 계열은 KeyError: 지연을 추측하지 않는다
    d = _day(obs)
    out = add_business_days(d, n) if unit == "bday" else _roll(d + timedelta(n))
    return _after_shutdown(out) if federal else out


def french_available_at(obs) -> date:
    return _roll(_day(obs) + timedelta(FRENCH_LAG_DAYS))


def cot_available_at(report) -> date:
    """화요일 기준 → 금요일 공개 → 다음 거래일. 그 주에 휴일이 있으면 공개가 하루 밀린다."""
    d = _day(report)
    # 2000년 주간 공개 전 (CFTC "About the COT Reports"): ~1989 다음 달 11·12일, 1990~ 6영업일,
    # 1992~ 3영업일이지만 2000년까지는 격주 공개라, 호수의 주간 행은 1주 더 늦춘다(2000년 전환월 미확인).
    # 1992년 전환일도 미확인이라 그해는 6영업일. 모두 다음 거래일 사용.
    if d.year < 1990:
        return add_business_days(_roll((d.replace(day=28) + timedelta(4)).replace(day=12)), 1)
    if d.year <= 2000:
        if d.year < 1992:
            return add_business_days(d, 6 + 1)
        return add_business_days(d + timedelta(7), (6 if d.year == 1992 else 3) + 1)
    monday = d - timedelta(d.weekday())
    friday = monday + timedelta(4)
    out = add_business_days(friday, 1)
    if any(not is_business_day(monday + timedelta(i)) for i in range(5)):
        out = add_business_days(out, 1)
    for start, end, caught_up in SHUTDOWNS + COT_ONLY_DELAYS:
        if start <= d <= end:
            return max(out, add_business_days(caught_up, 1))   # 평소처럼 공개 다음 거래일
    return out


# ---------- 파서 ----------
def _num(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def parse_fred(raw: bytes, sid: str) -> list[tuple[str, float]]:
    lines = raw.decode("utf-8-sig").strip().splitlines()
    head = lines[0].split(",") if lines else []
    if len(head) != 2 or head[0] not in ("observation_date", "DATE") or head[1] != sid:
        raise ValueError(f"FRED 형식이 아님: {sid}")
    out = []
    for line in lines[1:]:
        d, _, v = line.partition(",")
        if (x := _num(v)) is not None:  # 결측은 "." 또는 빈 칸
            out.append((_day(d).isoformat(), x))
    return out


def parse_french(raw: bytes) -> dict[str, list[tuple[str, float]]]:
    """일간 zip → {열: [(날짜, 소수 수익률)]}. 첫 데이터 블록만 읽는다."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        text = z.read(z.namelist()[0]).decode("latin-1")
    cols, out, header = [], {}, []
    for line in text.splitlines():
        cells = [c.strip() for c in line.split(",")]
        if len(cells[0]) == 8 and cells[0].isdigit():
            if not cols:
                cols = header
                out = {c: [] for c in cols}
            if len(cells) != len(cols) + 1:
                raise ValueError("French 열 수 불일치")
            d = datetime.strptime(cells[0], "%Y%m%d").date().isoformat()
            for c, v in zip(cols, cells[1:]):
                x = _num(v)
                if x is not None and x > -99:  # -99.99 / -999 = 결측
                    out[c].append((d, x / 100.0))
        elif cols:
            break
        elif len(cells) > 1 and not cells[0]:
            header = cells[1:]
    if not out:
        raise ValueError("French 데이터 없음")
    return out


def parse_cot(raw: bytes) -> dict[str, list[tuple[str, float]]]:
    df = pd.read_csv(io.BytesIO(raw), dtype=str)
    need = ["report_date_as_yyyy_mm_dd", *COT_FIELDS.values()]
    if any(c not in df.columns for c in need) or df.empty:
        raise ValueError("COT 형식이 아님")
    out = {k: [] for k in COT_FIELDS}
    for row in df[need].to_dict("records"):
        d = _day(row["report_date_as_yyyy_mm_dd"]).isoformat()
        for k, c in COT_FIELDS.items():
            if (x := _num(row[c])) is not None:
                out[k].append((d, x))
    return out


# ---------- 저장·조회 ----------
def _atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "xb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def manifest(root: Path | None = None) -> dict:
    p = (root or lake_dir()) / "manifest.json"
    # 깨진 매니페스트는 빈 것으로 대신하지 않고 그대로 오류를 낸다
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save_series(name: str, rows, available_at, *, source: str, revision_bias: bool,
                root: Path | None = None) -> dict:
    root = root or lake_dir()
    if not rows:
        raise ValueError(f"빈 계열은 저장하지 않음: {name}")
    body = "date,value,available_at\n" + "".join(
        f"{d},{v!r},{available_at(d).isoformat()}\n" for d, v in sorted(rows))
    data = body.encode()
    sha = hashlib.sha256(data).hexdigest()
    entry = {"file": f"{name}.{sha[:12]}.csv", "sha256": sha, "rows": len(rows), "source": source,
             "revision_bias": revision_bias, "note": "개정 편향 있음" if revision_bias else "",
             "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    _atomic(root / entry["file"], data)
    with open(root / ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        m = manifest(root)
        m[name] = entry
        _atomic(root / "manifest.json", json.dumps(m, ensure_ascii=False, indent=2).encode())
    return entry


def load_series(name: str, root: Path | None = None) -> pd.DataFrame:
    """전체 행(미래 포함). 백테스트·판단에는 as_of 를 쓴다."""
    root = root or lake_dir()
    entry = manifest(root)[name]
    data = (root / entry["file"]).read_bytes()
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError(f"sha256 불일치: {name}")
    df = pd.read_csv(io.BytesIO(data), parse_dates=["date", "available_at"])
    # 밀린 발표는 순서대로 나온다: 뒤 관측이 앞 관측보다 먼저 공개될 수 없으니 늦은 쪽으로 맞춘다
    if name.startswith("cot."):   # 규칙이 바뀌기 전에 받은 파일: 늦어지는 쪽으로만 다시 맞춘다
        rule = pd.to_datetime([cot_available_at(d.date()) for d in df["date"]])
        df["available_at"] = df["available_at"].where(df["available_at"] >= rule, rule)
    df["available_at"] = df["available_at"].cummax()
    return df


def as_of(t, names=None, root: Path | None = None) -> dict[str, pd.Series]:
    """t 날짜에 알 수 있던 값만: {계열: Series(index=관측일)}. available_at <= t."""
    cut = pd.Timestamp(_day(t))
    names = sorted(manifest(root)) if names is None else names
    out = {}
    for name in names:
        df = load_series(name, root)
        df = df[df["available_at"] <= cut]
        out[name] = pd.Series(df["value"].to_numpy(), index=pd.DatetimeIndex(df["date"]), name=name)
    return out


# ---------- 수집 ----------
def fetch_fred(sid: str, fetch=get, root: Path | None = None) -> dict:
    _, _, revisable, _ = FRED_LAGS[sid]
    rows = parse_fred(fetch(FRED_URL.format(sid=sid)), sid)
    return save_series(f"fred.{sid}", rows, lambda d: fred_available_at(sid, d),
                       source="FRED", revision_bias=revisable, root=root)


def fetch_french(key: str, fetch=get, root: Path | None = None) -> dict:
    cols = parse_french(fetch(FRENCH_URL.format(name=FRENCH_SETS[key])))
    return {c: save_series(f"french.{key}.{c}", rows, french_available_at,
                           source="Kenneth French", revision_bias=True, root=root)
            for c, rows in cols.items()}


def fetch_cot(market: str, fetch=get, root: Path | None = None) -> dict:
    cols = parse_cot(fetch(COT_URL.format(code=COT_MARKETS[market])))
    # COT 도 정정 공시가 있으므로 개정 편향 표시
    return {k: save_series(f"cot.{market}.{k}", rows, cot_available_at,
                           source="CFTC", revision_bias=True, root=root)
            for k, rows in cols.items() if rows}


# ---------- CLI ----------
def jobs() -> dict:
    out = {f"fred.{s}": (fetch_fred, s) for s in FRED_LAGS}
    out |= {f"french.{k}": (fetch_french, k) for k in FRENCH_SETS}
    out |= {f"cot.{m}": (fetch_cot, m) for m in COT_MARKETS}
    return out


def collect(only=None, fetch=get, root: Path | None = None) -> dict[str, str]:
    """계열별로 따로 받는다. 하나가 실패해도 나머지는 계속하고 {계열: 오류} 를 돌려준다(성공은 "")."""
    table = jobs()
    hit = {o: [n for n in table if n == o or n.startswith(o + ".")] for o in only or ()}
    unknown = [o for o, v in hit.items() if not v]
    if unknown:
        raise ValueError(f"알 수 없는 계열: {unknown}")
    names = [n for n in table if not only or any(n in v for v in hit.values())]
    out = {}
    for name in names:
        func, key = table[name]
        try:
            func(key, fetch=fetch, root=root)
            out[name] = ""
        except Exception as e:  # noqa: BLE001 - 계열별 실패 보고
            out[name] = f"{type(e).__name__}: {e}"[:150]
    return out


def main(argv=None) -> int:
    result = collect(sys.argv[1:] if argv is None else argv)
    failed = {k: v for k, v in result.items() if v}
    for k, v in failed.items():
        print(f"실패 {k}: {v}")
    print(f"수집 {len(result) - len(failed)}/{len(result)} 성공")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
