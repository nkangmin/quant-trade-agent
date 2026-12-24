"""/round 경로 오프라인 종단 시험: pre → 라운드(ANIP 단계 기록) → fuse → 제안 → 18 validate → 19 모의 집행.

LLM 은 가짜 caller, data 는 임시 폴더. 네트워크·하위 프로세스는 시도 자체를 실패로 본다.
"""
import json
import socket
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

import anip_bus
import cognitive_round
import common
import doctor_v3
import execute_order
import log_step
import risk_calculator
import usage

REAL_DATA = Path(__file__).resolve().parent.parent / "data"
SYM = "AAPL"


_writes: list = []      # 이 프로세스가 실제 data/ 에 쓴 경로. 다른 프로세스(서버·세션)의 쓰기에는 흔들리지 않는다
_watching = [False]


def _audit(event, args):
    if not _watching[0]:
        return
    if event == "open" and isinstance(args[0], (str, Path)) and set(str(args[1] or "")) & set("wax+"):
        paths = args[:1]
    elif event in ("os.rename", "os.remove", "os.mkdir"):
        paths = args[:2] if event == "os.rename" else args[:1]
    else:
        return
    _writes.extend(str(p) for p in paths if Path(str(p)).resolve().is_relative_to(REAL_DATA.resolve()) and event != "os.mkdir")


sys.addaudithook(_audit)


def _chart(drift: float) -> dict:
    """완만한 상승 + 고정 시드 잡음의 일봉 250개, 마지막 종가 100."""
    noise = np.random.default_rng(7).normal(0, 0.008, 250)
    closes = list(np.exp(np.cumsum(drift + noise - noise.mean())))
    closes = [c * 100 / closes[-1] for c in closes]
    return {"daily": [[i * 86400, c, c * 1.004, c * 0.996, c, 1e7] for i, c in enumerate(closes)]}


@pytest.fixture
def box(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "charts").mkdir(parents=True)
    for sym, drift in ((SYM, 0.002), ("QQQ", 0.0005)):
        common.save_json(data / "charts" / f"{sym}.json", _chart(drift))
    common.save_json(data / "market_meta.json", {"regime": "BULL_TREND", "prices": {SYM: 100.0}, "earnings": {}})
    (data / "engine_swing.md").write_text(f"- {SYM}: e2e\n", encoding="utf-8")       # 엔진의 오늘 신호
    for mod in (common, risk_calculator, execute_order, usage):   # usage: llm_usage.json
        monkeypatch.setattr(mod, "DATA", data)
    monkeypatch.setattr(log_step, "DEBATE", data / "debate_log.json")    # /round 이 쓰고 fuse 가 읽는 같은 파일
    monkeypatch.setattr(execute_order, "load_env", lambda: None)          # .env 를 읽지 않는다
    monkeypatch.setenv("PAPER_TRADING", "True")
    monkeypatch.setenv("SOLO_CLAUDE", "1")                                # 런타임 기본값

    attempts: list = []

    def blocked(*a, **k):
        attempts.append(a[:2])
        raise AssertionError("offline test: network/subprocess")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)
    _writes.clear()
    _watching[0] = True
    yield data
    _watching[0] = False
    assert attempts == []
    assert _writes == []

def _belief(**kw) -> dict:
    return {"agent_id": "02", "model_family": "claude", "model_id": "fake", "symbol": SYM, "horizon_bars": 5,
            "expected_return_bps": 150.0, "return_std_bps": 250.0, "tail_left_5pct_bps": -300.0, "p_up": 0.62,
            "epistemic_uncertainty": 0.25, "regime_posterior": {"BULL": 0.8, "SIDEWAYS": 0.15, "VOLATILE": 0.04, "CRASH": 0.01},
            "signal_lineage": ["fake"], "falsification_trigger": "종가<97", **kw}


def _callers(veto: bool, seen: list) -> dict:
    def claude(prompt, tier):
        seen.append(prompt)
        if "레드팀" not in prompt:      # JSD 가 크면 재질의가 한 번 더 온다
            return json.dumps(_belief())
        pen = dict.fromkeys(("regime_fragility", "tail_correlation", "liquidity_cliff", "factor_crowding", "hidden_event"), 0.02)
        return json.dumps({**_belief(), "penalties": pen, "veto": veto})
    return {"claude": claude}


def _pre(veto: bool, seen: list, callers=None) -> dict:
    out = cognitive_round.run_round_symbols([SYM], callers=callers or _callers(veto, seen), phase="pre")
    assert len(seen) == 1 and "레드팀" in seen[0]                       # pre: 격리 레드팀 1회만(조율자 전)
    assert bool(anip_bus.latest()["symbols"]) == veto                    # 거부일 때만 잠금 발행
    return out["results"][SYM]


