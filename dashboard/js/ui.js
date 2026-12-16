/* DOM 은 textContent 로만 만든다. 시트·확인창·명령 팔레트·공용 조각. */
export const $ = (id) => document.getElementById(id);

export function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.setAttribute("class", cls);
  if (text !== undefined && text !== null) n.textContent = text;
  return n;
}
export function add(parent, ...kids) { kids.forEach((k) => { if (k) parent.appendChild(k); }); return parent; }
export function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); return n; }
export function button(cls, text, onClick) { const b = el("button", cls, text); b.type = "button"; if (onClick) b.addEventListener("click", onClick); return b; }

export const num = (v) => (typeof v === "number" && isFinite(v) ? v : null);
export const fx = (v, d = 2) => (v === null || v === undefined || !isFinite(Number(v)) ? "-" : Number(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }));
export const usd = (v, d = 2) => (num(v) === null ? "-" : (v < 0 ? "-$" : "$") + Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }));
export const pct = (v, d = 1, sign = true) => (num(v) === null ? "-" : (sign && v > 0 ? "+" : v < 0 ? "-" : "") + Math.abs(v * 100).toFixed(d) + "%");
export const dir = (v) => (v > 0.00005 ? "up" : v < -0.00005 ? "down" : "flat");
export const arrow = (v) => (v > 0.00005 ? "▲ " : v < -0.00005 ? "▼ " : "");
export const stamp = (s) => (s ? String(s).slice(0, 16).replace("T", " ") : "-");
export const clock = (s) => (s ? new Date(s * 1000).toLocaleString("ko-KR", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }) : "-");

export const POD_KO = { omni: "옴니", micro: "단타", event: "이벤트 스윙", macro: "거시 장기", statarb: "통계차익 중립", shield: "방어", cash: "현금" };
export const FAM_KO = { claude: "Claude", gemini: "Gemini", quant: "퀀트", quant_core: "퀀트", stat: "통계", ml: "머신러닝" };
export const REG_KO = { BULL: "강세", SIDEWAYS: "횡보", VOLATILE: "변동성", CRASH: "붕괴" };
export const CLASS_KO = { equity_index: "주가지수", metals: "금속", energy: "에너지", rates: "금리" };

export function table(headers, rows) {
  const wrap = el("div", "tw"), t = el("table"), th = el("thead"), h = el("tr"), tb = el("tbody");
  headers.forEach((x) => h.appendChild(el("th", null, x))); th.appendChild(h); t.appendChild(th);
  rows.forEach((cells) => {
    const r = el("tr");
    cells.forEach((v) => { const td = el("td"); if (v instanceof Node) td.appendChild(v); else td.textContent = String(v ?? "-"); r.appendChild(td); });
    tb.appendChild(r);
  });
  t.appendChild(tb); wrap.appendChild(t);
  return wrap;
}
export function kv(k, v, cls) { return add(el("div", "kv"), el("span", null, k), el("span", "num " + (cls || ""), v)); }
export function stats(pairs) { const g = el("div", "stats"); pairs.forEach(([k, v]) => g.appendChild(add(el("div", "stat"), el("span", null, k), el("b", "num", v)))); return g; }
export function meter(label, frac, text, cls) {
  const w = el("div", "tbar"), f = el("div", "tbar-fill " + (cls || ""));
  f.style.width = Math.max(0, Math.min(100, (num(frac) || 0) * 100)).toFixed(1) + "%";
  w.appendChild(f);
  return add(el("div", "trow"), el("span", null, label), w, el("span", "num", text));
}
export const badge = (text, cls) => el("span", "badge " + (cls || "dim"), text);
export const muted = (text) => el("p", "muted", text);
export function skeleton() { return add(el("div", "skeleton"), el("i"), el("i"), el("i")); }
/* 같은 내용이면 다시 그리지 않는다(스크롤·펼침 유지). */
export function changed(node, data) {
  const sig = JSON.stringify(data);
  if (node.qtaSig === sig && node.firstChild) return false;
  node.qtaSig = sig;
  return true;
}

/* 중첩 자료를 접을 수 있는 나무로 보여 준다(원본 JSON 문자열은 보이지 않게). */
export function tree(value, name) {
  if (value === null || typeof value !== "object") return el("div", "leaf", (name === undefined ? "" : name + ": ") + (value === null ? "-" : String(value)));
  const d = el("details"), keys = Object.keys(value);
  const head = [value.op, value.fn, value.name, value.type].find((x) => typeof x === "string");
  d.appendChild(el("summary", null, `${name === undefined ? "식" : name}${head ? " · " + head : ""} (${keys.length})`));
  d.addEventListener("toggle", () => { if (d.open && d.childNodes.length === 1) keys.forEach((k) => d.appendChild(tree(value[k], Array.isArray(value) ? "#" + (Number(k) + 1) : k))); });
  return d;
}

