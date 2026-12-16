"""BRK.B 와 BRK-B 표기 통일 (오프라인)."""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import market_data as md  # noqa: E402

LIST = ("ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol\n"
        "BRK.B|Berkshire B|N|BRK.B|N|100|N|BRK.B\n")


def frame():
    return pd.DataFrame({"Close": [10.0] * 20, "Volume": [1000] * 20}, index=pd.bdate_range("2026-01-02", periods=20))


def legacy(folder):
    md.write("BRK-B", frame(), folder)
    (folder / "BRK-B_.csv.gz").rename(folder / "BRK.B_.csv.gz")


def test_parse_symbols_uses_yahoo_form():
    assert [r["symbol"] for r in md.parse_symbols(LIST)] == ["BRK-B"]


def test_both_spellings_share_one_file(tmp_path):
    md.write("BRK.B", frame(), tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["BRK-B_.csv.gz"]
    assert md.path_for("BRK.B", tmp_path) == md.path_for("BRK-B", tmp_path)
    assert len(md.read("BRK.B", tmp_path)) == len(md.read("BRK-B", tmp_path)) == 20


def test_legacy_dotted_file_is_read_and_not_downloaded_again(tmp_path):
    legacy(tmp_path)
    assert md.symbols_on_disk(tmp_path) == ["BRK-B"]
    assert len(md.read("BRK-B", tmp_path)) == len(md.read("BRK.B", tmp_path)) == 20

    def batch(*_):
        raise AssertionError("이미 받은 종목")

    assert md.collect(["BRK-B"], tmp_path, "1d", "10y", "%Y-%m-%d", batch=batch)["asked"] == 0
    md.write("BRK-B", frame(), tmp_path)                      # 새 파일이 생겨도 종목은 하나
    assert md.symbols_on_disk(tmp_path) == ["BRK-B"]


def test_liquid_accepts_dotted_allowed(tmp_path):
    legacy(tmp_path)
    assert md.liquid(folder=tmp_path, allowed={"BRK.B"}) == ["BRK-B"]


def test_reserved_name_keeps_trailing_underscore(tmp_path):
    assert md.path_for("CON", tmp_path).name == "CON_.csv.gz"
