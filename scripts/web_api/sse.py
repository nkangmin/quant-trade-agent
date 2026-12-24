"""/api/stream: data/ 파일의 mtime 을 지켜보다가 바뀐 것만 SSE 로 보낸다. 세션이 끝나면 스트림도 끝난다."""
from __future__ import annotations

import asyncio
import json
import time

from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

import dashboard
import web_control
from web_api.security import scrub

TELEMETRY_FILES = ("telemetry.json", "anip_bus/latest.json", "pod_allocation.json", "pod.json", "usage_board.json",
                   "watchdog_alerts.json", "tca_log.jsonl")
QUOTE_DIRS = ("orderbook", "microstructure", "toss")
MAX_STREAMS = 20


def _stat(path):
    try:
        s = path.stat()
        return (s.st_mtime_ns, s.st_size)
    except OSError:
        return None


def scan() -> dict:
    data = dashboard.DATA
    snap = {*dashboard.DATA_FILES.values(), *dashboard.EXTRA_VERSION_FILES, "portfolio_state.json", "portfolio_state_live.json"}
    quotes = {}
    for d in QUOTE_DIRS:
        try:
            for p in (data / d).glob("*.json"):
                quotes[f"{d}/{p.stem}"] = _stat(p)
        except OSError:
            continue
    return {"snapshot": {n: _stat(data / n) for n in snap},
            "telemetry": {n: _stat(data / n) for n in TELEMETRY_FILES},
            "quote": quotes}


def event(name: str, obj) -> str:
    return f"event: {name}\ndata: {json.dumps(scrub(obj), ensure_ascii=False, separators=(',', ':'))}\n\n"


def _quotes(changed: list[str]) -> dict:
    symbols = {dashboard.valid_symbol(c.split("/", 1)[1].removesuffix(".quote")) for c in changed}
    return {"changed": changed, "quotes": {s: dashboard.build_quote(s) for s in sorted(filter(None, symbols))}}


class CountedResponse(StreamingResponse):
    """만들 때 바로 자리를 잡고(상한 검사와 사이에 await 없음), 응답이 어떻게 끝나든 돌려준다."""

    def __init__(self, state, content, **kw):
        super().__init__(content, **kw)
        self._state = state
        state.streams += 1

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._state.streams -= 1


async def stream(state, alive, snapshot_fn):
    """alive(): 아직 로그인 상태인가. snapshot_fn(): /api/snapshot 과 같은 내용."""
    prev, job_prev, beat = None, None, 0.0
    yield "retry: 3000\n\n"
    while alive():
        cur = await run_in_threadpool(scan)
        out = []
        try:
            if prev is None or cur["snapshot"] != prev["snapshot"]:
                out.append(event("snapshot", await run_in_threadpool(snapshot_fn)))
            if prev is None or cur["telemetry"] != prev["telemetry"]:
                out.append(event("telemetry", await run_in_threadpool(dashboard.build_telemetry)))
            if prev is not None and cur["quote"] != prev["quote"]:
                changed = sorted(k for k, v in cur["quote"].items() if prev["quote"].get(k) != v)
                if changed:
                    out.append(event("quote", await run_in_threadpool(_quotes, changed)))
            job = await run_in_threadpool(web_control.job_status)
            if job != job_prev:
                out.append(event("job", job))
                job_prev = job
            prev = cur
        except Exception as e:  # noqa: BLE001 - 한 번의 읽기 실패로 스트림을 끊지 않는다(다음 주기에 재시도)
            print("SSE 갱신 실패:", type(e).__name__)
        if time.monotonic() - beat >= state.heartbeat:
            beat = time.monotonic()
            out.append(event("heartbeat", {"ts": int(time.time())}))
        for chunk in out:
            if not alive():
                return
            yield chunk
        await asyncio.sleep(state.sse_interval)
