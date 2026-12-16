import io
import json
import sys
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import catalyst_scan  # noqa: E402
import common  # noqa: E402
import letter  # noqa: E402
import session  # noqa: E402
import telegram_session as tg  # noqa: E402
import trade_journal as tj  # noqa: E402
from safety import NY  # noqa: E402

NOW = datetime(2026, 11, 25, 11, 0, tzinfo=NY)


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(session, "DATA", tmp_path)
    monkeypatch.setattr(catalyst_scan, "DATA", tmp_path)
    monkeypatch.setenv("PAPER_TRADING", "True")


def test_telegram_asks_mode_then_launches(monkeypatch):
    launched = []
    monkeypatch.setattr(session, "launch", lambda m: launched.append(m) or f"모드 : {m}")
    assert tg.handle("/start", now=1000) == "모드 : beast" and launched == ["beast"]     # 번호 없으면 1번
    assert "/1" in tg.handle("/start 9", now=1000) and len(launched) == 1
    assert "/start" in tg.handle("/2", now=99999) and len(launched) == 1      # 질문 없이 보낸 숫자는 시작하지 않는다
    assert tg.handle("/panic_sell") is None and tg.handle("/status") is None   # 기존 명령은 그대로


def test_exit_rules():
    day = NOW.date()
    beast = {"mode": "beast", "avg_price": 100, "stop_loss": 97, "target": 110, "opened": day.isoformat()}
    assert session.exit_reason(beast, 96, 100, 100, day) == "손절"
    assert session.exit_reason(beast, 111, 111, 100, day).startswith("익절")
    assert session.exit_reason(beast, 101.5, 103, 100, day).startswith("이익 보전")
    assert session.exit_reason(beast, 100, 100, 4, day) == "단타 마감 청산"
    assert session.exit_reason(beast, 100, 100, 100, day) is None
    swing = {**beast, "mode": "scalp", "opened": "2026-11-10"}
    assert "7일" in session.exit_reason(swing, 100, 100, 4, day)
    long_ = {**beast, "mode": "long", "opened": "2026-01-01"}
    assert session.exit_reason(long_, 100, 100, 1, day) is None


def test_target_lock_and_loss_limit():
    s = {"active": True, "mode": "beast", "start_equity": 1000, "locked": False}
    buy = {"ticker": "X", "side": "BUY", "limit_price": 10, "stop_loss": 9.8, "target": 11, "conviction": 7}
    flat = {"cash_usd": 1000, "positions": {}, "last_prices": {}}
    up = {"cash_usd": 1060, "positions": {}, "last_prices": {}}
    down = {"cash_usd": 950, "positions": {}, "last_prices": {}}
    assert session.guard([buy], flat, s) == []
    assert session.guard([buy], up, s) and not session.guard([{**buy, "conviction": 9}], up, s)
    assert "손실" in session.guard([buy], down, s)[0]
    assert session.guard([{**buy, "side": "SELL"}], down, s) == [] and session.guard([buy], down, {}) == []


def test_round_budget():
    s = {"mode": "beast", "rounds": 0, "last_round_ts": 0}
    assert session.due_round(10_000, s, False)
    s = {"mode": "beast", "rounds": 1, "last_round_ts": 10_000}
    assert not session.due_round(10_000 + 9 * 60, s, False) and session.due_round(10_000 + 9 * 60, s, True)
    assert session.due_round(10_000 + 11 * 60, s, False)                         # 단타는 10분마다 엔진 확인
    assert not session.due_round(10_000 + 11 * 60, {**s, "locked": True}, False)
    skipped = {**s, "rounds": 0}                                                 # 후보 없어 건너뛴 직후에는 간격을 둔다
    assert not session.due_round(10_000 + 60, skipped, False) and session.due_round(10_000 + 6 * 60, skipped, False)
    assert not session.due_round(10 ** 9, {**s, "rounds": 14}, True)


def test_exits_sell_and_journal(monkeypatch):
    state = common.default_state(1000)
    state["positions"] = {"AAA": {"qty": 1, "avg_price": 100, "stop_loss": 95, "mode": "beast", "opened": NOW.date().isoformat()}}
    state["cash_usd"] = 900
    monkeypatch.setattr(common, "load_state", lambda path=None: json.loads((common.DATA / "s.json").read_text()))
    monkeypatch.setattr(common, "save_state", lambda s, path=None: (common.DATA / "s.json").write_text(json.dumps(s)))
    common.save_state(state)
    out = session.run_exits({"AAA": 94.0}, {}, NOW)
    assert out[0]["why"] == "손절" and not common.load_state()["positions"] and tj.load(tj.trade_date())[0]["side"] == "SELL"


