/* 서버 통신: REST + SSE(/api/stream). 모든 POST 는 X-Swarm: 1. */
export function createApi({ view, onUnauthorized, onState, onEvent }) {
  let source = null, retry = null, lastBeat = 0, state = "connecting";

  function setState(next) { if (next !== state) { state = next; onState(next); } }

  async function get(path) {
    try {
      const r = await fetch(path, { cache: "no-store", credentials: "same-origin" });
      if (r.status === 401) { onUnauthorized(); return null; }
      return r.ok ? await r.json() : null;
    } catch (e) { return null; }
  }
  async function post(path, body) {
    try {
      const r = await fetch(path, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-Swarm": "1" }, body: JSON.stringify(body) });
      let json = null; try { json = await r.json(); } catch (e) { json = null; }
      return { status: r.status, body: json };
    } catch (e) { return { status: 0, body: null }; }
  }

  function close() {
    clearTimeout(retry);
    if (source) { source.close(); source = null; }
  }
  function connect() {
    close();
    if (typeof EventSource === "undefined" || document.hidden) return;
    setState("connecting");
    const es = new EventSource(`/api/stream?view=${view()}`);
    source = es; lastBeat = Date.now();
    es.onopen = () => { lastBeat = Date.now(); setState("live"); };
    es.onerror = async () => {
      setState("offline");
      if (es.readyState !== 2 || source !== es) return;          // 그 외에는 브라우저가 알아서 다시 붙는다
      source = null;
      const me = await get("/api/me");
      if (me && !me.user) { onUnauthorized(); return; }
      retry = setTimeout(connect, 5000);
    };
    ["snapshot", "telemetry", "quote", "job", "heartbeat"].forEach((name) => es.addEventListener(name, (e) => {
      lastBeat = Date.now(); setState("live");
      let data = null; try { data = JSON.parse(e.data); } catch (err) { return; }
      onEvent(name, data);
    }));
  }
  /* 화면으로 돌아오면 다시 붙고, 가리면 끊는다(서버 동시 스트림 한도). */
  function watch(isStarted) {
    document.addEventListener("visibilitychange", () => {
      if (!isStarted()) return;
      if (document.hidden) { close(); setState("connecting"); } else connect();
    });
    window.addEventListener("online", () => { if (isStarted()) connect(); });
    window.addEventListener("offline", () => setState("offline"));
    setInterval(() => { if (isStarted() && source && !document.hidden && Date.now() - lastBeat > 45000) connect(); }, 5000);
  }
  return { get, post, connect, close, watch, view, state: () => state };
}
