import json
import logging
import socket
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import institutional_report as ir  # noqa: E402
import llm_router  # noqa: E402
import send_telegram  # noqa: E402
from quant_core import stat_econometrics as se  # noqa: E402


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network call")
    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(socket, "create_connection", boom)


METRICS = {"perf": {"day": 0.0123, "nav": 10234.56, "mdd": -0.0456, "n_days": 30}, "trades": {"win_rate": 0.6667}, "limits": {"daily_loss_budget": 0.028}}


def test_guard_accepts_listed_numbers_and_rounding():
    ok, bad = ir.verify_narrative_numbers("전일 대비 +1.23%, 순자산 $10,234.56, 최대 낙폭 -4.56%, 일 손실 예산 -2.8% 입니다. (2026-03-10 기준)", METRICS)
    assert ok and bad == []
    ok, _ = ir.verify_narrative_numbers("전일 대비 1.2%, 순자산 $10,235, 승률 67%, 낙폭 4.6%, 거래일 30일", METRICS)     # 표기 자릿수만큼 반올림 허용
    assert ok


def test_guard_rejects_hallucinated_numbers():
    ok, bad = ir.verify_narrative_numbers("전일 대비 +1.23%이며 샤프는 2.5, 순자산 $12,000, 승률 67.5%입니다.", METRICS)
    assert not ok and set(bad) == {"2.5", "$12,000", "67.5%"}
    assert not ir.verify_narrative_numbers("낙폭 -4.9%", METRICS)[0]          # 반올림 허용오차 밖


def _daily():
    nav = [{"date": f"2026-03-{i + 1:02d}", "equity": 1000 + 3 * i} for i in range(10)]
    return ir.build_daily("2026-03-10", {"cash_usd": 1000, "positions": {}}, nav, [], {})


def test_narrative_ok_is_inserted_and_prompt_has_only_metrics():
    d, seen = _daily(), []
    day = ir.pct(d["perf"]["day"])

    def router(task, prompt):
        seen.append((task, prompt))
        return {"ok": True, "text": f"리스크를 먼저 말씀드리면 일 손실 예산 2.8% 안에서 전일 대비 {day} 입니다."}
    ir.apply_narrative(d, router)
    assert seen[0][0] == "report_ko" and "지표 JSON" in seen[0][1] and "positions" not in seen[0][1]
    assert d["narrative"]["status"] == "ok" and "LP 논평" in ir.render_markdown(d)


def test_narrative_hallucination_falls_back_and_logs(caplog):
    d = _daily()
    with caplog.at_level(logging.WARNING, logger="institutional_report"):
        ir.apply_narrative(d, lambda t, p: {"ok": True, "text": "수익률 77.77% 를 기록했습니다."})
    md = ir.render_markdown(d)
    assert d["narrative"]["status"] == "fallback" and "서사 폴백" in md and "77.77%" in md and "LP 논평" not in md
    assert any("서사 폴백" in r.message for r in caplog.records)


def test_narrative_router_failure_and_missing_chain_fall_back(monkeypatch):
    d = _daily()

    def boom(*a):
        raise RuntimeError("down")
    ir.apply_narrative(d, boom)
    assert d["narrative"]["status"] == "fallback" and "RuntimeError" in d["narrative"]["reason"]
    d2 = _daily()
    monkeypatch.setattr(llm_router, "CHAINS", {})                  # report_ko 사슬이 없으면 route 가 예외 -> 폴백
    ir.apply_narrative(d2)
    assert d2["narrative"]["status"] == "fallback" and "서사 폴백" in ir.render_markdown(d2)
    d3 = _daily()
    ir.apply_narrative(d3, lambda t, p: {"ok": False, "text": ""})
    assert d3["narrative"]["status"] == "fallback"
    assert "report_ko" in __import__("importlib").reload(llm_router).CHAINS


def test_evt_delegates_to_stat_econometrics(monkeypatch):
    r = np.random.default_rng(3).standard_t(3, 300) * 0.01
    calls = []
    real = se.evt_var_es
    monkeypatch.setattr(se, "evt_var_es", lambda *a, **k: calls.append(1) or real(*a, **k))
    e = ir.evt_cvar(r)
    assert calls and e and e["es"] >= e["var"] > 0
    assert ir.evt_cvar(r[:50]) is None and ir.evt_cvar(np.zeros(300)) is None   # 표본 부족·퇴화 -> 산출불가


def test_pnl_bridge_partial_fee_assumption_is_stated():
    trades = [{"ticker": "A", "realized_pnl": 20.0, "fee": 1.0}, {"ticker": "A", "realized_pnl": -5.0}]
    d = ir.build_daily("2026-03-10", {"cash_usd": 1, "positions": {"A": {"qty": 2, "avg_price": 10.0}}, "last_prices": {"A": 11.0}},
                       [1000, 1010], trades, {})
    b = d["pnl_bridge"]
    assert b["net"] == pytest.approx(15 + 2) and b["gross"] == pytest.approx(15 + 1 + 2) and b["fee_coverage"] == "partial"
    assert b["net_pct"] == pytest.approx(0.017)
    md = ir.render_markdown(d)
    assert "부분적" in md and "realized_pnl 은 수수료 차감 후" in md


