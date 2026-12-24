import io
import json
import sys
import zipfile
from datetime import datetime, timedelta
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


def _isolate_pod(monkeypatch, tmp_path):
    import modes
    for name, file in (("MODE_FILE", "mode.json"), ("BRIEF_FILE", "brief.md"), ("PLAYBOOK_FILE", "playbook.md")):
        monkeypatch.setattr(modes, name, tmp_path / file)
    return modes


def test_telegram_start_and_compat_aliases_launch_without_questions(monkeypatch, tmp_path):
    modes = _isolate_pod(monkeypatch, tmp_path)
    launched = []
    monkeypatch.setattr(session, "launch", lambda: launched.append(modes.get_pod()) or "개시")
    for text in ("/start", "/1", "/2", "/3", "/start statarb", "/start 이벤트 스윙"):
        assert tg.handle(text) == "개시"
    assert launched == ["event", "micro", "event", "macro", "statarb", "event"]
    assert "[거부]" in tg.handle("/start 9") and len(launched) == 6
    assert tg.handle("/panic_sell") is None and tg.handle("/status") is None   # 기존 명령은 그대로


def test_pod_command_switches_and_keeps_shield_rule(monkeypatch, tmp_path):
    modes = _isolate_pod(monkeypatch, tmp_path)
    monkeypatch.setattr(session, "launch", lambda: pytest.fail("방어 pod 는 /start 로 풀리지 않는다"))
    assert "이벤트 스윙 pod" in tg.handle("/pod") and "주인님" in tg.handle("/pod")
    for number, pod in enumerate(("omni", "micro", "event", "macro", "statarb", "shield")):
        assert "[승인]" in tg.handle(f"/pod {number}") and modes.get_pod() == pod
    assert "[차단]" in tg.handle("/start micro") and "[차단]" in tg.handle("/1") and modes.get_pod() == "shield"
    assert "[승인]" in tg.handle("/pod micro") and modes.get_pod() == "micro"      # 전환 명령으로는 해제된다
    monkeypatch.setattr(session, "is_active", lambda now=None: True)
    assert "[거부]" in tg.handle("/pod omni") and modes.get_pod() == "micro"


def test_messages_are_lp_style_without_old_modes(monkeypatch, tmp_path):
    _isolate_pod(monkeypatch, tmp_path)
    monkeypatch.setattr(session, "DATA", tmp_path)
    fill = {"qty": 2, "avg_price": 100.0, "stop_loss": 95.0, "target": 110.0, "reason": "눌림목"}
    state = {"cash_usd": 800.0, "positions": {}, "last_prices": {}, "trades_today": []}
    texts = [tg.help_text(), session.status_text(), session.open_notice(1000.0), session.lock_notice(0.051),
             session.breaker_notice(), session.round_fills_notice(1, {"NVDA": fill}, state),
             session.closing_notice("정규장 마감", state, {"start_equity": 800.0}),
             session.exit_notice(ticker="NVDA", why="손절", qty=2, price=94.9, pnl=-10.2, cash=990.0, stop=95.0)]
    for text in texts:
        assert "QUANT TRADE AGENT" in text and "주인님" in text
        assert not any(w in text for w in ("야수", "3번 모드", "어떤 모드", "codev", "공동개발", "봇", "스크립트", "켜짐", "꺼짐", "🟢", "🔴"))
    for title in ("■ 운용 개시 및 종료", "■ 포트폴리오 및 현황 조회", "■ 포드 편성", "■ 리스크 통제 및 비상 조치"):
        assert title in texts[0]
    assert "-2.8% ($28.00)" in texts[2] and "손절가 $95.00 / 체결가 $94.90" in texts[-1] and "-$10.20" in texts[-1]


def test_site_lists_local_and_tailscale(monkeypatch, tmp_path):
    import types
    import services
    monkeypatch.setattr(services, "DATA", tmp_path)
    (tmp_path / "dashboard_hosts.txt").write_text("qta.tail1234.ts.net\n")
    text = tg.start_site(runner=lambda *a, **k: types.SimpleNamespace(returncode=0))
    assert "http://127.0.0.1:8501" in text and "https://qta.tail1234.ts.net/" in text and "주인님" in text


