"""홈 화면 순위 파싱·합치기·종목 조회. 네트워크 없음."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import home_view  # noqa: E402
import toss_home  # noqa: E402
from common import save_json  # noqa: E402


def raw(symbol, last, amount, currency="KRW"):
    return {"rank": 1, "symbol": symbol, "currency": currency, "price": {"lastPrice": last, "changeRate": "0.01"},
            "tradingVolume": "10", "tradingAmount": amount}


def test_parse_ranking_drops_broken_rows():
    out = toss_home.parse_ranking({"rankedAt": "t", "rankings": [raw("005930", "70000", "5"), raw("X", "bad", "1"), {}]})
    assert [r["symbol"] for r in out["rows"]] == ["005930"] and out["rows"][0]["rate"] == 0.01


def test_all_market_ranking_merges_in_krw_and_stock_needs_known_symbol(tmp_path):
    key = "TOSS_SECURITIES_TRADING_AMOUNT|realtime"
    j = {"fx": {"rate": 1000.0}, "stocks": {"AAA": {"name": "에이", "shares": 2.0}, "005930": {"name": "삼성전자"}},
         "rankings": {f"KR|{key}": toss_home.parse_ranking({"rankings": [raw("005930", "70000", "5000")]}),
                      f"US|{key}": toss_home.parse_ranking({"rankings": [raw("AAA", "3", "9000", "USD")]})}}
    rows = home_view.ranking(j, "all", "tamount", "realtime")["rows"]
    assert [(r["rank"], r["symbol"]) for r in rows] == [(1, "AAA"), (2, "005930")]
    assert rows[0]["price_krw"] == 3000 and rows[0]["amount_krw"] == 9000 and rows[0]["cap_krw"] == 6000 and rows[1]["cap_krw"] is None
    assert home_view.ranking({**j, "fx": {}}, "us", "tamount", "realtime")["rows"][0]["price_krw"] is None
    save_json(tmp_path / "toss_home.json", j)
    assert home_view.build_stock(tmp_path, "../etc", 100.0) is None and home_view.build_stock(tmp_path, "ZZZ", 100.0) is None
    assert home_view.build_stock(tmp_path, "aaa", 100.0)["symbol"] == "AAA"
    assert home_view.wanted(tmp_path, 101.0) == ["AAA"] and home_view.wanted(tmp_path, 1000.0) == []
