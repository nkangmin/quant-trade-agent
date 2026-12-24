"""레드팀 거부는 집행 단계의 코드가 막는다."""
import json
from datetime import datetime, timedelta, timezone

import execute_order as ex


def _write(tmp_path, ts, red):
    doc = {"ts": ts.strftime("%Y-%m-%dT%H:%M:%SZ"), "symbols": {"AAPL": {"red_team": red}}}
    (tmp_path / "anip_brief.json").write_text(json.dumps(doc), encoding="utf-8")


def test_veto_blocks_buy_only(tmp_path):
    now = datetime.now(timezone.utc)
    buy, sell = [{"ticker": "AAPL", "side": "BUY"}], [{"ticker": "AAPL", "side": "SELL"}]
    assert ex.red_team_violations(buy, tmp_path) == []          # 파일 없음
    _write(tmp_path, now, "veto")
    assert ex.red_team_violations(buy, tmp_path)
    assert ex.red_team_violations(sell, tmp_path) == []
    _write(tmp_path, now, "ok")
    assert ex.red_team_violations(buy, tmp_path) == []
    _write(tmp_path, now - timedelta(days=6), "veto")           # 낡은 요약
    assert ex.red_team_violations(buy, tmp_path) == []


def test_corrupt_brief_blocks_buy(tmp_path):
    (tmp_path / "anip_brief.json").write_text("{", encoding="utf-8")
    assert ex.red_team_violations([{"ticker": "AAPL", "side": "BUY"}], tmp_path)


def test_pre_veto_survives_overwritten_brief(tmp_path):
    (tmp_path / "anip_pre.json").write_text(json.dumps({"_round": "r1", "_red_team": {"AAPL": {"veto": True}}}), encoding="utf-8")
    _write(tmp_path, datetime.now(timezone.utc), None)          # fuse 실패 행
    assert ex.red_team_violations([{"ticker": "aapl", "side": "buy"}], tmp_path)
    assert ex.red_team_violations([{"ticker": "MSFT", "side": "BUY"}], tmp_path) == []
