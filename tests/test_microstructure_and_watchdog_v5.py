"""V5 F5: 미시구조 지표(결정론 수학·경계 사례)와 가설 무효화 감시. 완전 오프라인."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import belief_fusion  # noqa: E402
import cognitive_round  # noqa: E402
import common  # noqa: E402
import falsification_watchdog as watchdog  # noqa: E402
import live_feed  # noqa: E402
import market_feed  # noqa: E402
import microstructure as ms  # noqa: E402
import session  # noqa: E402
from safety import NY  # noqa: E402


def _levels(pairs):
    return [{"price": p, "volume": v} for p, v in pairs]


BOOK = {"ts": "2026-12-11T09:34:00",
        "bids": _levels([(99.9, 300), (99.8, 100), (99.7, 100), (99.6, 100), (99.5, 100), (99.4, 1000)]),
        "asks": _levels([(100.1, 100), (100.2, 100), (100.3, 100), (100.4, 100), (100.5, 100), (100.6, 100)])}


def _quote(chrono):
    """(가격, 수량) 오래된 순 → 토스처럼 최신 먼저인 quote."""
    rows = [{"price": p, "volume": v, "ts": f"2026-12-11T23:{i:02d}:00"} for i, (p, v) in enumerate(chrono)]
    return {"trades": rows[::-1]}


def test_book_math():
    m = ms.compute("AAA", BOOK, None)
    assert m["mid"] == pytest.approx(100.0)
    assert m["spread_bps"] == pytest.approx(20.0)
    assert m["microprice"] == pytest.approx(100.05)
    assert m["microprice_edge_bps"] == pytest.approx(5.0)
    assert m["obi_l1"] == pytest.approx(0.5)
    assert m["obi_l5"] == pytest.approx(200 / 1200)
    assert m["obi_l10"] == pytest.approx(1100 / 2300)
    assert m["bid_depth_usd"] == pytest.approx(69830)
    assert m["ask_depth_usd"] == pytest.approx(50150)
    assert m["depth_resilience"] == pytest.approx(50150 / 69830)
    assert m["liquidity_cliff"] is False
    assert m["vpin"] is None and m["trade_flow_imbalance"] is None and m["n_trades"] == 0


def test_unsorted_levels_are_sorted():
    shuffled = {"bids": BOOK["bids"][::-1], "asks": BOOK["asks"][::-1]}
    assert ms.compute("AAA", shuffled)["microprice"] == pytest.approx(100.05)


def test_vpin_and_flow_with_bucket_split():
    q = _quote([(10, 1), (11, 50), (10, 50), (11, 50), (10, 50), (11, 50), (10, 50)])   # 첫 체결은 방향 불명
    m = ms.compute("AAA", None, q)
    assert m["vpin"] == pytest.approx(0.4)
    assert m["trade_flow_imbalance"] == pytest.approx(0.0)
    assert m["n_trades"] == 7 and m["trade_ts"] == "2026-12-11T23:06:00"


def test_one_sided_flow_and_zero_tick_keeps_direction():
    m = ms.compute("AAA", None, _quote([(10, 5), (11, 5), (11, 5), (11, 5), (12, 5), (12, 5)]))
    assert m["vpin"] == pytest.approx(1.0) and m["trade_flow_imbalance"] == pytest.approx(1.0)


def test_too_few_trades_gives_no_vpin():
    m = ms.compute("AAA", None, _quote([(10, 1), (11, 1), (10, 1)]))
    assert m["vpin"] is None and m["trade_flow_imbalance"] == pytest.approx(0.0)
    assert ms.compute("AAA", None, _quote([(10, 1)] * 8))["trade_flow_imbalance"] is None


@pytest.mark.parametrize("book", [
    {"bids": _levels([(99.9, 10)]), "asks": _levels([(100.1, 1000)])},       # 매수 깊이 붕괴
    {"bids": _levels([(99.0, 100)]), "asks": _levels([(101.0, 100)])},       # 넓은 스프레드
])
def test_liquidity_cliff(book):
    assert ms.compute("AAA", book)["liquidity_cliff"] is True


@pytest.mark.parametrize("book", [
    None, {}, [], "junk", {"bids": "x", "asks": 3},
    {"bids": [], "asks": _levels([(100, 1)])},
    {"bids": _levels([(101, 1)]), "asks": _levels([(100, 1)])},              # 교차 호가
    {"bids": [None, {"price": "nan", "volume": 1}, {"price": 1}], "asks": [{"price": -1, "volume": 1}]},
    {"bids": _levels([(99, 0)]), "asks": _levels([(100, float("inf"))])},
])
def test_bad_book_gives_none(book):
    m = ms.compute("AAA", book, {"trades": [None, {"price": "x", "volume": 1}]})
    assert all(m[k] is None for k in ms.KEYS)
    assert ms.feats(m) == {}


def test_feats_feed_deterministic_stress():
    q = _quote([(10, 5), (11, 5), (12, 5), (13, 5), (14, 5), (15, 5)])
    f = ms.feats(ms.compute("AAA", BOOK, q))
    assert f == pytest.approx({"spread_bps": 20.0, "liquidity_cliff": 0.0, "vpin": 1.0})
    for feats in (f, ms.feats(None)):
        t = belief_fusion.deterministic_stress({"symbol": "AAA"}, feats)
        assert all(0.0 <= v <= 1.0 for v in t["penalties"].values())


def test_update_and_load(tmp_path):
    (tmp_path / "orderbook").mkdir()
    (tmp_path / "toss").mkdir()
    (tmp_path / "orderbook" / "AAA.json").write_text(json.dumps(BOOK), encoding="utf-8")
    (tmp_path / "toss" / "AAA.quote.json").write_bytes(b"\xff\xfe broken")
    out = ms.update("AAA", tmp_path)
    assert out["spread_bps"] == pytest.approx(20.0) and out["vpin"] is None and out["book_ts"] == BOOK["ts"]
    assert ms.load("AAA", tmp_path) == out


def test_missing_and_corrupt_files(tmp_path):
    assert ms.load("AAA", tmp_path) is None
    out = ms.update("AAA", tmp_path)
    assert all(out[k] is None for k in ms.KEYS)
    (tmp_path / "microstructure" / "AAA.json").write_text("{broken", encoding="utf-8")
    assert ms.load("AAA", tmp_path) is None
    assert ms.update("../x", tmp_path) is None and ms.load("../x", tmp_path) is None


class _Client:
    def request(self, method, path, params=None):
        if path.endswith("orderbook"):
            return BOOK
        if path.endswith("prices"):
            return [{"lastPrice": "100", "timestamp": "t"}]
        return [{"price": 100, "volume": 1, "timestamp": "2026-12-11T23:00:00"}]


def test_live_feed_cycle_persists(tmp_path, monkeypatch):
    monkeypatch.setattr(live_feed, "DATA", tmp_path)
    monkeypatch.setattr(live_feed, "TOSS_DIR", tmp_path / "toss")
    monkeypatch.setattr(market_feed, "BOOK_DIR", tmp_path / "orderbook")
    live_feed.cycle(_Client(), ["AAA"], candles=False)
    m = ms.load("AAA", tmp_path)
    assert m["microprice"] == pytest.approx(100.05) and m["n_trades"] == 1


# ── F5 가설 무효화 감시 ─────────────────────────────────────────────────────
NOW = datetime(2026, 11, 25, 11, 0, tzinfo=NY)
UTC_NOW = NOW.astimezone(timezone.utc).isoformat()
TEL = {"ts": UTC_NOW, "bocpd_change_prob": 0.7, "vix": {"close": 35}, "vix_term_ratio": 1.2, "rmt": {"absorption_ratio": 0.8}}


def _pos(rule, **extra):
    return {"qty": 1, "avg_price": 100, "stop_loss": 80, "mode": "long", "falsification_rule": rule, **extra}


def _eval(rule, price=100.0, tel=TEL, micro=None):
    return watchdog.evaluate({"positions": {"AAA": _pos(rule)}}, {"AAA": price} if price else {}, tel, micro, NOW)


@pytest.mark.parametrize("rule", [{"price_below": 101}, {"bocpd_above": 0.5}, {"vix_above": 30},
                                  {"vix_term_ratio_above": 1.0}, {"absorption_above": 0.7}])
def test_each_condition_breaches(rule):
    out = _eval(rule)
    assert out["exits"] == {"AAA": watchdog.EXIT_REASON}
    assert [(a["kind"], a["action"]) for a in out["alerts"]] == [("breach", "exit_signal")]


@pytest.mark.parametrize("tel", [None, {}, {**TEL, "ts": "2026-11-24T00:00:00Z"}, {"ts": UTC_NOW, "vix": None, "rmt": None}])
def test_missing_or_stale_data_only_alerts(tel):
    out = _eval({"vix_above": 30, "absorption_above": 0.7}, tel=tel)
    assert out["exits"] == {} and [a["kind"] for a in out["alerts"]] == ["stale"]


def test_no_price_never_liquidates():
    out = _eval({"vix_above": 30, "price_below": 101}, price=None)
    assert out["exits"] == {} and {a["action"] for a in out["alerts"]} == {"alert_only"}


def test_toxicity_needs_fresh_trades():
    fresh = {"AAA": {"vpin": 0.9, "trade_ts": (NOW - timedelta(minutes=14)).isoformat()}}
    old = {"AAA": {"vpin": 0.9, "trade_ts": (NOW - timedelta(minutes=16)).isoformat()}}
    assert _eval({"toxicity_above": 0.8}, micro=fresh)["exits"]
    assert not _eval({"toxicity_above": 0.8}, micro=old)["exits"]


@pytest.mark.parametrize("rule,kind", [(None, "no_rule"), ({}, "no_rule"), ("junk", "no_rule"), ({"vix_above": "x"}, "no_rule"),
                                       ({"price_above": 90}, "no_rule"), ({"price_below": 101, "until": "2026-11-24"}, "stale"),
                                       ({"price_below": 101, "until": "soon"}, "stale")])
def test_unusable_rules_only_alert(rule, kind):
    out = _eval(rule)
    assert out["exits"] == {} and [a["kind"] for a in out["alerts"]] == [kind]


def test_futures_short_uses_price_above_only():
    def run(rule, side="SELL", px=26500.0):
        return watchdog.evaluate({"futures": [{"symbol": "MNQ", "side": side, "falsification_rule": rule}]}, {"MNQ": px}, now=NOW)["exits"]
    assert run({"price_above": 26400}) and not run({"price_below": 27000})
    assert run({"price_below": 27000}, "BUY") and not run({"price_above": 26400}, "BUY")


@pytest.fixture
def book(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(session, "DATA", tmp_path)
    monkeypatch.setattr(common, "is_paper", lambda: True)
    state = common.default_state(1000)
    monkeypatch.setattr(common, "load_state", lambda path=None: state)
    monkeypatch.setattr(common, "save_state", lambda s, path=None: None)
    return state


def test_run_exits_falsifies_and_dedupes_alerts(book, tmp_path):
    book["positions"] = {"AAA": _pos({"price_below": 99}), "BBB": _pos(None)}
    out = session.run_exits({"AAA": 98.0, "BBB": 100.0}, {}, NOW)
    assert [(x["ticker"], x["why"]) for x in out] == [("AAA", watchdog.EXIT_REASON)] and list(book["positions"]) == ["BBB"]
    session.run_exits({"BBB": 100.0}, {}, NOW)
    alerts = json.loads((tmp_path / "watchdog_alerts.json").read_text(encoding="utf-8"))["alerts"]
    assert [(a["symbol"], a["kind"]) for a in alerts] == [("AAA", "breach"), ("BBB", "no_rule")]


def test_stop_loss_survives_watchdog_failure(book, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(watchdog, "run", boom)
    book["positions"] = {"AAA": _pos({"price_below": 99})}
    assert session.run_exits({"AAA": 79.0}, {}, NOW)[0]["why"] == "손절"


def test_live_mode_never_closes(book, monkeypatch):
    monkeypatch.setattr(common, "is_paper", lambda: False)
    book["positions"] = {"AAA": _pos({"price_below": 99})}
    book["futures"] = [{"symbol": "MNQ"}]
    assert session.run_exits({"AAA": 98.0}, {}, NOW) == [] and session.run_futures(NOW) == []


def test_run_futures_closes_short(book, monkeypatch):
    book["cash_usd"] = 100_000.0                              # 증거금 80% 정리에 먼저 걸리지 않게
    book["futures"] = [{"symbol": "MNQ", "side": "SELL", "qty": 1, "entry": 26400.0, "stop": 26900.0, "target": 25000.0,
                        "expiry": "2027-03-19", "fees": 0.5, "falsification_rule": {"price_above": 26450}}]
    monkeypatch.setattr(session, "yahoo_prices", lambda symbols, ticker=None: {symbols[0]: 26500.0})
    out = session.run_futures(NOW)
    assert out[0]["reason"] == watchdog.EXIT_REASON and out[0]["avg_price"] == 26501.0 and not book["futures"]


def test_brief_emits_machine_rule(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    rows = [[i, 100, 101, 99, 100 + (i % 5) * 0.2, 1e6] for i in range(150)]
    for s in ("AAA", "QQQ"):
        common.save_json(tmp_path / "charts" / f"{s}.json", {"daily": rows})
    common.save_json(tmp_path / "charts" / "NEW.json", {"daily": rows[:3]})
    out = cognitive_round.run_round_symbols(["AAA", "NEW"], charts=tmp_path / "charts", use_llm=False, publish=False)
    row = out["brief"]["symbols"]["AAA"]
    rule = row["falsification_rule"]
    (key,) = set(rule) - {"bocpd_above"}
    assert key in ("price_below", "price_above") and rule["bocpd_above"] == 0.5
    assert f"{rule[key]:.2f}" in row["falsification_trigger"]
    assert out["brief"]["symbols"]["NEW"]["falsification_rule"] == {}


def test_status_separates_closed_market_from_missing_data():
    from datetime import datetime, timedelta, timezone
    ny = timezone(timedelta(hours=-5))
    opened, closed = datetime(2026, 12, 16, 11, 0, tzinfo=ny), datetime(2026, 12, 19, 11, 0, tzinfo=ny)
    book = {"ts": opened.isoformat(), "bids": [{"price": 10, "volume": 1}], "asks": [{"price": 10.1, "volume": 1}]}
    assert ms.compute("AAA", now=opened)["status"] == "no_data"
    assert ms.compute("AAA", now=closed)["status_note"] == "장 마감(호가 대기)"
    assert ms.compute("AAA", book, now=opened)["status"] == "ok"
    assert ms.compute("AAA", book, now=opened + timedelta(hours=1))["status"] == "stale"