def test_exit_rules():
    day = NOW.date()
    for mode in ("beast", "scalp", "long", None):                 # 옛 태그와 무관하게 같은 규칙
        pos = {"mode": mode, "avg_price": 100, "stop_loss": 97, "target": 110, "opened": day.isoformat()}
        assert session.exit_reason(pos, 96, 100, 100, day) == "손절"
        assert session.exit_reason(pos, 111, 111, 100, day).startswith("익절")
        assert session.exit_reason(pos, 101.5, 103, 4, day) is None            # 당일 강제 청산·고점 추적 없음
        assert "7일" in session.exit_reason({**pos, "opened": "2026-01-01"}, 100, 100, 100, day)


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
    s = {"mode": "beast", "rounds": 0, "last_round_ts": 0}        # 옛 session.json 도 오류 없이 읽는다
    assert session.due_round(10_000, s, False)
    s = {"mode": "beast", "rounds": 1, "last_round_ts": 10_000}
    assert not session.due_round(10_000 + 29 * 60, s, True) and session.due_round(10_000 + 31 * 60, s, True)
    assert not session.due_round(10_000 + 89 * 60, s, False) and session.due_round(10_000 + 91 * 60, s, False)
    assert not session.due_round(10_000 + 91 * 60, {**s, "locked": True}, False)
    assert not session.due_round(10 ** 9, {**s, "rounds": 4}, True)


def test_exits_sell_and_journal(monkeypatch):
    state = common.default_state(1000)
    state["positions"] = {"AAA": {"qty": 1, "avg_price": 100, "stop_loss": 95, "mode": "beast", "opened": NOW.date().isoformat()}}
    state["cash_usd"] = 900
    monkeypatch.setattr(common, "load_state", lambda path=None: json.loads((common.DATA / "s.json").read_text()))
    monkeypatch.setattr(common, "save_state", lambda s, path=None: (common.DATA / "s.json").write_text(json.dumps(s)))
    common.save_state(state)
    out = session.run_exits({"AAA": 94.0}, {}, NOW)
    assert out[0]["why"] == "손절" and not common.load_state()["positions"] and tj.load(tj.trade_date())[0]["side"] == "SELL"


def test_breaker_keeps_selling_after_recovery_and_relaunches_to_liquidate(monkeypatch):
    state = common.default_state(1000)
    state["positions"] = {"BBB": {"qty": 1, "avg_price": 100, "stop_loss": 50, "opened": NOW.date().isoformat()}}
    monkeypatch.setattr(common, "load_state", lambda path=None: json.loads((common.DATA / "s.json").read_text()))
    monkeypatch.setattr(common, "save_state", lambda s, path=None: (common.DATA / "s.json").write_text(json.dumps(s)))
    common.save_state(state)
    session.write(active=True, mode="beast", start_equity=1000, breaker=True)       # 당일 수익률은 손실 한도 밖으로 회복
    out = session.run_exits({"BBB": 100.0}, {}, NOW)
    assert out and out[0]["why"].startswith("손실 차단기")

    monkeypatch.setattr(common, "load_env", lambda: None)
    monkeypatch.setattr(session, "halted_today", lambda now=None: True)
    monkeypatch.setattr(session, "is_active", lambda: False)
    monkeypatch.setattr(session, "market_open_local", lambda now=None: (False, "휴장일"))
    common.save_state(state)                                                        # 보유분이 남아 있으면 차단 거부가 아니라 다음 검사로 간다
    with pytest.raises(ValueError, match="휴장"):
        session.launch()
    common.save_state({**state, "positions": {}, "futures": [{"symbol": "ES", "side": "BUY"}]})     # 선물만 남아도 청산하러 켠다
    with pytest.raises(ValueError, match="휴장"):
        session.launch()
    common.save_state({**state, "positions": {}})
    with pytest.raises(ValueError, match="차단기"):
        session.launch()