# ---------------------------------------------------------------- 데이터 디렉터리 격리
def _setup(tmp_path, monkeypatch, n=30, spy_from=0, hist=None):
    monkeypatch.setattr(ir, "DATA", tmp_path)
    rng = np.random.default_rng(5)
    r = rng.normal(0.001, 0.01, n)
    e, q, s = 1000.0, 600.0, 500.0
    rows = []
    for i in range(n):
        row = {"date": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}", "equity": e, "qqq": q, "rules": e}
        if i >= spy_from:
            row["spy"] = s
        rows.append(row)
        e, q, s = e * (1 + r[i]), q * (1 + r[i] * 0.8), s * (1 + r[i] * 0.5)
    (tmp_path / "scorecard.json").write_text(json.dumps(rows), encoding="utf-8")
    if hist is not None:
        (tmp_path / "telemetry_history.jsonl").write_text("\n".join(json.dumps(h) for h in hist), encoding="utf-8")
    return rows


def test_spy_backward_compat_and_new_rows(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, spy_from=10)                       # 앞 10행은 spy 없음
    nav, bm, _ = ir._inputs("2026-12-31", "paper")
    assert bm["SPY"][0] is None and bm["SPY"][-1] is not None
    d = ir.build_daily("2026-12-31", {}, nav, [], bm)
    assert d["benchmarks"]["SPY"]["excess"] is None and "SPY 대비 초과수익" in ir.render_markdown(d)
    _setup(tmp_path, monkeypatch, spy_from=0)
    nav, bm, _ = ir._inputs("2026-12-31", "paper")
    d = ir.build_daily("2026-12-31", {}, nav, [], bm)
    assert d["benchmarks"]["SPY"]["excess"] is not None


def test_multi_day_telemetry_history_feeds_weekly_and_monthly(tmp_path, monkeypatch):
    hist = [{"date": f"2026-02-{i:02d}", "regime_posterior": {"BULL": 0.7, "BEAR_CRASH": 0.3} if i < 4 else {"BEAR_CRASH": 0.8, "BULL": 0.2},
             "model_scores": {"hmm": {"brier": 0.30 - 0.01 * i}}} for i in range(1, 8)]
    hist.append({"date": "2099-01-01", "regime_posterior": {"BULL": 1.0}})                 # 미래 줄은 무시
    _setup(tmp_path, monkeypatch, hist=hist)
    m, files = ir._build_period_report("weekly", "2026-02-07", "paper", False, None, tmp_path / "out")
    md = Path(files[0]).read_text(encoding="utf-8")
    assert "전환" in md and "국면 전환 1회" in md and "BEAR_CRASH 20%" in md
    assert "관측일수" in md and "| hmm | 0.2700 | 0.2300 | 0.2300 | 0.2700 | 5 | 개선 |" in md      # 최근 5일(03~07)
    assert "<svg" in Path(files[1]).read_text(encoding="utf-8")
    assert m["regime_transitions"] == 1
    monkeypatch.setattr(ir, "DATA", tmp_path / "empty")
    (tmp_path / "empty").mkdir()
    _, files2 = ir._build_period_report("monthly", "2026-02-07", "paper", False, None, tmp_path / "out2")
    assert "자료 없음" in Path(files2[0]).read_text(encoding="utf-8")


# ---------------------------------------------------------------- deliver
def test_week_and_month_close_rules():
    assert ir.is_week_close("2026-03-06") and not ir.is_week_close("2026-03-05") and not ir.is_week_close("2026-03-07")
    assert ir.is_week_close("2026-12-24") and not ir.is_week_close("2026-12-25")             # 크리스마스(금) 휴장 -> 목요일이 주 마감
    assert ir.is_month_close("2026-12-31") and not ir.is_month_close("2026-12-30")
    assert ir.is_month_close("2026-10-30") and not ir.is_month_close("2026-10-29")           # 31일이 토요일
    assert date(2026, 12, 16).weekday() == 2 and not ir.is_week_close("2026-12-16")