def _cognition(veto: bool = False, fuse_veto: bool | None = None) -> dict:
    seen: list = []
    _pre(veto, seen)
    assert log_step.main(["step", "--agent", "02", "--text", json.dumps({"anip": _belief()})]) in (0, None)
    out = cognitive_round.run_round_symbols([SYM], callers=_callers(veto if fuse_veto is None else fuse_veto, seen), phase="fuse")
    assert sum("레드팀" in p for p in seen) == 1                         # fuse 는 pre 결과를 재사용한다
    return out["results"][SYM]


def _trade(data: Path, qty: float = 2, stop: float = 97.0) -> tuple[int, int, dict]:
    """11 제안 → 18 → 19. (validate 종료코드, 집행 종료코드, 집행 결과)."""
    path = data / "proposal.json"
    common.save_json(path, {"orders": [{"ticker": SYM, "side": "BUY", "qty": qty, "limit_price": 100.0, "stop_loss": stop,
                                        "target": 107.0, "conviction": 8, "horizon": "swing", "reason": "e2e"}]})
    checked = risk_calculator.main(["validate", str(path)])
    ran = execute_order.main([str(path)])
    return checked, ran, common.load_json(data / "executions.json", {})


def test_buy_passes_when_beliefs_agree(box):
    res = _cognition()
    assert res["ok"] and res["published"] and res["kelly"] > 0
    assert "claude" in res["fused"]["families_present"]
    assert anip_bus.latest()["symbols"][SYM]["kelly"] > 0
    checked, ran, out = _trade(box)
    assert (checked, ran) == (0, 0), out
    assert out["mode"] == "PAPER" and out["results"][0]["status"] == "FILLED"
    assert common.load_state()["positions"][SYM]["qty"] == 2


def test_red_team_veto_refuses_buy(box):
    res = _cognition(veto=True)
    assert res["fused"]["size_multiplier"] == 0 and res["kelly"] == 0
    checked, ran, out = _trade(box)
    assert checked != 0 and ran == 3 and not out["executed"]
    assert any("ANIP" in v for v in out["verdict"]["violations"])
    assert not common.load_state()["positions"]


def test_risk_veto_refuses_agreeing_buy(box):
    assert _cognition()["kelly"] > 0
    checked, ran, out = _trade(box, qty=30)                              # 비중 30% > 단일 종목 20%
    assert checked != 0 and ran == 3 and not out["executed"]
    assert out["verdict"]["verdict"] == "VETO"
    assert not common.load_state()["positions"]


def test_rehearsal_leaves_the_source_bus_alone(box, tmp_path):
    bus = box / "anip_bus" / "latest.json"
    assert _cognition()["kelly"] > 0
    before = bus.read_bytes()
    doctor_v3.run_rehearsal(real_data=box, out_dir=tmp_path / "reports", symbols=[SYM], today="2026-01-05",
                            fetch=lambda url: {})
    assert bus.read_bytes() == before
    assert anip_bus.latest(bus)["symbols"][SYM]["kelly"] > 0
    assert common.DATA == box


def test_pre_veto_blocks_buy_before_fuse(box):
    """실제 순서: pre → (조율자 18 validate → 19 execute) → fuse. 거부는 집행 전에 이미 막아야 한다."""
    _pre(True, [])
    ent = anip_bus.latest()["symbols"][SYM]
    assert ent["kelly"] == 0 and ent["fused"]["red_team_lock"] and ent["fused"]["size_multiplier"] == 0
    checked, ran, out = _trade(box)
    assert checked != 0 and ran == 3 and not out["executed"]
    assert any("ANIP" in v for v in out["verdict"]["violations"])
    assert not common.load_state()["positions"]


def test_unparsed_veto_in_pre_also_locks(box):
    seen: list = []

    def claude(prompt, tier):
        seen.append(prompt)
        return '{"veto": true, "p_up": "broken'
    _pre(True, seen, {"claude": claude})
    checked, ran, out = _trade(box)
    assert checked != 0 and ran == 3 and not common.load_state()["positions"]


def test_fuse_does_not_unlock_pre_veto(box):
    res = _cognition(veto=True, fuse_veto=False)                          # fuse 쪽 응답은 거부 없음이지만 재호출하지 않는다
    assert res["fused"]["size_multiplier"] == 0 and res["kelly"] == 0
    assert anip_bus.latest()["symbols"][SYM]["kelly"] == 0
    checked, ran, out = _trade(box)
    assert checked != 0 and not common.load_state()["positions"]


