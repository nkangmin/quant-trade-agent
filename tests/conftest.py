import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import log_step  # noqa: E402
import modes  # noqa: E402
import trade_journal  # noqa: E402


@pytest.fixture(autouse=True)
def _legacy_two_vendor_fusion(monkeypatch):
    """런타임 기본은 SOLO_CLAUDE=1. 기존 2사 융합 시험은 이 고정값으로 돌고, SOLO 시험은 개별로 켠다."""
    monkeypatch.setenv("SOLO_CLAUDE", "0")


@pytest.fixture(autouse=True)
def _isolate_mode_files(tmp_path, monkeypatch):
    """테스트가 사용자의 실제 모드·후보 파일을 읽거나 쓰지 않게 한다. 모드 파일이 없으면 기본값(long)이다."""
    for name, filename in (("MODE_FILE", "mode.json"), ("DYNAMIC_FILE", "universe_dynamic.json"),
                           ("BRIEF_FILE", "mode_brief.md"), ("PLAYBOOK_FILE", "mode_playbook.md")):
        monkeypatch.setattr(modes, name, tmp_path / filename)


@pytest.fixture(autouse=True)
def _isolate_journal(tmp_path, monkeypatch):
    """테스트의 가짜 체결이 실제 매매일지에 섞이지 않게 한다."""
    monkeypatch.setattr(trade_journal, "log_path", lambda: tmp_path / "trade_log.jsonl")


@pytest.fixture(autouse=True)
def _isolate_run_logs(tmp_path, monkeypatch):
    """테스트(특히 preflight)가 사용자의 대화·진행·판단 기록을 비우지 않게 한다."""
    for name, filename in (("CHAT", "chat_log.json"), ("STAGE", "run_status.json"), ("DEBATE", "debate_log.json")):
        monkeypatch.setattr(log_step, name, tmp_path / filename)
    if "preflight" in sys.modules:
        monkeypatch.setattr(sys.modules["preflight"], "DATA", tmp_path)


@pytest.fixture(autouse=True)
def _no_fees(monkeypatch):
    """기존 체결 테스트는 비용 없이 계산한다. 비용은 전용 테스트에서 켠다."""
    import fees
    monkeypatch.setattr(fees, "rates", lambda: {k: 0.0 for k in fees.DEFAULTS})


@pytest.fixture(autouse=True)
def _isolate_session(tmp_path, monkeypatch):
    """진행 중인 실제 세션이 테스트 결과를 바꾸거나, 테스트가 세션 파일을 쓰지 않게 한다."""
    import session
    monkeypatch.setattr(session, "FILE", tmp_path / "session.json")
    monkeypatch.setattr(session, "WATCH_DIR", tmp_path / "watch")
    import usage
    monkeypatch.setattr(usage, "cache", lambda: tmp_path / "usage.json")
    monkeypatch.setattr(usage, "DATA", tmp_path)          # llm_usage.json·gemini_daily_calls.json 도 임시 폴더로


@pytest.fixture(autouse=True)
def _no_real_helpers(monkeypatch):
    """테스트가 코덱스·안티그래비티(외부 서비스)를 실제로 부르거나 뒤에서 띄우지 않게 한다."""
    import antigravity_team
    import codex_team
    import session
    import usage_board
    monkeypatch.setattr(usage_board, "refresh_if_stale", lambda now=None, start=None, _real=usage_board.refresh_if_stale:
                        _real(now, start) if start else False)
    monkeypatch.setattr(codex_team, "binary", lambda: None)
    monkeypatch.setattr(antigravity_team, "agy_binary", lambda: None)
    for name in ("collect_in_background", "translate_in_background", "scan_in_background"):
        real = getattr(session, name)
        monkeypatch.setattr(session, name, lambda popen=None, _real=real: _real(popen) if popen else False)


@pytest.fixture(autouse=True)
def _isolate_shadow(tmp_path, monkeypatch):
    """테스트가 실제 그림자 장부·성적표·실험 기록을 바꾸지 않게 한다."""
    import experiments
    import scorecard
    import shadow
    monkeypatch.setattr(shadow, "path", lambda: tmp_path / "shadow_state.json")
    monkeypatch.setattr(scorecard, "path", lambda: tmp_path / "scorecard.json")
    monkeypatch.setattr(experiments, "path", lambda: tmp_path / "experiments.jsonl")


@pytest.fixture(autouse=True)
def _no_real_fallback_prices(monkeypatch):
    """테스트가 야후 시세를 실제로 부르지 않게 한다."""
    import session
    session._yahoo_cache.clear()
    real = session.yahoo_prices
    monkeypatch.setattr(session, "yahoo_prices", lambda symbols, ticker=None: real(symbols, ticker) if ticker else {})


@pytest.fixture(autouse=True)
def _isolate_futures_market(monkeypatch):
    """선물 장부 테스트가 실제 market_meta(없으면 BEAR_CRASH)에 좌우되지 않게 한다."""
    import futures_book
    monkeypatch.setattr(futures_book, "load_market", lambda: {"regime": "BULL_TREND"})


@pytest.fixture(autouse=True)
def _isolate_free_data(tmp_path, monkeypatch):
    """테스트가 실제 공개 자료 파일(거래정지 등)에 좌우되지 않게 한다."""
    import free_data
    monkeypatch.setattr(free_data, "path", lambda: tmp_path / "free_data.json")



@pytest.fixture(autouse=True)
def _isolate_watchdog_alerts(monkeypatch):
    """감시 경보가 실제 data/watchdog_alerts.json 에 섞이지 않게 한다(DATA 를 바꾼 테스트만 기록)."""
    import common
    import falsification_watchdog as wd
    real_data, record = common.DATA, wd.record
    monkeypatch.setattr(wd, "record", lambda alerts: record(alerts) if common.DATA != real_data else None)
