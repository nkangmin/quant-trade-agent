"""무기한 선물 펀딩 + 현물/선물 일봉 수집 (data.binance.vision 공개 보관소, 키 없음, stdlib 전용).

월별 zip 을 메모리에서만 풀고 .CHECKSUM(sha256)과 대조한다. 404 는 '없음'으로 기록하며 값을 채워 넣지 않는다.
출력: market_data/lake/funding_<SYM>.csv.gz, funding_manifest.json
funding_00 = UTC 00시 정산분(진입 당일에는 받을 수 없어 분리), funding_rest = 그 뒤 정산분 합.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import ssl
import sys
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAKE = ROOT / "market_data" / "lake"
BASE = "https://data.binance.vision/data"
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT")
FIELDS = ["date", "spot_close", "perp_close", "perp_high", "funding_00", "funding_rest", "funding_n"]
MAX_BYTES = 5_000_000


def _context() -> ssl.SSLContext:
    """검증은 항상 켠다. 파이썬에 CA 묶음이 없으면 시스템 묶음을 더한다."""
    ctx = ssl.create_default_context()
    if Path("/etc/ssl/cert.pem").exists():
        ctx.load_verify_locations("/etc/ssl/cert.pem")
    return ctx


CONTEXT = _context()


def urls(sym: str, month: str) -> dict:
    return {"funding": f"{BASE}/futures/um/monthly/fundingRate/{sym}/{sym}-fundingRate-{month}.zip",
            "spot": f"{BASE}/spot/monthly/klines/{sym}/1d/{sym}-1d-{month}.zip",
            "perp": f"{BASE}/futures/um/monthly/klines/{sym}/1d/{sym}-1d-{month}.zip"}


def _get(url: str) -> bytes | None:
    req = urllib.request.Request(url, headers={"User-Agent": "research-collector/1.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30, context=CONTEXT) as r:
                body = r.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise ValueError(f"응답이 너무 큼: {url}")
            return body
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if attempt == 2:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise


def fetch(url: str) -> tuple[list[list[str]] | None, str | None]:
    body = _get(url)
    if body is None:
        return None, None
    digest = hashlib.sha256(body).hexdigest()
    check = _get(url + ".CHECKSUM")
    if check is None or check.decode("ascii", "replace").split()[0] != digest:
        raise ValueError(f"체크섬 불일치: {url}")
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        info = z.infolist()[0]
        if info.file_size > MAX_BYTES:
            raise ValueError(f"압축 해제 크기 초과: {url}")
        text = z.read(info).decode("utf-8")
    return [row for row in csv.reader(io.StringIO(text)) if row and row[0][:1].isdigit()], digest


def when(stamp: str) -> datetime:
    """밀리초/마이크로초(2025 이후 현물) 모두 처리."""
    v = int(stamp)
    return datetime.fromtimestamp(v / (1e6 if v > 10**14 else 1e3), tz=timezone.utc)


def combine(funding: list, spot: list, perp: list) -> list[dict]:
    """세 자료가 모두 있는 날만 남긴다."""
    f: dict = {}
    for row in funding:
        t = when(row[0])
        d = f.setdefault(t.date().isoformat(), [0.0, 0.0, 0])
        d[0 if t.hour == 0 else 1] += float(row[2])
        d[2] += 1
    s = {when(r[0]).date().isoformat(): float(r[4]) for r in spot}
    p = {when(r[0]).date().isoformat(): (float(r[4]), float(r[2])) for r in perp}
    return [{"date": d, "spot_close": s[d], "perp_close": p[d][0], "perp_high": p[d][1],
             "funding_00": round(f[d][0], 10), "funding_rest": round(f[d][1], 10), "funding_n": f[d][2]}
            for d in sorted(set(f) & set(s) & set(p))]


def months(start: str = "2020-01") -> list[str]:
    y, m = map(int, start.split("-"))
    out, today = [], date.today()
    while (y, m) < (today.year, today.month):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def main() -> int:
    LAKE.mkdir(parents=True, exist_ok=True)
    manifest = {"retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "source": BASE, "symbols": {}}
    for sym in SYMBOLS:
        jobs = [(kind, url) for m in months() for kind, url in urls(sym, m).items()]
        try:
            with ThreadPoolExecutor(8) as ex:
                got = list(ex.map(lambda j: fetch(j[1]), jobs))
        except (urllib.error.URLError, TimeoutError) as e:
            print(f"네트워크 실패({sym}): {e}. 자료를 만들지 않습니다.", file=sys.stderr)
            return 1
        data: dict = {"funding": [], "spot": [], "perp": []}
        sources, missing = [], []
        for (kind, url), (rows, digest) in zip(jobs, got):
            if rows is None:
                missing.append(url)
                continue
            data[kind] += rows
            sources.append({"url": url, "sha256": digest})
        rows = combine(data["funding"], data["spot"], data["perp"])
        if not rows:
            print(f"{sym}: 자료 없음", file=sys.stderr)
            continue
        buf = io.StringIO()
        w = csv.DictWriter(buf, FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
        blob = gzip.compress(buf.getvalue().encode(), mtime=0)
        out = LAKE / f"funding_{sym}.csv.gz"
        out.write_bytes(blob)
        span = (date.fromisoformat(rows[-1]["date"]) - date.fromisoformat(rows[0]["date"])).days + 1
        manifest["symbols"][sym] = {"file": out.name, "sha256": hashlib.sha256(blob).hexdigest(),
                                    "rows": len(rows), "start": rows[0]["date"], "end": rows[-1]["date"],
                                    "gap_days": span - len(rows), "missing_urls": missing, "sources": sources}
        print(sym, len(rows), rows[0]["date"], rows[-1]["date"], "gap", span - len(rows), "404", len(missing))
    (LAKE / "funding_manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return 0 if manifest["symbols"] else 1


if __name__ == "__main__":
    sys.exit(main())
