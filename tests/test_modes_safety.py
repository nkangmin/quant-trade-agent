import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import common  # noqa: E402
import execute_order  # noqa: E402
import guard_hook  # noqa: E402
import modes  # noqa: E402
import risk_calculator as rc  # noqa: E402
import safety  # noqa: E402

NY = safety.NY


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    for m, a in (("MODE_FILE", "mode.json"), ("DYNAMIC_FILE", "u.json"), ("BRIEF_FILE", "b.md")):
        monkeypatch.setattr(modes, m, tmp_path / a)
    monkeypatch.setattr(safety, "ARMED_FILE", tmp_path / "armed.json")
    monkeypatch.setenv("PAPER_TRADING", "True")
    for k in ("LIVE_AUTONOMOUS", "LIVE_MAX_ORDERS_PER_DAY", "LIVE_DAILY_LOSS_LIMIT_PCT", "MODE_ALLOC_BEAST"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


def test_mode_set_normalize_and_brief(env):
    assert modes.get_mode() == "long"
    for raw, want in (("1", "beast"), ("야수", "beast"), ("횡보", "scalp"), ("3", "long")):
        assert modes.set_mode(raw) == want and modes.get_mode() == want
    with pytest.raises(ValueError):
        modes.set_mode("moon")
    assert len(modes.brief("beast")) <= 600 and "회의" in modes.brief("scalp")
    assert abs(sum(modes.alloc(m) for m in modes.MODES) - 1.0) < 1e-9


def test_universe_and_known_symbols(env):
    assert modes.universe_for("long") == list(common.UNIVERSE)
    assert "TQQQ" in modes.universe_for("beast") and "TQQQ" not in modes.universe_for("scalp")
    assert set(common.UNIVERSE) <= modes.all_known_symbols() and "COIN" in modes.all_known_symbols()


def _state(cash=10_000.0):
    s = common.default_state(cash)
    return s


def _o(t, px, stop, target, qty):
    return {"ticker": t, "side": "BUY", "qty": qty, "limit_price": px, "stop_loss": stop, "target": target}


def test_mode_rules_in_validator(env):
    mk = {"regime": "BULL_TREND", "prices": {}, "earnings": {}}
    ok = rc.validate_orders({"orders": [_o("COIN", 100, 97, 106, 10)]}, _state(), mk, mode="beast")
    assert ok["verdict"] == "APPROVED", ok
    # 손절 폭 초과 / 손익비 부족 / 목표 없음 / 유니버스 밖 / 레버리지는 야수만
    for o, mode in ((_o("COIN", 100, 90, 120, 5), "beast"), (_o("COIN", 100, 97, 102, 5), "beast"),
                    ({**_o("COIN", 100, 97, 106, 5), "target": None}, "beast"), (_o("ZZZZ", 100, 97, 106, 5), "beast"),
                    (_o("TQQQ", 100, 97, 106, 5), "scalp")):
        assert rc.validate_orders({"orders": [o]}, _state(), mk, mode=mode)["verdict"] == "VETO", (o, mode)
    # 종목당 상한(야수 12%): 1,500달러 = 15%
    assert rc.validate_orders({"orders": [_o("COIN", 100, 97, 106, 15)]}, _state(), mk, mode="beast")["verdict"] == "VETO"
    # 모드 없음(None)이면 기존 규칙 그대로
    assert rc.validate_orders({"orders": [_o("NVDA", 100, 90, 120, 5)]}, _state(), mk)["verdict"] == "APPROVED"


def test_live_limits_take_stricter_of_env_and_mode(env, monkeypatch):
    monkeypatch.setenv("LIVE_MAX_CAPITAL_USD", "1000")
    lim = safety.LiveLimits.from_env("beast")
    assert lim.max_orders_per_day == 30 and lim.daily_loss_pct == 3.0
    monkeypatch.setenv("LIVE_MAX_ORDERS_PER_DAY", "5")
    monkeypatch.setenv("LIVE_DAILY_LOSS_LIMIT_PCT", "9")
    lim = safety.LiveLimits.from_env("beast")
    assert lim.max_orders_per_day == 5 and lim.daily_loss_pct == 3.0      # .env 가 더 엄격하면 .env, 느슨하면 모드값
    assert safety.LiveLimits.from_env().max_orders_per_day == 5


def test_autonomy_requires_env_and_todays_arming(env, monkeypatch):
    t = datetime(2026, 12, 2, 10, 0, tzinfo=NY)
    ok, why = safety.live_autonomy_status("beast", t)
    assert not ok and "LIVE_AUTONOMOUS" in why
    monkeypatch.setenv("LIVE_AUTONOMOUS", "True")
    assert not safety.live_autonomy_status("beast", t)[0]                 # 무장 안 됨
    safety.arm("beast", 1000, t)
    assert safety.live_autonomy_status("beast", t)[0]
    assert not safety.live_autonomy_status("scalp", t)[0]                 # 모드 바뀌면 무효
    assert not safety.live_autonomy_status("beast", datetime(2026, 12, 2, 17, 1, tzinfo=NY))[0]   # 만료
    assert not safety.live_autonomy_status("beast", datetime(2026, 12, 3, 10, 0, tzinfo=NY))[0]   # 다음 날
    safety.disarm()
    assert not safety.live_autonomy_status("beast", t)[0]


def test_execute_cli_auto_gates(env, monkeypatch, tmp_path, capsys):
    p = tmp_path / "p.json"
    p.write_text(json.dumps({"orders": []}))
    assert execute_order.main([str(p), "--auto"]) == 4                     # --live 없이 --auto
    monkeypatch.setenv("PAPER_TRADING", "False")
    assert execute_order.main([str(p), "--live", "--auto"]) == 4           # 무장 없음
    assert "자동 집행 거부" in capsys.readouterr().out


def test_paper_fill_tags_mode_target_opened(env, monkeypatch):
    monkeypatch.setattr(execute_order.loss_guard, "day_trade_violations", lambda *a, **k: [])   # 단타 문턱은 전용 테스트에서 본다
    mk = {"regime": "BULL_TREND", "prices": {"COIN": 100.0}, "earnings": {}}
    out = execute_order.run({"orders": [_o("COIN", 100, 97, 106, 10)]}, market=mk, mode="beast")
    assert out["executed"] and out["invest_mode"] == "beast"
    pos = common.load_state()["positions"]["COIN"]
    assert pos["mode"] == "beast" and pos["target"] == 106 and pos["opened"] == datetime.now().date().isoformat()


def _guard(monkeypatch, cmd):
    import io
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"tool_input": {"command": cmd}})))
    return guard_hook.main()


def test_guard_hook_new_rules(monkeypatch):
    assert _guard(monkeypatch, "python scripts/execute_order.py p.json --live --auto") == 0
    assert _guard(monkeypatch, "python scripts/execute_order.py p.json --live") == 2
    assert _guard(monkeypatch, "python scripts/arm_live.py --mode beast --confirm 'ARM beast 300'") == 2
    assert _guard(monkeypatch, "python scripts/arm_live.py --disarm") == 0
    assert _guard(monkeypatch, "cat data/admins.json") == 2
    assert _guard(monkeypatch, "echo {} > data/live_armed.json") == 2
    assert _guard(monkeypatch, "python scripts/log_step.py say --agent 05 --text hi") == 0
