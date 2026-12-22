"""PC(호스트)·서비스·엔진 지표. 읽기 전용: 상태를 쓰지 않고 외부 호출도 없다.

못 구한 값은 None. 사용자 이름·경로·호스트 이름·IP 는 내보내지 않는다.
단위: host·processes 의 percent/pct 는 0~100, engine_perf 의 수익률·MDD·승률·CAGR 은 비율(0.01 = 1%), freshness 는 지난 초.
"""
from __future__ import annotations

import ctypes
import datetime as dt
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dashboard as d  # noqa: E402
import insights  # noqa: E402
import services  # noqa: E402

CACHE_SEC, DIR_CACHE_SEC, TIMEOUT = 2.0, 60.0, 1.5
_cache: dict = {}
_dirs: dict = {}

FRESHNESS = {"market_meta": "market_meta.json", "ta_report": "ta_report.md", "news_raw": "news_raw.json",
             "telemetry": "telemetry.json", "pod_engine": "pod_engine.json", "portfolio_opt": "portfolio_opt.json"}
PRESSURE = {1: "정상", 2: "주의", 4: "높음"}


def _run(*cmd: str) -> str | None:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT, env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    return r.stdout if r.returncode == 0 else None


def _int(text) -> int | None:
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        return None


def _round(v, n: int = 1):
    return None if v is None else round(v, n)


# ── 파서 ────────────────────────────────────────────────
def parse_vm_stat(text: str | None) -> dict:
    """vm_stat 출력 → {page_size, active, wired, compressed, ...} (페이지 수)."""
    out: dict = {}
    if not text:
        return out
    m = re.search(r"page size of (\d+) bytes", text)
    if m:
        out["page_size"] = int(m.group(1))
    names = {"Pages active": "active", "Pages wired down": "wired", "Pages occupied by compressor": "compressed",
             "Pages free": "free", "Pages inactive": "inactive"}
    for line in text.splitlines():
        key, _, val = line.partition(":")
        if key.strip() in names:
            n = _int(val.strip().rstrip("."))
            if n is not None:
                out[names[key.strip()]] = n
    return out


def parse_swap_mb(text: str | None) -> float | None:
    """sysctl vm.swapusage 의 used 값(MB)."""
    m = re.search(r"used\s*=\s*([\d.]+)([KMG])", text or "")
    return round(float(m.group(1)) * {"K": 1 / 1024, "M": 1, "G": 1024}[m.group(2)], 1) if m else None


def parse_etime(text: str) -> int | None:
    """ps etime: [[dd-]hh:]mm:ss → 초."""
    m = re.fullmatch(r"(?:(?:(\d+)-)?(\d+):)?(\d+):(\d+)", (text or "").strip())
    if not m:
        return None
    dd, hh, mm, ss = (int(x or 0) for x in m.groups())
    return dd * 86400 + hh * 3600 + mm * 60 + ss


def parse_ps(text: str | None) -> dict:
    """`ps -o pid=,%cpu=,rss=,etime=` → {pid: {cpu_pct, rss_mb, uptime_sec}}."""
    out = {}
    for line in (text or "").splitlines():
        p = line.split()
        if len(p) != 4:
            continue
        try:
            out[int(p[0])] = {"cpu_pct": float(p[1]), "rss_mb": round(int(p[2]) / 1024, 1), "uptime_sec": parse_etime(p[3])}
        except ValueError:
            continue
    return out


# ── 호스트 ──────────────────────────────────────────────
def cpu_ticks() -> tuple[int, int, int, int] | None:
    """macOS host_statistics 의 누적 CPU 틱 (user, system, idle, nice). 다른 OS 면 None."""
    if sys.platform != "darwin":
        return None
    try:
        lib = ctypes.CDLL("/usr/lib/libSystem.dylib")
        lib.mach_host_self.restype = ctypes.c_uint
        buf, n = (ctypes.c_uint * 4)(), ctypes.c_uint(4)
        if lib.host_statistics(lib.mach_host_self(), 3, buf, ctypes.byref(n)) != 0:   # 3 = HOST_CPU_LOAD_INFO
            return None
        return tuple(buf)
    except (OSError, AttributeError):
        return None


def cpu_split(a, b) -> tuple[float | None, float | None]:
    """두 누적 틱 사이의 (user%, sys%). nice 는 user 에 넣는다."""
    if not a or not b:
        return None, None
    user, sys_, idle, nice = ((y - x) % 2 ** 32 for x, y in zip(a, b))
    total = user + sys_ + idle + nice
    return (100 * (user + nice) / total, 100 * sys_ / total) if total else (None, None)


_ticks: list = []       # [틱, 읽은 시각]
STALE_TICKS = 15.0      # 이보다 오래된 틱으로는 평균이 현재값이 아니다