def test_catalyst_tags_and_nasdaq_filter():
    assert "경영진" in catalyst_scan.classify("Acme CEO resigns amid probe")
    assert "루머" in catalyst_scan.classify("Acme reportedly in talks to buy Beta")

    def screen(name, count):
        return {"quotes": [
            {"symbol": "ABCD", "exchange": "NMS", "regularMarketPrice": 20, "regularMarketVolume": 5e6, "regularMarketChangePercent": 12},
            {"symbol": "NYSE", "exchange": "NYQ", "regularMarketPrice": 20, "regularMarketVolume": 5e6},
            {"symbol": "PENY", "exchange": "NCM", "regularMarketPrice": 0.5, "regularMarketVolume": 9e9}]}
    mv = catalyst_scan.movers(screen)
    assert [m["symbol"] for m in mv] == ["ABCD", "NYSE"]      # NYSE 상장도 포함, 저가주는 제외
    text = catalyst_scan.run(lambda s: {"news": [{"src": "Yahoo", "title": "Acme beats and raises outlook"}],
                                        "community": [{"src": "StockTwits", "title": "rumor of takeover bid"}]}, mv)
    assert "ABCD" in text and "호재" in text and "확인 안 됨" in text


def test_letter_and_holdings_sheet():
    state = common.default_state(1000)
    state["positions"] = {"KO": {"qty": 1, "avg_price": 98, "stop_loss": 95, "target": 105, "mode": "scalp",
                                 "opened": "2026-11-25", "reason": "눌림목 반등"},
                          "MSFT": {"qty": 0.2, "avg_price": 480, "mode": "long", "reason": "장기 성장"}}
    text = letter.build(state, {"regime": "SIDEWAYS", "vix": 18}, {"mode": "scalp", "start_equity": 1000}, [], "원칙 준수")
    assert "[스윙]" in text and "[장기투자]" in text and "예상 매도" in text and "눌림목 반등" in text and "12-02" in text
    assert "BlackRock" not in text and len(text) < 4000
    z = zipfile.ZipFile(io.BytesIO(tj.build_xlsx("2026-11-25", state)))
    book = z.read("xl/workbook.xml").decode()
    sheet = z.read("xl/worksheets/sheet2.xml").decode()
    assert "스윙·장기 보유" in book and "눌림목 반등" in sheet and "예상 매도 시기" in sheet


def test_launch_refuses_holiday_and_live(monkeypatch):
    monkeypatch.setattr(common, "load_env", lambda: None)
    monkeypatch.setenv("PAPER_TRADING", "False")
    with pytest.raises(ValueError, match="모의투자"):
        session.launch("1")
    monkeypatch.setenv("PAPER_TRADING", "True")
    monkeypatch.setattr(session, "market_open_local", lambda now=None: (False, "휴장일"))
    with pytest.raises(ValueError, match="휴장"):
        session.launch("1")


def test_finalize_uses_patched_runner(monkeypatch):
    ran, said = [], []
    monkeypatch.setattr(session, "_script", lambda *a, **k: ran.append(a[0]))
    monkeypatch.setattr(session, "notify", said.append)
    monkeypatch.setattr(session.log_step, "stage", lambda *a, **k: None)
    monkeypatch.setattr(session, "_calibrate_step", lambda: None)
    monkeypatch.setattr(session, "_institutional_step", lambda send: None)
    session.write(active=True, mode="beast", start_equity=1000)
    session.finalize("정규장 마감")
    assert ran == ["scorecard.py", "integrity.py", "send_telegram.py", "services.py"] and not session.read()["active"] and said


@pytest.fixture(autouse=True)
def _tmp_lessons(tmp_path, monkeypatch):
    saved = []
    monkeypatch.setattr(session.common, "add_lesson", lambda text, outcome="SUCCESS", **k: saved.append((text, outcome)) or [])
    return saved


def test_finalize_deliver_failure_falls_back_to_send_telegram_and_saves_lesson(monkeypatch, _tmp_lessons):
    calls = []
    monkeypatch.setattr(session, "_script", lambda *a, **k: calls.append(a[0]))
    monkeypatch.setattr(session, "notify", lambda *a, **k: None)
    monkeypatch.setattr(session.log_step, "stage", lambda *a, **k: None)
    monkeypatch.setattr(session, "_calibrate_step", lambda: None)

    def boom(*a, **k):
        raise RuntimeError("x")
    _fake_mod(monkeypatch, "institutional_report", deliver=boom)
    session.write(active=True, mode="beast", start_equity=1000)
    session.finalize("정규장 마감")
    assert calls.count("send_telegram.py") == 1 and _tmp_lessons


