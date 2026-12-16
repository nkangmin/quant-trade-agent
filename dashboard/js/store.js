/* 화면 상태와 저장 설정. 그리기는 각 view 가 한다. */
export const store = {
  snap: null, telemetry: null, pods: null, tickers: [], view: "paper", page: "trade",
  channel: "trade", replay: null, seen: new Set(), started: false, failed: false, lastOk: 0,
};

export const prefs = {
  get(k, d) { try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : d; } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* 저장 불가는 무시 */ } },
};