def test_loss_review_runs_once_per_breaker_day(monkeypatch):
    monkeypatch.setattr(session, "halted_today", lambda now=None: True)
    monkeypatch.setattr(session.usage, "check", lambda now: None)
    monkeypatch.setattr(session.log_step, "stage", lambda *a, **k: None)
    monkeypatch.setattr(session, "run_chief", lambda *a: True)
    session.save_json(common.DATA / "breaker_day.json", {"date": "2026-11-25", "return": -0.03})
    assert session.loss_review() and not session.loss_review()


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
    assert "[스윙]" in text and text.count("[스윙]") == 2 and "예상 매도" in text and "눌림목 반등" in text and "12-02" in text
    assert "BlackRock" not in text and len(text) < 4000
    assert "QUANT TRADE AGENT · 일일 운용 보고서" in text and "손실 예산 -2.8%" in text and "이익 목표 +5.0%" in text
    assert "손절 $95.00 · 목표 $105.00" in text and "손절 미설정 · 목표 미설정" in text and "무효화 조건: 미설정" in text
    assert "실현손익          체결 없음" in text and "집행 품질(TCA)    체결 없음" in text and "운용 pod 자료 없음" in text
    fill = [{"side": "BUY", "ticker": "KO", "qty": 1, "price": 98.0}]
    traded = letter.build(state, {}, {"start_equity": 1000}, fill, pod="micro", tca_rows=[{"total_tca_bps": 4.0}])
    assert "평균 +4.0bps (1건)" in traded and "운용 pod 단타" in traded and "국면 미설정 · VIX 미설정" in traded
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
    _fake_mod(monkeypatch, "institutional_report", deliver=lambda date=None, send=True, narrative=False, **k: calls.append(f"deliver:{send}:{narrative}") or [])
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


def _finalize_box(monkeypatch, deliver, script_ok):
    calls = []
    monkeypatch.setattr(session, "notify", lambda *a, **k: None)
    monkeypatch.setattr(session.log_step, "stage", lambda *a, **k: None)
    monkeypatch.setattr(session, "_calibrate_step", lambda: None)
    _fake_mod(monkeypatch, "institutional_report", deliver=deliver)
    session.write(active=True, mode="beast", start_equity=1000, report_date=None)
    return calls, (lambda *a, **k: calls.append(a[0]) or (script_ok if a[0] == "send_telegram.py" else True))


def test_report_date_only_after_real_delivery(monkeypatch):
    def unsent(date=None, send=True, narrative=False, send_fn=None, **k):
        return ["r.xlsx"]                                                 # 파일은 만들었지만 요약 전송 실패(예외를 삼킴)
    calls, script = _finalize_box(monkeypatch, unsent, script_ok=False)
    session.finalize("정규장 마감", script=script)
    assert "send_telegram.py" in calls and session.read().get("report_date") is None      # 폴백도 실패: 기록 안 함
    calls, script = _finalize_box(monkeypatch, unsent, script_ok=True)
    session.finalize("정규장 마감", script=script)
    assert session.read().get("report_date")                              # 폴백 성공: 기록


def test_same_day_report_deduped_for_any_reason(monkeypatch):
    sent = []

    def ok(date=None, send=True, narrative=False, send_fn=None, **k):
        send_fn("요약")                                                   # 가짜 send_telegram 으로 실제 전송 성공
        sent.append(1)
        return ["r.xlsx"]
    _fake_mod(monkeypatch, "send_telegram", send_telegram=lambda text: 1)
    calls, script = _finalize_box(monkeypatch, ok, script_ok=True)
    session.finalize("정규장 마감", script=script)
    assert session.read().get("report_date") and sent == [1]
    session.write(active=True)
    session.finalize("일일 손실 한도", script=script)                    # 다른 사유라도 같은 날 두 번 보내지 않는다
    assert sent == [1] and "send_telegram.py" not in calls


