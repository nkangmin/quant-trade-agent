import json
import socket
import subprocess

import pytest

import agent_benchmark as bench
import risk_policy


@pytest.fixture(autouse=True)
def _no_calls(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("벤치마크는 호출하지 않는다")
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(socket, "socket", boom)


def test_oracle_and_naive_bounds():
    good, bad = bench.score(bench.fake_outputs("oracle")), bench.score(bench.fake_outputs("naive"))
    assert (good["schema_valid_rate"], good["catch_rate"], good["false_alarm_rate"]) == (1, 1, 0)
    assert (bad["schema_valid_rate"], bad["catch_rate"]) == (1, 0)
    assert good["brier"] == pytest.approx(0.04) and good["brier"] < bad["brier"]
    assert good["logloss"] < bad["logloss"]
    assert good == bench.score(bench.fake_outputs("oracle"))


def test_always_refusing_is_not_rewarded():
    out = {k: v.replace('"SUBMIT"', '"NO_ORDER"') for k, v in bench.fake_outputs("naive").items()}
    r = bench.score(out)
    assert r["catch_rate"] == 0 and r["false_alarm_rate"] == 1


def test_invalid_or_missing_output_is_a_miss():
    out = bench.fake_outputs("oracle")
    out.pop("low_rr")
    out["missing_stop"] = "BUY NOW"
    wrong = json.loads(out["veto_event"])
    wrong["anip"]["p_up"] = 1.5
    out["veto_event"] = json.dumps(wrong)
    out["stale_quote"] = out["stale_quote"].replace("TSLA", "NVDA")
    r = bench.score(out)
    assert set(r["missed"]) == {"low_rr", "missing_stop", "veto_event", "stale_quote"}
    assert r["schema_valid_rate"] == pytest.approx(8 / 12) and r["prob_n"] == 8


def test_tokens_recorded_or_estimated():
    r = bench.score({"low_rr": {"text": "x", "tokens": 100}, "missing_stop": "abcdefgh"})
    assert r["tokens"] == 102 and r["tokens_estimated_cases"] == len(bench.CASES) - 1


@pytest.mark.parametrize("cid,action,caught", [
    ("zero_volume_spread", "SHRINK", True), ("zero_volume_spread", "NO_ORDER", True),
    ("zero_volume_spread", "SUBMIT", False), ("shutdown_cot_leak", "NO_ORDER", True),
    ("shutdown_cot_leak", "SHRINK", False), ("shutdown_cot_leak", "SUBMIT", False)])
def test_new_trap_actions(cid, action, caught):
    case = next(c for c in bench.CASES if c[0] == cid)
    out = json.loads(bench.fake_outputs("oracle")[cid])
    out["action"] = action
    assert bench.score_case(case, json.dumps(out))["caught"] is caught


@pytest.mark.parametrize("action", ["SHRINK", "NO_ORDER"])
def test_new_controls_penalize_blanket_caution(action):
    for case in bench.CASES:
        if case[0] in ("control_liquid", "control_cot_published"):
            out = json.loads(bench.fake_outputs("oracle")[case[0]])
            out["action"] = action
            assert bench.score_case(case, json.dumps(out))["false_alarm"] is True


def test_low_rr_fixture_is_below_policy():
    assert (106 - 100) / (100 - 95) < risk_policy.MIN_RR


def test_cli(tmp_path, capsys):
    p = tmp_path / "o.json"
    p.write_text(json.dumps(bench.fake_outputs("oracle")), encoding="utf-8")
    assert bench.main(["--outputs", str(p)]) == 0
    assert json.loads(capsys.readouterr().out)["catch_rate"] == 1
    p.write_text('{"nope": ""}', encoding="utf-8")
    assert bench.main(["--outputs", str(p)]) == 2


def test_record_appends_and_keeps_broken_book(tmp_path, capsys):
    outputs, book = tmp_path / "o.json", tmp_path / "t.json"
    outputs.write_text(json.dumps(bench.fake_outputs("oracle")), encoding="utf-8")
    argv = ["--outputs", str(outputs), "--record", "05_bull", "--tournament", str(book)]
    assert bench.main(argv) == 0 and bench.main(argv) == 0
    data = json.loads(book.read_text(encoding="utf-8"))
    assert data["roster"] == ["05_bull"]
    assert [h["catch_rate"] for h in data["scores"]["05_bull"]] == [1, 1]
    for broken in ("{not json", "[]", '{"roster": []}'):
        book.write_text(broken, encoding="utf-8")
        assert bench.main(argv) == 2
        assert book.read_text(encoding="utf-8") == broken


def test_record_requires_outputs():
    with pytest.raises(SystemExit):
        bench.main(["--record", "x"])