def sample_cpu(ticks=cpu_ticks) -> tuple[float | None, float | None]:
    """직전 호출 뒤의 사용률. 처음에는 0.2초 간격으로 두 번 읽는다."""
    if not _ticks or time.monotonic() - _ticks[1] > STALE_TICKS:
        _ticks[:] = [ticks(), time.monotonic()]
        time.sleep(0.2)
    before, after = _ticks[0], ticks()
    _ticks[:] = [after, time.monotonic()]
    return cpu_split(before, after)


def cpu_info(run=_run, sample=sample_cpu) -> dict:
    cores = _int(run("sysctl", "-n", "hw.logicalcpu")) or os.cpu_count()
    user, sys_ = sample()
    percent = user + sys_ if user is not None else None
    if percent is None:
        text = run("ps", "-A", "-o", "%cpu=")
        try:
            percent = min(100.0, sum(float(x) for x in text.split()) / cores) if text and cores else None
        except ValueError:
            percent = None
    try:
        load = os.getloadavg()
    except (OSError, AttributeError):
        load = (None, None, None)
    return {"percent": _round(percent), "user_pct": _round(user), "sys_pct": _round(sys_), "cores_logical": cores,
            "cores_physical": _int(run("sysctl", "-n", "hw.physicalcpu")),
            "load_1m": _round(load[0], 2), "load_5m": _round(load[1], 2), "load_15m": _round(load[2], 2)}


def memory_info(run=_run) -> dict:
    total = _int(run("sysctl", "-n", "hw.memsize"))
    vm = parse_vm_stat(run("vm_stat"))
    used = None
    if all(k in vm for k in ("page_size", "active", "wired", "compressed")):
        used = (vm["active"] + vm["wired"] + vm["compressed"]) * vm["page_size"]
    gb = lambda v: None if v is None else round(v / 1024 ** 3, 2)     # noqa: E731
    return {"total_gb": gb(total), "used_gb": gb(used),
            "available_gb": gb(max(total - used, 0)) if total and used is not None else None,
            "percent": round(used / total * 100, 1) if total and used is not None else None,
            "swap_used_mb": parse_swap_mb(run("sysctl", "-n", "vm.swapusage")),
            "pressure": PRESSURE.get(_int(run("sysctl", "-n", "kern.memorystatus_vm_pressure_level")))}


def dir_mb(path: Path, now: float | None = None) -> float | None:
    now = now or time.time()
    hit = _dirs.get(str(path))
    if hit and now - hit[0] < DIR_CACHE_SEC:
        return hit[1]
    size = None
    if path.is_dir():
        total = 0
        for root, _, files in os.walk(path):
            for name in files:
                try:
                    total += os.lstat(os.path.join(root, name)).st_size
                except OSError:
                    pass
        size = round(total / 1024 ** 2, 1)
    _dirs[str(path)] = (now, size)
    return size


def disk_info(root: Path | None = None) -> dict:
    root = root or d.ROOT
    try:
        u = shutil.disk_usage(root)
    except OSError:
        u = None
    gb = lambda v: round(v / 1024 ** 3, 1)                            # noqa: E731
    return {"total_gb": gb(u.total) if u else None, "used_gb": gb(u.used) if u else None, "free_gb": gb(u.free) if u else None,
            "percent": round(u.used / u.total * 100, 1) if u and u.total else None,
            "data_mb": dir_mb(d.DATA), "market_data_mb": dir_mb(root / "market_data")}


def host_info(run=_run) -> dict:
    system = platform.system()
    return {"platform": f"{'macOS' if system == 'Darwin' else system} ({platform.machine()})",
            "cpu": cpu_info(run), "memory": memory_info(run), "disk": disk_info()}


# ── 서비스 ──────────────────────────────────────────────
def process_info(status=services.status, run=_run) -> dict:
    pids = {}
    for key in services.SERVICES:
        try:
            pids[key] = status(key)
        except (OSError, ValueError, subprocess.SubprocessError):
            pids[key] = None
    live = [str(p) for p in pids.values() if p]
    stats = parse_ps(run("ps", "-o", "pid=,%cpu=,rss=,etime=", "-p", ",".join(live))) if live else {}
    items = []
    for key, pid in pids.items():
        s = stats.get(pid, {})
        items.append({"key": key, "name": insights.SERVICE_KO.get(key, key), "running": bool(pid), "pid": pid,
                      "cpu_pct": s.get("cpu_pct"), "rss_mb": s.get("rss_mb"), "uptime_sec": s.get("uptime_sec")})
    up = [i for i in items if i["running"]]
    total = lambda k: round(sum(i[k] for i in up if i[k] is not None), 1) if any(i[k] is not None for i in up) else None  # noqa: E731
    return {"items": items, "totals": {"running_count": len(up), "total_count": len(items),
                                       "cpu_pct": total("cpu_pct"), "rss_mb": total("rss_mb")}}