export function allocBar(alloc) {
  const box = el("div");
  const w = alloc && alloc.weights && typeof alloc.weights === "object" ? alloc.weights : null;
  if (!w) { box.appendChild(muted("배분 기록 없음")); return box; }
  const parts = Object.keys(w).filter((k) => num(w[k]) !== null && w[k] > 0).map((k) => [k, w[k]]);
  const sum = parts.reduce((s, p) => s + p[1], 0);
  if (sum < 0.999) parts.push(["cash", 1 - sum]);
  const track = el("div", "alloc-track"), legend = el("ul", "alloc-legend");
  parts.forEach(([k, v]) => {
    const seg = el("span", "alloc-seg pod-" + k); seg.style.width = Math.max(0, Math.min(100, v * 100)).toFixed(2) + "%"; seg.title = `${POD_KO[k] || k} ${(v * 100).toFixed(1)}%`;
    track.appendChild(seg);
    legend.appendChild(add(el("li"), el("span", "alloc-dot pod-" + k), el("span", null, POD_KO[k] || k), el("b", "num", (v * 100).toFixed(1) + "%")));
  });
  add(box, track, legend);
  const meta = [];
  if (alloc.regime && typeof alloc.regime === "object") { const top = Object.keys(alloc.regime).sort((a, b) => (alloc.regime[b] || 0) - (alloc.regime[a] || 0))[0]; if (top) meta.push(`국면 ${REG_KO[top] || top} ${fx((alloc.regime[top] || 0) * 100, 0)}%`); }
  if (num(alloc.absorption) !== null) meta.push(`흡수율 ${fx(alloc.absorption)}`);
  if (num(alloc.bocpd) !== null) meta.push(`변화점 ${fx(alloc.bocpd)}`);
  if (alloc.ts) meta.push(stamp(alloc.ts));
  if (meta.length) box.appendChild(muted(meta.join(" · ")));
  (Array.isArray(alloc.reasons) ? alloc.reasons : []).slice(0, 3).forEach((r) => box.appendChild(muted(String(r))));
  return box;
}
export function cmeTable(ex) {
  if (!ex || typeof ex !== "object") return muted("선물 노출 자료 없음");
  const rows = Object.keys(ex).map((k) => { const v = ex[k]; const n = num(v) !== null ? v : v && typeof v === "object" ? num(v.notional ?? v.value) : null; return [CLASS_KO[k] || k, usd(n, 0)]; });
  return rows.length ? table(["자산군", "명목 노출"], rows) : muted("선물 보유 없음");
}

/* 아래에서 올라오는 시트(넓은 화면에서는 가운데 창). */
export function sheet(title, build) {
  const d = el("dialog", "sheet"), body = el("div", "sheet-body"), actions = el("div", "sheet-actions");
  const close = (value) => { d.returnValue = value || ""; if (d.open) d.close(); };
  add(d, el("h2", null, title), body, actions);
  build(body, actions, close);
  actions.appendChild(button("btn", "닫기", () => close()));
  d.addEventListener("click", (e) => { if (e.target === d) close(); });
  const done = new Promise((resolve) => d.addEventListener("close", () => { d.remove(); resolve(d.returnValue); }));
  document.body.appendChild(d); d.showModal();
  return done;
}
/* 확인 시트. phrase 를 주면 그 문구를 입력해야 확인할 수 있다. 확인하면 true. */
export async function confirmSheet(title, message, { ok = "계속", danger = false, phrase = "" } = {}) {
  const value = await sheet(title, (body, actions, close) => {
    body.appendChild(el("p", null, message));
    const go = button(danger ? "btn danger" : "btn primary", ok, () => close("ok"));
    if (phrase) {
      const input = el("input"); input.setAttribute("aria-label", `확인 문구 ${phrase} 입력`); input.placeholder = `'${phrase}' 입력`; input.autocomplete = "off";
      go.disabled = true;
      input.addEventListener("input", () => { go.disabled = input.value.trim() !== phrase; });
      body.appendChild(input);
    }
    actions.appendChild(go);
  });
  return value === "ok";
}

/* 명령 팔레트(⌘K). items(query) 는 [{label, run}] 을 돌려준다. */
export function createPalette(items) {
  let open = false;
  function show() {
    if (open) return;
    open = true;
    let index = 0, list = [], picked = null;
    sheet("명령 검색", (body, actions, close) => {
      const input = el("input"), box = el("div", "palette-list");
      input.type = "search"; input.placeholder = "명령 또는 종목코드"; input.setAttribute("aria-label", "명령 검색"); input.autocomplete = "off";
      const pick = (i) => { picked = list[i] || null; if (picked) close("run"); };
      const draw = () => {
        const q = input.value.trim();
        list = items(q).filter((x) => !q || x.label.toLowerCase().includes(q.toLowerCase()) || x.always);
        index = Math.min(index, Math.max(0, list.length - 1));
        clear(box);
        list.forEach((x, i) => { const b = button(null, x.label, () => pick(i)); b.setAttribute("aria-selected", String(i === index)); box.appendChild(b); });
      };
      input.addEventListener("input", () => { index = 0; draw(); });
      input.addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); index = (index + (e.key === "ArrowDown" ? 1 : -1) + list.length) % (list.length || 1); draw(); }
        else if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); pick(index); }
      });
      add(body, input, box); draw();
      setTimeout(() => input.focus(), 30);
    }).then((v) => { open = false; if (v === "run" && picked) picked.run(); });
  }
  return { show };
}
