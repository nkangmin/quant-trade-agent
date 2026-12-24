import io
import sys
import zipfile
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import data_lake as dl  # noqa: E402

FRED = b"observation_date,DGS10\n2024-03-01,4.19\n2024-03-04,.\n2024-03-05,4.13\n"
COT = (b"report_date_as_yyyy_mm_dd,open_interest_all,noncomm_positions_long_all,noncomm_positions_short_all,"
       b"comm_positions_long_all,comm_positions_short_all\n"
       b"2024-03-05T00:00:00.000,100,10,5,50,60\n2024-03-12T00:00:00.000,110,11,6,51,61\n")


def french_zip():
    text = ("desc\n\n,Mkt-RF,SMB\n20240102,   -0.50,  -99.99\n20240103,1.00,0.20\n\n"
            " Copyright\n20240104,9,9\n")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("f.csv", text)
    return buf.getvalue()


def test_availability_rules():
    assert dl.cot_available_at("2024-03-05") == date(2024, 3, 11)   # 화 → 금 공개 → 월
    assert dl.cot_available_at("2024-03-26") == date(2024, 4, 2)    # 성금요일 주
    assert dl.cot_available_at("2025-10-07") >= date(2026, 1, 26)   # 셧다운
    assert dl.cot_available_at("1986-12-31") == date(1987, 1, 13)   # 다음 달 12일 뒤 거래일
    assert dl.cot_available_at("1990-03-30") == date(1990, 4, 10)   # 6영업일 + 1
    assert dl.cot_available_at("1997-09-16") == date(1997, 9, 29)   # 격주 1주 + 3영업일 + 1
    assert dl.cot_available_at("2023-01-31") == date(2023, 3, 27)   # ION 지연: 공개일 다음 거래일
    assert dl.cot_available_at("2013-10-01") == date(2013, 11, 12)  # 11/11 연방 휴일
    assert dl.fred_available_at("DGS10", "2024-03-01") == date(2024, 3, 5)
    assert dl.fred_available_at("CPIAUCSL", "2024-01-01") == date(2024, 2, 20)
    with pytest.raises(KeyError):
        dl.fred_available_at("NOPE", "2024-01-01")


def test_as_of_never_sees_future(tmp_path):
    urls = []

    def fake(url):
        urls.append(url)
        return COT if "cftc" in url else french_zip() if url.endswith(".zip") else FRED

    dl.fetch_fred("DGS10", fake, tmp_path)
    dl.fetch_french("ff3", fake, tmp_path)
    dl.fetch_cot("ES", fake, tmp_path)
    assert len(urls) == 3
    for t in ("2024-03-04", "2024-03-05", "2024-03-10", "2024-03-11", "2024-03-18", "2025-01-02"):
        for name, s in dl.as_of(t, root=tmp_path).items():
            df = dl.load_series(name, tmp_path)
            expect = df[df.available_at <= t]
            assert list(s.index) == list(expect.date), name
            assert (s.index < t).all()
    assert dl.as_of("2024-03-10", ["cot.ES.open_interest"], tmp_path)["cot.ES.open_interest"].empty
    assert list(dl.as_of("2024-03-11", ["cot.ES.open_interest"], tmp_path)["cot.ES.open_interest"]) == [100]
    assert list(dl.as_of("2024-03-05", ["fred.DGS10"], tmp_path)["fred.DGS10"]) == [4.19]


def test_french_parse_and_manifest_integrity(tmp_path):
    cols = dl.parse_french(french_zip())
    assert cols["Mkt-RF"] == [("2024-01-02", -0.005), ("2024-01-03", 0.01)]
    assert cols["SMB"] == [("2024-01-03", 0.002)]
    entry = dl.fetch_fred("DGS10", lambda u: FRED, tmp_path)
    assert entry["revision_bias"] is False and entry["rows"] == 2
    assert dl.fetch_french("ff3", lambda u: french_zip(), tmp_path)["SMB"]["note"] == "개정 편향 있음"
    with pytest.raises(ValueError):  # 오류 페이지는 기존 저장분을 덮지 않는다
        dl.fetch_fred("DGS10", lambda u: b"<html>", tmp_path)
    assert dl.manifest(tmp_path)["fred.DGS10"]["sha256"] == entry["sha256"]
    assert not list(tmp_path.glob("*.tmp"))
    (tmp_path / entry["file"]).write_bytes(b"date,value,available_at\n")
    with pytest.raises(ValueError, match="sha256"):
        dl.load_series("fred.DGS10", tmp_path)


def test_get_uses_default_agent_only_for_fred(monkeypatch):
    import requests
    seen = []

    class R:
        content = b""

        def raise_for_status(self):
            pass

    monkeypatch.setattr(requests, "get", lambda url, timeout, headers: seen.append(headers) or R())
    dl.get(dl.FRED_URL.format(sid="DGS10"))
    dl.get("https://www.cftc.gov/x")
    assert seen[0] is None and seen[1] == dl.free_data.AGENT


def test_load_series_never_publishes_later_observation_first(tmp_path):
    from datetime import date

    from scripts import data_lake

    when = {"2013-10-22": date(2013, 11, 8), "2013-10-29": date(2013, 11, 4)}
    data_lake.save_series("s", [("2013-10-22", 1.0), ("2013-10-29", 2.0)], when.__getitem__,
                          source="t", revision_bias=False, root=tmp_path)
    assert data_lake.as_of("2013-11-04", root=tmp_path)["s"].empty
    assert len(data_lake.as_of("2013-11-08", root=tmp_path)["s"]) == 2
