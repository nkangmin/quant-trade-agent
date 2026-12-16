"""거래소 제한 폐지: 목록 병합, S&P 500 등록부, --exchange, 확장 후보. 네트워크는 쓰지 않는다."""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import market_data as md  # noqa: E402
import screener  # noqa: E402
from test_ta_engine import make  # noqa: E402

NASDAQ = ("Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares\n"
          "AAPL|Apple Inc.|Q|N|N|100|N|N\nQQQ|Invesco QQQ|G|N|N|100|Y|N\nFile Creation Time: 1|||||||\n")
OTHER = ("ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol\n"
         "BRK.B|Berkshire B|N|BRK.B|N|100|N|BRK.B\nIMO|Imperial Oil|A|IMO|N|100|N|IMO\nSPY|SPDR S&P 500|P|SPY|Y|100|N|SPY\n"
         "CBOE|Cboe|Z|CBOE|N|100|N|CBOE\nIEXX|Other venue|V|IEXX|N|100|N|IEXX\nZZZ|Test|N|ZZZ|N|100|Y|ZZZ\n"
         "ABC$A|Preferred|N|ABCpA|N|100|N|ABC-A\nABC.WS|Warrant|N|ABC.WS|N|100|N|ABC+\nFile Creation Time: 1|||||||\n")
SP500 = "Symbol,Security\nAAPL,Apple\nBRK.B,Berkshire\n" + "".join(f"X{i},x\n" for i in range(500))


def rows(**kw):
    return md.symbol_list(lambda: NASDAQ, lambda: OTHER, **kw)


def test_both_lists_are_merged_with_exchange_and_index_flag():
    got = {r["symbol"]: r for r in rows(sp500={"AAPL", "BRK-B"})}
    assert {s: r["exchange"] for s, r in got.items()} == {
        "AAPL": "NASDAQ", "QQQ": "NASDAQ", "BRK-B": "NYSE", "IMO": "AMEX", "SPY": "ARCA", "CBOE": "BATS"}
    assert [s for s, r in got.items() if r["in_sp500"]] == ["AAPL", "BRK-B"]
    assert got["SPY"]["etf"] is True and got["BRK-B"]["etf"] is False
    assert [r["symbol"] for r in md.symbol_list(lambda: NASDAQ)] == ["AAPL", "QQQ"]


def test_filter_exchange():
    listed = rows(sp500={"BRK-B"})
    pick = lambda x: [r["symbol"] for r in md.filter_exchange(listed, x)]
    assert pick("nasdaq") == ["AAPL", "QQQ"] and pick("nyse") == ["BRK-B"] and pick("sp500") == ["BRK-B"]
    assert len(pick("all")) == 6
    assert md.filter_exchange([{"symbol": "AAPL"}], "nasdaq")          # exchange 열이 없는 옛 목록


def test_sp500_registry_fails_gracefully(tmp_path):
    p = tmp_path / "sp500.csv"

    def down():
        raise OSError("offline")
    quiet = lambda *_: None
    assert md.sp500_symbols(down, p, say=quiet) == set() and not p.exists()
    assert "BRK-B" in md.sp500_symbols(lambda: SP500, p, say=quiet) and p.exists()
    assert "BRK-B" in md.sp500_symbols(down, p, say=quiet)
    assert "BRK-B" in md.sp500_symbols(lambda: "<html>error</html>", p, say=quiet)      # 엉뚱한 응답은 덮어쓰지 않는다
    assert p.read_bytes() == SP500.encode()


def test_cli_exchange_downloads_subset_but_keeps_full_registry(tmp_path, monkeypatch):
    asked = []

    def fake_collect(symbols, folder, *a, **k):
        asked.append(list(symbols))
        return {"asked": len(symbols), "saved": 0, "rows": 0, "failed": []}
    texts = {md.LIST_URL: NASDAQ, md.OTHER_URL: OTHER, md.SP500_URL: SP500}
    monkeypatch.setattr(md, "BASE", tmp_path)
    monkeypatch.setattr(md, "_http", lambda url: lambda: texts[url])
    monkeypatch.setattr(md, "collect", fake_collect)
    assert md.main(["daily", "--exchange", "nyse"]) == 0
    assert asked[-1] == ["BRK-B"]
    table = pd.read_csv(tmp_path / "symbols.csv")
    assert len(table) == 6 and {"exchange", "in_sp500"} <= set(table.columns)
    assert common.exchange_of("BRK-B", tmp_path / "symbols.csv") == "NYSE"
    for s in ("AAPL", "BRK.B"):
        md.write(s, pd.DataFrame({"Close": [10.0] * 20, "Volume": [1000] * 20}, index=pd.bdate_range("2026-01-02", periods=20)),
                 tmp_path / "daily")
    assert md.main(["intraday", "--exchange", "sp500"]) == 0
    assert sorted(asked[-1]) == ["AAPL", "BRK-B"]
    assert md.main(["intraday", "--exchange", "nyse"]) == 0
    assert asked[-1] == ["BRK-B"]


def test_liquid_candidates_and_exchange_fallback(tmp_path):
    assert {"BRK-B", "TSM", "NVO", "SPY", "IWM", "XLRE"} <= set(common.LIQUID_UNIVERSE)
    assert len(common.SECTOR_ETFS) == 11 and len(common.LIQUID_UNIVERSE) == len(set(common.LIQUID_UNIVERSE))
    missing = tmp_path / "none.csv"
    assert common.exchange_of("BRK.B", missing) == "NYSE" and common.exchange_of("SPY", missing) == "ARCA"
    assert common.exchange_of("NOPE", missing) is None
    asked = []

    def dl(syms):
        asked.extend(syms)
        return {s: make(120, seed=i) for i, s in enumerate(syms)}
    screener.build(dl, with_earnings=False, path=tmp_path / "u.json")
    assert set(common.BLUE_CHIPS) | set(common.SECTOR_ETFS) <= set(asked)
