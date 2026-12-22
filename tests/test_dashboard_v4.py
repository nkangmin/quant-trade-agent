"""M17 Quant Trade Agent: /api/doctor · /api/pods · /api/report_preview · rehearsal/pod 명령 · 화면 계약."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dashboard  # noqa: E402
import modes  # noqa: E402
import research_view  # noqa: E402
import web_control as wc  # noqa: E402
from test_dashboard import data_dir  # noqa: E402,F401
from test_dashboard_v3 import WEB, authed, get, locked, seed  # noqa: E402,F401


def test_new_endpoints_require_login(locked):
    for p in ("/api/doctor", "/api/pods", "/api/report_preview?name=2026-12-01_daily.html"):
        assert get(locked, p)[0] == 401


def test_report_preview_html_only_and_sandboxed(authed):
    port, d = authed
    seed(d)
    st, h, raw = get(port, "/api/report_preview?name=2026-12-01_daily.html")
    assert st == 200 and h["Content-Type"].startswith("text/html")
    csp = h["Content-Security-Policy"]
    assert "sandbox" in csp and "default-src 'none'" in csp and "script" not in csp
    assert h["X-Frame-Options"] == "SAMEORIGIN"
    for bad in ("2026-12-01_daily.md", "2026-12-01_daily.xlsx", "../secret.md", "..%2Fsecret.md", "%2Fetc%2Fpasswd",
                "notes.txt", "", "nonexistent.html", "2026-12-01_daily.html%00.txt", "..%5Csecret.md"):
        assert get(port, "/api/report_preview?name=" + bad)[0] == 404, bad
    # 기존 /api/report 는 그대로 평문
    st, h, _ = get(port, "/api/report?name=2026-12-01_daily.html")
    assert st == 200 and h["Content-Type"].startswith("text/plain")


def test_main_page_allows_only_same_origin_frames(authed):
    port, _ = authed
    st, h, _ = get(port, "/")
    assert "frame-src 'self'" in h["Content-Security-Policy"] and h["X-Frame-Options"] == "DENY"


def test_doctor_is_cached_and_scrubbed(authed, monkeypatch):
    port, _ = authed
    monkeypatch.setattr(wc, "doctor_status", lambda force=False: {
        "ts": "t", "running": False, "error": None,
        "rows": [["PASS", "키 설정", "있음"], ["ACTION", "토스", "로그인 필요"], ["BOGUS", "x", "y"], "junk"]})
    st, _, raw = get(port, "/api/doctor")
    js = json.loads(raw)
    assert st == 200 and js["counts"] == {"PASS": 1, "WARN": 1, "ACTION": 1} and len(js["rows"]) == 3


def test_doctor_status_never_blocks(monkeypatch):
    started = []
    monkeypatch.setattr(wc.threading, "Thread", lambda target, daemon: type("T", (), {"start": lambda self: started.append(1)})())
    monkeypatch.setattr(wc, "_doctor", {"ts": None, "rows": None, "running": False, "error": None, "_at": 0.0})
    d = wc.doctor_status()
    assert d["running"] is True and started == [1] and "_at" not in d
    wc.doctor_status()
    assert started == [1]          # 실행 중이면 다시 띄우지 않는다


def test_pods_payload(authed):
    port, d = authed
    (d / "pod_allocation.json").write_text(json.dumps({"ts": "t", "weights": {"micro": 0.3, "shield": 0.2, "bad": "x"},
                                                        "regime": {"BULL": 0.7}, "reasons": ["r"], "api_token": "zz"}))
    st, _, raw = get(port, "/api/pods")
    js = json.loads(raw)
    assert st == 200 and [p["key"] for p in js["pods"]] == sorted(modes.PODS, key=lambda k: modes.PODS[k]["id"])
    assert js["allocation"]["weights"] == {"micro": 0.3, "shield": 0.2} and abs(js["allocation"]["cash"] - 0.5) < 1e-9
    assert "CME" in js["coverage"] and "macro" in js["coverage"]["CME"]
    assert "zz" not in raw.decode()
    br = js["broker"]
    if br:   # 대시보드는 .env 를 읽지 않으므로 모의/실전 판단값은 비운다
        assert br["equities"].get("paper") is None and br["futures"].get("can_send") is None


def test_rehearsal_and_pod_commands(monkeypatch, tmp_path):
    for k in ("JOB_FILE", "JOB_LOG", "ACTION_LOG"):
        monkeypatch.setattr(wc, k, tmp_path / k)
    monkeypatch.setattr(wc, "DATA", tmp_path)
    calls = []
    monkeypatch.setattr(wc, "_spawn", lambda kind, label, cmd, needle, env=None: calls.append((kind, cmd)))
    wc.run("rehearsal", {}, "u")
    assert calls[0][0] == "rehearsal" and calls[0][1][-2:] == ["scripts/doctor_v3.py", "rehearsal"]
    assert "--live-llm" not in calls[0][1]
    set_calls = []
    monkeypatch.setattr(wc, "_alive", lambda: False)
    monkeypatch.setattr(wc.modes, "set_pod", lambda p: set_calls.append(p) or p)
    monkeypatch.setattr(wc.modes, "write_brief", lambda m: None)
    ran = []
    monkeypatch.setattr(wc, "_py", lambda *a, **k: ran.append([a[0].rsplit("/", 1)[-1], *a[1:]]) or "")
    assert "방어" in wc.run("pod", {"pod": "5"}, "u") and set_calls == ["shield"]
    assert ran == [["pod_engines.py", "scan"], ["engine.py", "plan"]]       # 엔진은 바로 새 pod 로
    calls.clear()
    monkeypatch.setattr(wc, "_alive", lambda: False)
    wc.run("pod", {"pod": "5"}, "u")
    runner = calls[0][1][-1]
    assert calls[0][0] == "refresh" and runner.index("pod_engines.py scan") < runner.index("engine.py plan")

    def boom(*a, **k):
        raise wc.Refused("x")
    monkeypatch.setattr(wc, "_py", boom)
    assert "갱신에 실패" in wc.run("pod", {"pod": "5"}, "u")
    with pytest.raises(wc.Refused):
        wc.run("pod", {"pod": "nope"}, "u")
    (tmp_path / "session.json").write_text(json.dumps({"active": True}))
    with pytest.raises(wc.Refused):
        wc.run("pod", {"pod": "micro"}, "u")


def test_alpha_lab_not_run_and_ran(tmp_path):
    a = research_view.alpha_lab(tmp_path)
    assert a["ran"] is False and a["label"] == "미실행"
    assert research_view.build(tmp_path)["alpha_lab"]["label"] == "미실행"
    (tmp_path / "data" / "research").mkdir(parents=True)
    (tmp_path / "data" / "research" / "alpha_lab_v3_result.json").write_text(json.dumps({"ts": "t", "limitations": ["생존 편향"],
        "hypotheses": {"H0010": {"hid": "H0010", "name": "n", "primary_stats": {"net_1x": {"cagr": 0.05, "sharpe": float("nan")}},
                                 "cpcv_excess_tbill": {"path_sharpe_mean": 0.3}, "gauntlet": {"passed": False, "reasons": ["dsr"], "reused_previous": True}},
                       "H0014": {"hid": "H0014", "reason": "자료 없음"}}}))
    a = research_view.alpha_lab(tmp_path)
    r = a["rows"][0]
    assert a["ran"] and r["cagr"] == 0.05 and r["sharpe"] is None and r["passed"] is False and r["holdout_reused"] is True
    assert r["cpcv_sharpe"] == 0.3 and a["rows"][1]["note"] == "자료 없음"


def test_pod_selector_is_primary_and_mode_selector_is_gone():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert 'id="modeSel"' not in html and 'mode-legacy' not in html
    assert 'id="modeSum"' in html


def test_frontend_has_four_workspaces_and_stays_safe():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    js = (WEB / "app.js").read_text(encoding="utf-8")
    for label in ("운용 데스크", "AI 메시", "리서치·보고서", "알파 랩", "제어 및 진단 센터", "AI 인지 스트림"):
        assert label in html
    for i in ("feed", "tabTrade", "tabDev", "podSel", "podAlloc", "beliefStream", "alphaLab", "repList", "repView",
              "docRows", "sysPods", "rehearsalBtn", "pageReports", "settingsDlg", "reports"):
        assert f'id="{i}"' in html, i
        assert f'$("{i}")' in js or f'"{i}"' in js, i
    assert 'setAttribute("sandbox", "")' in js and "/api/report_preview" in js
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "allow-scripts", "allow-same-origin"):
        assert bad not in js


@pytest.mark.parametrize("replay,busy", [(True, False), (False, True)])
def test_pod_change_refused_during_replay_or_other_job(monkeypatch, tmp_path, replay, busy):
    for k in ("JOB_FILE", "JOB_LOG", "ACTION_LOG"):
        monkeypatch.setattr(wc, k, tmp_path / k)
    monkeypatch.setattr(wc, "DATA", tmp_path)
    if replay:
        (tmp_path / "replay_active.json").write_text("{}")
    monkeypatch.setattr(wc, "_alive", lambda: busy)
    for name in ("set_pod", "write_brief"):
        monkeypatch.setattr(wc.modes, name, lambda *a: pytest.fail("pod 가 바뀜"))
    monkeypatch.setattr(wc, "_py", lambda *a, **k: pytest.fail("엔진 실행됨"))
    monkeypatch.setattr(wc, "_spawn", lambda *a, **k: pytest.fail("작업 실행됨"))
    with pytest.raises(wc.Refused):
        wc.run("pod", {"pod": "5"}, "u")
