"""host_metrics 파서·집계·개인정보 제거, 32명 편성·텔레메트리 추가 항목. 외부 호출 없음."""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dashboard  # noqa: E402
import host_metrics as hm  # noqa: E402
from test_dashboard import data_dir  # noqa: E402,F401
from test_web_api_v6 import call, isolate, login, srv  # noqa: E402,F401

VM = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               1000.
Pages active:                            65536.
Pages wired down:                        32768.
Pages occupied by compressor:            32768.
"""


def fake_run(*cmd):
    table = {"hw.logicalcpu": "8\n", "hw.physicalcpu": "8\n", "hw.memsize": str(8 * 1024 ** 3), "vm.swapusage": "total = 2048.00M  used = 1.50G  free = 1.00M",
             "kern.memorystatus_vm_pressure_level": "2\n"}
    if cmd[0] == "sysctl":
        return table.get(cmd[-1])
    if cmd[0] == "vm_stat":
        return VM
    return None


def test_parsers():
    assert hm.parse_vm_stat(VM)["active"] == 65536 and hm.parse_vm_stat(VM)["page_size"] == 16384
    assert hm.parse_swap_mb("used = 512.00M") == 512.0 and hm.parse_swap_mb("junk") is None
    assert hm.parse_etime("1-02:03:04") == 93784 and hm.parse_etime("05:06") == 306 and hm.parse_etime("x") is None
    assert hm.parse_ps(" 12  3.5  2048 01:00\nbad line\n") == {12: {"cpu_pct": 3.5, "rss_mb": 2.0, "uptime_sec": 60}}
    assert hm.cpu_split((0, 0, 0, 0), (10, 4, 85, 1)) == (11.0, 4.0) and hm.cpu_split(None, None) == (None, None)


def test_cpu_memory():
    cpu, mem = hm.cpu_info(fake_run, lambda: (10.5, 4.5)), hm.memory_info(fake_run)
    assert cpu["percent"] == 15.0 and cpu["cores_logical"] == 8
    assert (mem["total_gb"], mem["used_gb"], mem["percent"]) == (8.0, 2.0, 25.0)
    assert mem["swap_used_mb"] == 1536.0 and mem["pressure"] == "주의"


def test_graceful_without_commands():
    none = lambda *c: None  # noqa: E731
    mem = hm.memory_info(none)
    assert mem["total_gb"] is None and mem["percent"] is None and mem["pressure"] is None
    assert hm.cpu_info(none, lambda: (None, None))["percent"] is None
    assert hm._run("no-such-command-xyz") is None


def test_process_totals():
    pids = {"dashboard": 11, "market_feed": 12}
    ps = lambda *c: "11 1.0 1024 00:10\n12 2.0 3072 00:20\n"  # noqa: E731
    out = hm.process_info(status=pids.get, run=ps)
    assert out["totals"] == {"running_count": 2, "total_count": 7, "cpu_pct": 3.0, "rss_mb": 4.0}
    idle = [i for i in out["items"] if not i["running"]]
    assert len(idle) == 5 and idle[0]["cpu_pct"] is None


def test_disk_and_dir_size(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "a").write_bytes(b"x" * 1024 * 1024)
    monkeypatch.setattr(dashboard, "DATA", tmp_path / "data")
    out = hm.disk_info(tmp_path)
    assert out["data_mb"] == 1.0 and out["market_data_mb"] is None and out["total_gb"] > 0


def test_engine_info_never_fabricates(data_dir):  # noqa: F811
    out = hm.engine_info(sse_streams=1)
    assert out["portfolio"]["sharpe"] is None
    assert out["benchmark"] == {"spy_return": None, "qqq_return": None}
    assert set(out["freshness"]) == set(hm.FRESHNESS)


def test_runtime_metrics_http(srv):  # noqa: F811
    assert call(srv.port, "GET", "/api/runtime_metrics")[0] == 401
    cookie = login(srv.port)[1]
    code, _, js = call(srv.port, "GET", "/api/runtime_metrics", cookie=cookie)
    assert code == 200 and set(js) == {"host", "processes", "engine_perf"}
    assert [i["key"] for i in js["processes"]["items"]] == list(hm.services.SERVICES)   # 'key' 가 지워지지 않는다
    text = json.dumps(js, ensure_ascii=False)
    assert "/Users/" not in text and str(Path.home()) not in text   # 사용자 이름은 경로로만 샐 수 있다
    assert not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", text) and hm.platform.node() not in text


def health(**kw):
    base = {"now": 10_000_000.0, "gemini_key": True, "gemini_cool": False, "gemini_ts": None, "ag_resting": False,
            "codex_blocked": False, "codex_ts": None, "digest_ts": None, "news_ko_ts": None}
    return {**base, **kw}


def test_external_participants_and_state():
    assert dashboard.external_participants(health()) == ["GM-P", "GM-F", "AG-C", "AG-T", "CX-1", "CX-2"]
    down = dashboard.external_participants(health(ag_resting=True, codex_blocked=True))
    assert down == ["GM-P", "GM-F", "22", "23", "24", "25"]
    assert dashboard.external_state("CX-1", health(codex_blocked=True), False) == ("cooldown", "– 쿨다운 대기")
    assert dashboard.external_state("CX-1", health(codex_ts=10_000_000.0 - 60), False)[0] == "idle"
    assert dashboard.external_state("GM-P", health(), True)[0] == "planned"
    assert dashboard.external_state("AG-C", health(), False) == ("idle", "· 대기")


def test_deployment_roster_and_telemetry(data_dir, monkeypatch):  # noqa: F811
    monkeypatch.setattr(dashboard, "provider_health", lambda now=None: health())
    pod = dashboard.modes.get_pod(dashboard.DATA / "mode.json")
    (dashboard.DATA / "engine_state.json").write_text(json.dumps({"pod": pod, "steps": [["01", "02"]]}))
    dep = dashboard.build_deployment()
    assert dep["total_roster"] == 32 and dep["planned_agents"][-6:] == ["GM-P", "GM-F", "AG-C", "AG-T", "CX-1", "CX-2"]
    assert {k: v["total"] for k, v in dep["by_provider"].items()} == {"claude": 26, "gemini": 2, "antigravity": 2, "codex": 2}
    assert dep["by_provider"]["claude"]["planned"] == 4
    ta = dashboard.DATA / "ta"
    ta.mkdir(exist_ok=True)
    (ta / "AAA.json").write_text(json.dumps({"symbol": "AAA", "score": 5}))
    tel = dashboard.build_telemetry()
    assert tel["routing"]["tier"] in ("NORMAL", "CONSERVE", "CORE_ONLY", "WINDDOWN")
    assert {t["task"] for t in tel["routing"]["tasks"]} == set(dashboard.ROUTING_TASKS)
    assert tel["eval_budget"]["limit"] == 300 and sum(tel["roster_mix"]["providers"].values()) == 32
    assert tel["signal_preview"]["top"][0] == {"symbol": "AAA", "score": 5}


def test_cpu_resamples_after_long_gap():
    """오래된 틱은 버리고 다시 두 번 읽는다(수 시간 평균을 현재값으로 쓰지 않는다)."""
    import host_metrics as hm
    seq = iter([(0, 0, 0, 0), (50, 0, 50, 0), (900, 0, 100, 0), (910, 0, 190, 0)])
    hm._ticks.clear()
    hm.sample_cpu(lambda: next(seq))
    hm._ticks[1] -= hm.STALE_TICKS + 1
    assert hm.sample_cpu(lambda: next(seq))[0] == 10.0
    hm._ticks.clear()