# ── 엔진 ────────────────────────────────────────────────
def _age(path: Path, now: float) -> int | None:
    try:
        return max(0, int(now - path.stat().st_mtime))
    except OSError:
        return None


def benchmark_return(symbol: str, since: str | None) -> float | None:
    """저장된 일봉에서 since(YYYY-MM-DD) 이후 수익률(비율). 자료가 모자라면 None."""
    if not since:
        return None
    rows = (d._read_path(d.DATA / "charts" / f"{symbol}.json") or {}).get("daily") or []
    try:
        closes = [float(r[4]) for r in rows if dt.datetime.fromtimestamp(r[0], dt.timezone.utc).date().isoformat() >= since[:10]]
        first = dt.datetime.fromtimestamp(rows[0][0], dt.timezone.utc).date().isoformat() if rows else ""
    except (TypeError, ValueError, IndexError, OSError):
        return None
    if len(closes) < 2 or first > since[:10] or not closes[0]:
        return None
    return round(closes[-1] / closes[0] - 1, 6)


def portfolio_info() -> tuple[dict, str | None]:
    out = dict.fromkeys(("nav", "day_pct", "total_return", "sharpe", "mdd", "win_rate", "profit_factor", "expectancy",
                         "closed_trades", "rejected_orders", "avg_tca_bps"))
    since = None
    tca = (d._read_path(d.DATA / "telemetry.json") or {}).get("tca_summary") or {}
    out["avg_tca_bps"] = (tca.get("avg") or {}).get("total_tca_bps") if tca.get("n") else None
    state = d.read_json("state_paper")
    if not isinstance(state, dict):
        return out, since
    try:
        summary = d.portfolio_summary(state, d._read_path(d.DATA / "market_meta.json") or {})
        perf = insights.performance(state)
    except Exception:   # 장부가 깨져도 나머지 지표는 보여 준다
        return out, since
    out.update(nav=summary.get("equity"), day_pct=summary.get("day_pct"), total_return=perf.get("total_return"),
               mdd=perf.get("mdd"), win_rate=perf.get("win_rate"), profit_factor=perf.get("profit_factor"),
               expectancy=perf.get("expectancy"), closed_trades=perf.get("closed"), rejected_orders=perf.get("rejected"))
    curve = perf.get("curve") or []
    since = curve[0]["time"] if curve else None
    return out, since          # sharpe 는 일별 수익 기록이 쌓이기 전까지 계산하지 않는다(None)


def research_best() -> dict:
    """알파 랩 V3 H0014(개발+홀드아웃 전체, 비용 1배)와 전체 판정. 결과 파일이 없으면 None."""
    doc = d._read_path(d.ROOT / "data" / "research" / "alpha_lab_v3_result.json") or {}
    h = (doc.get("hypotheses") or {}).get("H0014") or {}
    net = (h.get("primary_stats") or {}).get("net_1x") or {}
    verdict = d._read_path(d.ROOT / "docs" / "quant_research" / "verdict.json") or {}
    return {"id": "H0014" if h else None, "sharpe": _round(net.get("sharpe"), 4), "mdd": _round(net.get("mdd"), 4),
            "cagr": _round(net.get("cagr"), 4), "verdict": verdict.get("verdict"),
            "trials": (doc.get("experiments_summary") or {}).get("tried")}


def engine_info(sse_streams: int | None = None, now: float | None = None) -> dict:
    now = now or time.time()
    dep = d.build_deployment()
    portfolio, since = portfolio_info()
    return {"active_pod": dep["pod"], "active_pod_ko": dep["pod_ko"], "engine_kind": dep["engine_kind"],
            "candidates_count": len(dep["candidates"]), "sse_streams": sse_streams,
            "freshness": {k: _age(d.DATA / v, now) for k, v in FRESHNESS.items()},
            "portfolio": portfolio,
            "benchmark": {"spy_return": benchmark_return("SPY", since), "qqq_return": benchmark_return("QQQ", since)},
            "research_best": research_best()}


def collect(sse_streams: int | None = None) -> dict:
    """2초 캐시. sse_streams 는 캐시와 상관없이 지금 값을 넣는다."""
    now = time.time()
    if not _cache or now - _cache["at"] >= CACHE_SEC or _cache["data_dir"] != str(d.DATA):
        _cache.update(at=now, data_dir=str(d.DATA),
                      value={"host": host_info(), "processes": process_info(), "engine_perf": engine_info(now=now)})
    value = _cache["value"]
    return {**value, "engine_perf": {**value["engine_perf"], "sse_streams": sse_streams}}