def _fake_mod(monkeypatch, name, **fns):
    import sys
    import types
    m = types.ModuleType(name)
    for k, v in fns.items():
        setattr(m, k, v)
    monkeypatch.setitem(sys.modules, name, m)


def test_finalize_calls_calibrate_then_deliver_and_isolates_failures(monkeypatch):
    calls = []
    monkeypatch.setattr(session, "_script", lambda *a, **k: calls.append(a[0]))
    monkeypatch.setattr(session, "notify", lambda *a, **k: None)
    monkeypatch.setattr(session.log_step, "stage", lambda *a, **k: None)
    _fake_mod(monkeypatch, "calibrate_outcomes", run=lambda now=None: calls.append("calibrate") or {})
    _fake_mod(monkeypatch, "institutional_report", deliver=lambda date=None, send=True, narrative=False: calls.append(f"deliver:{send}:{narrative}") or [])
    session.write(active=True, mode="beast", start_equity=1000)
    session.finalize("정규장 마감")
    assert calls.index("deliver:True:True") > calls.index("calibrate")
    assert "send_telegram.py" not in calls                       # 일차 발송 성공 시 중복 텔레그램 없음
    assert calls[-1] == "services.py" and not session.read()["active"]
    # 두 모듈이 터져도 마감은 끝까지 간다
    def boom(*a, **k):
        raise RuntimeError("x")
    _fake_mod(monkeypatch, "calibrate_outcomes", run=boom)
    _fake_mod(monkeypatch, "institutional_report", deliver=boom)
    session.write(active=True, mode="beast", start_equity=1000)
    session.finalize("정규장 마감")
    assert not session.read()["active"]


def test_finalize_survives_missing_modules(monkeypatch):
    import sys
    monkeypatch.setattr(session, "_script", lambda *a, **k: None)
    monkeypatch.setattr(session, "notify", lambda *a, **k: None)
    monkeypatch.setattr(session.log_step, "stage", lambda *a, **k: None)
    monkeypatch.setitem(sys.modules, "calibrate_outcomes", None)      # import 하면 ImportError
    monkeypatch.setitem(sys.modules, "institutional_report", None)
    session.write(active=True, mode="beast", start_equity=1000)
    session.finalize("정규장 마감")
    assert not session.read()["active"]


def test_run_round_runs_cognitive_then_telemetry_and_survives_failure(monkeypatch):
    import engine
    order = []
    monkeypatch.setattr(session.log_step, "stage", lambda *a, **k: None)
    monkeypatch.setattr(session, "write_watch_files", lambda state: [])
    monkeypatch.setattr(session, "shadow_step", lambda mode: [])
    monkeypatch.setattr(session, "collect_in_background", lambda *a, **k: None)
    monkeypatch.setattr(session, "translate_in_background", lambda *a, **k: None)
    monkeypatch.setattr(session, "run_chief", lambda cmd, runner: order.append("chief") or True)
    monkeypatch.setattr(session, "record_anip_bus", lambda: None)
    monkeypatch.setattr(engine, "plan", lambda mode, n, now=None: {"steps": [["11"]]})
    def cog(phase):
        order.append(f"cognitive:{phase}")
        raise RuntimeError("실패해도 계속")
    import cognitive_round
    monkeypatch.setattr(cognitive_round, "default_symbols", lambda mode=None: ["AAA"])
    monkeypatch.setattr(cognitive_round, "run_round_symbols", lambda syms, **k: cog(k.get("phase")))
    _fake_mod(monkeypatch, "telemetry", refresh=lambda today=None: order.append("telemetry") or {})
    assert session.run_round(1, "long", script=lambda *a, **k: None, runner=lambda *a: 0) is True
    assert order == ["cognitive:pre", "chief", "cognitive:fuse", "telemetry"]


def test_run_round_skips_cognitive_without_candidates_but_refreshes_telemetry(monkeypatch):
    import engine
    order = []
    monkeypatch.setattr(session.log_step, "stage", lambda *a, **k: None)
    monkeypatch.setattr(session, "write_watch_files", lambda state: [])
    monkeypatch.setattr(session, "shadow_step", lambda mode: [])
    monkeypatch.setattr(session, "collect_in_background", lambda *a, **k: None)
    monkeypatch.setattr(session, "translate_in_background", lambda *a, **k: None)
    monkeypatch.setattr(session, "_cognitive_step", lambda mode, phase="full": order.append("cognitive"))
    monkeypatch.setattr(engine, "plan", lambda mode, n, now=None: {"steps": []})
    _fake_mod(monkeypatch, "telemetry", refresh=lambda today=None: order.append("telemetry") or {})
    assert session.run_round(1, "long", script=lambda *a, **k: None, runner=lambda *a: 0) == session.SKIPPED
    assert order == ["telemetry"]
