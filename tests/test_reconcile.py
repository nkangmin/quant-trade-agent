import copy

import pytest

from reconcile import reconcile

LEDGER = {"cash_usd": 1000.0, "positions": {"AAA": {"qty": 5, "avg_price": 100.0, "stop_loss": 90}}}
BROKER = {"cash_usd": 1000.0, "positions": {"AAA": {"qty": 5, "avg_price": 100.0}}}


def kinds(result):
    return [m["kind"] for m in result["mismatches"]]


def test_match_is_ok_and_inputs_untouched():
    ledger, broker = copy.deepcopy(LEDGER), copy.deepcopy(BROKER)
    assert reconcile(ledger, broker) == {"ok": True, "mismatches": []}
    assert (ledger, broker) == (LEDGER, BROKER)


@pytest.mark.parametrize("change, kind", [
    ({"cash_usd": 999.0}, "cash"),
    ({"positions": {}}, "missing_at_broker"),
    ({"positions": {"AAA": {"qty": 4}}}, "qty"),
    ({"positions": {"AAA": {"qty": 5, "avg_price": 101}}}, "avg_price"),
    ({"positions": {"AAA": {"qty": 5}, "BBB": {"qty": 1}}}, "missing_in_ledger"),
])
def test_mismatches(change, kind):
    result = reconcile(LEDGER, {**BROKER, **change})
    assert not result["ok"] and kinds(result) == [kind]


@pytest.mark.parametrize("bad", [
    None, {}, [], {"cash_usd": 1000.0}, {"positions": {}},
    {"cash_usd": "nan", "positions": {}},
    {"cash_usd": 1000, "positions": []},
    {"cash_usd": 1000, "positions": {"AAA": {}}},
    {"cash_usd": 1000, "positions": {"AAA": {"qty": -5}}},
    {"cash_usd": 1000, "positions": {"AAA": {"qty": 5}, "aaa": {"qty": 5}}},
])
def test_unreadable_input_fails_closed(bad):
    result = reconcile(LEDGER, bad)
    assert not result["ok"] and kinds(result) == ["invalid_broker"]
    result = reconcile(bad, BROKER)
    assert not result["ok"] and kinds(result) == ["invalid_ledger"]


def test_capital_cap_and_futures():
    ledger = {**LEDGER, "cash_usd": 400.0, "last_prices": {"AAA": 120.0}}
    broker = {**BROKER, "cash_usd": 5000.0}
    assert reconcile(ledger, broker, capital_cap=1000)["ok"]
    assert kinds(reconcile(ledger, broker)) == ["cash"]
    assert not reconcile(ledger, broker, capital_cap=float("nan"))["ok"]
    assert kinds(reconcile({**LEDGER, "futures": [{"qty": 1, "entry": 1}]}, BROKER)) == ["unverifiable_futures"]