def test_deliver_sends_summary_and_attachments_by_close_day(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, n=40)
    texts, docs = [], []
    out = tmp_path / "rep"
    f = ir.deliver("2026-12-04", True, texts.append, doc_fn=lambda p, c="": docs.append(Path(p).name), outdir=out)       # 금요일
    names = sorted(Path(x).name for x in f)
    assert names == sorted(["2026-12-04_daily.md", "2026-12-04_daily.html", "2026-12-04_daily.xlsx", "2026-12-04_weekly.md", "2026-12-04_weekly.html"])
    assert len(texts) == 2 and len(texts[0].splitlines()) <= 14 and "주간 메모" in texts[0]
    for x in ("주인님", "기간 수익률", "MDD", "연율 변동성", "국면 전환", "표본 경고", "수익을 보장하지 않습니다"):
        assert x in texts[1]
    assert sorted(docs) == ["2026-12-04_daily.html", "2026-12-04_daily.xlsx", "2026-12-04_weekly.html"]
    texts.clear(), docs.clear()
    f = ir.deliver("2026-12-31", True, texts.append, doc_fn=lambda p, c="": docs.append(Path(p).name), outdir=out)
    assert any(x.endswith("monthly.html") for x in f) and "월간 서한" in texts[0]
    texts.clear(), docs.clear()
    f = ir.deliver("2026-12-16", True, texts.append, doc_fn=lambda p, c="": docs.append(1), outdir=out)               # 수요일: 일일만
    assert len(f) == 3 and len(docs) == 2
    texts.clear(), docs.clear()
    assert len(ir.deliver("2026-12-16", False, texts.append, doc_fn=lambda *a: docs.append(1), outdir=out)) == 3 and not texts and not docs


def test_deliver_failures_are_logged_not_raised(tmp_path, monkeypatch, caplog):
    _setup(tmp_path, monkeypatch, n=40)

    def boom(*a, **k):
        raise RuntimeError("secret-token-xyz")
    with caplog.at_level(logging.WARNING, logger="institutional_report"):
        f = ir.deliver("2026-12-16", True, boom, doc_fn=boom, outdir=tmp_path / "o")
    assert len(f) == 3 and "secret-token-xyz" not in caplog.text and "전송 실패" in caplog.text
    monkeypatch.setattr(ir, "build_daily", boom)
    assert ir.deliver("2026-12-16", True, boom, doc_fn=boom, outdir=tmp_path / "o2") == []


def test_deliver_narrative_uses_injected_router(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, n=40)
    f = ir.deliver("2026-12-16", False, narrative=True, router=lambda t, p: {"ok": True, "text": "수익률 99.9% 입니다."}, outdir=tmp_path / "o")
    md = next(Path(x) for x in f if x.endswith("_daily.md")).read_text(encoding="utf-8")
    assert "서사 폴백" in md


# ---------------------------------------------------------------- HTML
def test_html_is_self_contained_with_svg_and_escaped(tmp_path, monkeypatch):
    nav = [{"date": f"2026-03-{i + 1:02d}", "equity": 1000 + 7 * np.sin(i) + i} for i in range(25)]
    tel = {"regime_posterior": {"BULL": 0.6, "SIDEWAYS": 0.4}}
    d = ir.build_daily("2026-03-25", {"cash_usd": 1, "positions": {"X": {"qty": 1, "avg_price": 5, "falsification_trigger": "<script>alert(1)</script>"}}},
                       nav, [], {}, tel)
    h = ir.render_html(d)
    assert h.count("<svg") == 3 and "@media print" in h and "break-before:page" in h and 'class="kpi' in h
    assert "http://" not in h and "https://" not in h and "<script" not in h and "&lt;script&gt;" in h
    assert "nan" not in h.lower().replace("mono", "") or "NaN" not in h
    m = ir.build_weekly_memo("2026-03-25<b>", nav, [{"date": "a", "regime_posterior": {"BULL": 0.6}}, {"date": "b", "regime_posterior": {"BEAR_CRASH": 0.8}}])
    hp = ir.render_period_html(m)
    assert hp.count("<svg") == 3 and "http" not in hp and "&lt;b&gt;" in hp


def test_svg_only_uses_finite_coordinates():
    assert ir._svg_line([1.0, float("nan"), float("inf")], "x") == ""
    s = ir._svg_line([1.0, float("nan"), 3.0, 2.0], "<x>")
    assert "nan" not in s.lower() and "inf" not in s.lower() and "&lt;x&gt;" in s
    assert ir._svg_hbars([("A", float("nan"))], "x") == "" and "inf" not in ir._svg_hbars([("A", 5)], "x")
    with pytest.raises(ValueError):
        ir._c(float("nan"))


# ---------------------------------------------------------------- send_document
def test_send_document_uses_html_mimetype_and_hides_token(tmp_path, monkeypatch):
    monkeypatch.setattr(send_telegram, "load_env", lambda *a, **k: None)
    f = tmp_path / "a.html"
    f.write_text("<p>x</p>", encoding="utf-8")
    seen = {}

    class R:
        status_code = 200
        text = ""

        def json(self):
            return {"ok": True, "result": {"document": {"file_name": "a.html"}}}

    class S:
        def post(self, url, data=None, files=None, timeout=None):
            seen.update(url=url, data=data, ctype=files["document"][2])
            return R()
    send_telegram.send_document(f, "cap", token="T", chat_id="1", session=S())
    assert seen["ctype"] == "text/html" and seen["data"]["chat_id"] == "1"
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    with pytest.raises(RuntimeError) as ei:
        send_telegram.send_document(f, token="T", chat_id="", session=S())
    assert "T" not in str(ei.value).replace("텔레그램", "")