def test_breaker_flattens_futures_after_recovery_and_keeps_session_alive(monkeypatch):
    import futures_book
    state = common.default_state(1000)
    state["futures"] = [{"symbol": "MNQ"}]
    seen = {}
    monkeypatch.setattr(common, "is_paper", lambda: True)
    monkeypatch.setattr(common, "load_state", lambda path=None: state)
    monkeypatch.setattr(common, "save_state", lambda s, path=None: None)
    monkeypatch.setattr(session, "yahoo_prices", lambda syms: {})
    monkeypatch.setattr(session, "falsified", lambda *a: {})
    monkeypatch.setattr(session, "day_return", lambda *a: -0.01)      # 손실 한도 밖으로 회복
    monkeypatch.setattr(futures_book, "guard_cycle", lambda st, p, day_ret, br, d: seen.update(r=day_ret <= -br) or [])
    session.write(active=True, start_equity=1000, breaker=True)
    session.run_futures(NOW)
    assert seen["r"] and session.holding(state) and not session.holding({"positions": {}, "futures": []})


def test_run_loop_waits_until_futures_are_flat_after_breaker(monkeypatch):
    state = common.default_state(1000)
    state["futures"] = [{"symbol": "MNQ"}]
    passes, reviews, reasons = [], [], []

    def close_on_second_pass(now):
        passes.append(1)
        if len(passes) == 2:
            state["futures"] = []
        return []
    for name in ("load_env", "save_state"):
        monkeypatch.setattr(common, name, lambda *a, **k: None)
    monkeypatch.setattr(common, "is_paper", lambda: True)
    monkeypatch.setattr(common, "load_state", lambda path=None: state)
    monkeypatch.setattr(common, "equity", lambda *a: 1000.0)
    for name in ("_script", "notify", "open_notice", "breaker_notice"):
        monkeypatch.setattr(session, name, lambda *a, **k: "")
    for name in ("new_cycle", "stage", "say", "save_json"):
        monkeypatch.setattr(session.log_step, name, lambda *a, **k: None)
    monkeypatch.setattr(session, "halted_today", lambda now=None: True)
    monkeypatch.setattr(session, "market_open_local", lambda now=None: (True, ""))
    monkeypatch.setattr(session, "close_time", lambda d: NOW + timedelta(hours=1))
    monkeypatch.setattr(session, "fetch_prices", lambda *a: {})
    monkeypatch.setattr(session, "run_exits", lambda *a, **k: [])
    monkeypatch.setattr(session, "run_futures", close_on_second_pass)
    monkeypatch.setattr(session, "day_return", lambda *a: -0.01)
    monkeypatch.setattr(session.shadow, "load", lambda: {"positions": {}})
    monkeypatch.setattr(session.shadow, "exits", lambda *a: [])
    monkeypatch.setattr(session.modes, "get_pod", lambda: "omni")
    monkeypatch.setattr(session, "loss_review", lambda: reviews.append(1))
    monkeypatch.setattr(session, "finalize", lambda reason, *a, **k: reasons.append(reason))
    import toss_api_client
    monkeypatch.setattr(toss_api_client, "TossClient", lambda **k: None)
    session.run(sleep=lambda s: None, now_fn=lambda: NOW)
    assert len(passes) == 2 and reviews == [1] and reasons == ["손실 차단"]


def test_breaker_day_is_saved_before_session_flag(monkeypatch):
    state = common.default_state(1000)
    monkeypatch.setattr(common, "load_state", lambda path=None: state)
    monkeypatch.setattr(common, "save_state", lambda s, path=None: None)
    session.write(active=True, mode="beast", start_equity=2000, breaker=False)     # 당일 -50%

    def boom(**kw):
        raise RuntimeError("crash")
    monkeypatch.setattr(session, "write", boom)
    with pytest.raises(RuntimeError):
        session.run_exits({}, {}, NOW)
    assert session.halted_today(NOW)