def test_fuse_keeps_bus_lock_when_pre_cache_lost(box):
    seen: list = []
    _pre(True, seen)
    pre = box / "anip_pre.json"
    doc = common.load_json(pre, {})
    doc.pop(cognitive_round.RED_KEY)                                      # 캐시만 사라지고 잠금은 버스에 남은 경우
    common.save_json(pre, doc)
    assert log_step.main(["step", "--agent", "02", "--text", json.dumps({"anip": _belief()})]) in (0, None)
    res = cognitive_round.run_round_symbols([SYM], callers=_callers(False, seen), phase="fuse")["results"][SYM]
    assert len(seen) == 1 and res["kelly"] == 0 and anip_bus.latest()["symbols"][SYM]["kelly"] == 0


def test_missing_red_team_no_lock_and_mild_shrink_at_fuse(box):
    seen: list = []

    def claude(prompt, tier):
        seen.append(prompt)
        if "레드팀" in prompt:
            raise RuntimeError("down")
        return json.dumps(_belief())
    cognitive_round.run_round_symbols([SYM], callers={"claude": claude}, phase="pre")
    assert not anip_bus.latest()["symbols"]                               # 거부를 지어내지 않는다
    assert log_step.main(["step", "--agent", "02", "--text", json.dumps({"anip": _belief()})]) in (0, None)
    res = cognitive_round.run_round_symbols([SYM], callers={"claude": claude}, phase="fuse")["results"][SYM]
    assert sum("레드팀" in p for p in seen) == 1                          # fuse 에서 다시 부르지 않는다
    assert res["fused"]["red_team"]["status"] == "missing" and res["kelly"] > 0
    assert any(n.startswith("red_team:") for n in res["notes"])


def test_pre_no_veto_keeps_existing_lock(box):
    _pre(True, [])
    before = anip_bus.latest()["symbols"][SYM]
    cognitive_round.run_round_symbols([SYM], callers=_callers(False, []), phase="pre")    # 다음 pre 의 거부 없음은 발행하지 않는다
    assert anip_bus.latest()["symbols"][SYM] == before


def test_full_phase_honors_same_round_pre_lock(box):
    _pre(True, [])
    seen: list = []
    res = cognitive_round.run_round_symbols([SYM], callers=_callers(False, seen), phase="full")["results"][SYM]   # 재질의는 거부 없음
    ent = anip_bus.latest()["symbols"][SYM]
    assert res["kelly"] == 0 and res["fused"]["size_multiplier"] == 0 and res["fused"]["red_team"]["status"] == "veto"
    assert ent["kelly"] == 0 and ent["fused"]["red_team_lock"]
    checked, ran, out = _trade(box)
    assert checked != 0 and not common.load_state()["positions"]


def test_pre_rerun_does_not_unlock_then_fuse_and_full_stay_locked(box):
    _pre(True, [])
    cognitive_round.run_round_symbols([SYM], callers=_callers(False, []), phase="pre")      # 같은 라운드 재실행(거부 없음)
    assert log_step.main(["step", "--agent", "02", "--text", json.dumps({"anip": _belief()})]) in (0, None)
    for phase in ("fuse", "full"):
        res = cognitive_round.run_round_symbols([SYM], callers=_callers(False, []), phase=phase)["results"][SYM]
        assert res["kelly"] == 0 and anip_bus.latest()["symbols"][SYM]["kelly"] == 0, phase


def test_pre_red_team_down_shrinks_old_bus_entry_once(box):
    assert _cognition()["kelly"] > 0
    before = anip_bus.latest()["symbols"][SYM]

    def claude(prompt, tier):
        if "레드팀" in prompt:
            raise RuntimeError("down")
        return json.dumps(_belief())
    for _ in range(2):                                                    # 재실행해도 한 번만 줄인다
        cognitive_round.run_round_symbols([SYM], callers={"claude": claude}, phase="pre")
        after = anip_bus.latest()["symbols"][SYM]
        assert after["fused"]["size_multiplier"] == round(before["fused"]["size_multiplier"] * 0.8, 5)
        assert 0 < after["kelly"] <= before["kelly"] * 0.8 + 1e-5
        assert after["fused"]["ts_utc"] == before["fused"]["ts_utc"]      # 낡은 항목의 수명을 늘리지 않는다


def test_pre_red_team_parse_error_without_entry_publishes_nothing(box):
    def claude(prompt, tier):
        return '{"p_up": "broken' if "레드팀" in prompt else json.dumps(_belief())
    cognitive_round.run_round_symbols([SYM], callers={"claude": claude}, phase="pre")
    assert not anip_bus.latest()["symbols"]
