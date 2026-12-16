"use strict";
/* Quant Agent 조립부: 로그인, 화면 전환, 실시간 연결, 명령. 화면별 코드는 js/ 에 있다.
   서버가 준 문장은 전부 textContent 로만 그린다. (tests/test_js_syntax.py 가 검사할 수 있게 import 는 동적으로 한다) */
Promise.all([import("./js/api.js"), import("./js/store.js"), import("./js/ui.js"), import("./js/views/desk.js"), import("./js/views/market.js"),
  import("./js/views/mesh.js"), import("./js/views/research.js"), import("./js/views/control.js")]).then(([A, S, U, desk, market, mesh, research, control]) => {
  const { store } = S, { $, el, add, clear } = U;
  const els = {
    feed: $("feed"), tabTrade: $("tabTrade"), tabDev: $("tabDev"), podSel: $("podSel"), podAlloc: $("podAlloc"), beliefStream: $("beliefStream"),
    alphaLab: $("alphaLab"), repList: $("repList"), repView: $("repView"), docRows: $("docRows"), sysPods: $("sysPods"), rehearsalBtn: $("rehearsalBtn"),
    reports: $("reports"), modeSum: $("modeSum"),
  };
  const PAGES = { trade: ["pageTrade", "tradeLayout"], market: ["pageMarket", "marketView"], telemetry: ["pageTelemetry", "telemetry"],
    research: ["pageResearch", "research"], system: ["pageSystem", "system"] };
  const views = {};
  const on = (p) => () => store.started && store.page === p;

  /* 기관 보고서 HTML: 스크립트·폼·팝업·같은 출처 권한이 모두 없는 격리 창 */
  function previewFrame(name) {
    const f = document.createElement("iframe");
    f.setAttribute("sandbox", "");
    f.setAttribute("referrerpolicy", "no-referrer");
    f.setAttribute("title", "보고서 미리보기");
    f.setAttribute("class", "rep-frame");
    f.setAttribute("src", "/api/report_preview?name=" + encodeURIComponent(name));
    return f;
  }

  const api = A.createApi({
    view: () => store.view,
    onUnauthorized: () => { if (store.started) showLogin("세션이 만료되었습니다. 다시 로그인하세요."); },
    onState: (s) => {
      $("sseDot").dataset.state = s;
      $("sseText").textContent = { live: "실시간", connecting: "연결 중", offline: "끊김" }[s];
      offline(s === "offline" || store.failed);
    },
    onEvent: (name, data) => {
      if (!store.started) return;
      if (name === "snapshot") applySnapshot(data);
      else if (name === "telemetry") { store.telemetry = data; views.mesh.telemetry(); views.desk.telemetry(); }
      else if (name === "quote") views.market.chart.quote(data.quotes);
      else if (name === "job") applyJob(data);
    },
  });
  function offline(bad) {
    const off = $("offline");
    off.hidden = !bad;
    if (bad) off.textContent = `서버(${window.location.host})와 연결이 끊겼습니다. 다시 연결하는 중입니다. 꺼져 있으면 python scripts/services.py start 로 켜세요.`;
  }

  /* ---------- 그리기 ---------- */
  function renderBar() {
    const s = store.snap, bar = clear($("barState"));
    const pill = (cls, t) => bar.appendChild(el("span", "pill " + cls, t));
    pill(s.view === "live" ? "live" : "paper", s.view === "live" ? "실전 장부" : "모의투자 장부");
    if (s.portfolio && s.portfolio.halted) pill("halt", "긴급 정지 상태");
    if (s.status) pill("mode", s.status.mode_ko);
    if (s.market) { pill("", s.regime_ko[s.market.regime] || s.market.regime); pill("num", `VIX ${U.fx(s.market.vix, 1)}`); }
  }
  function applySnapshot(snap) {
    if (!snap || snap.view !== store.view) return;
    store.snap = snap; store.failed = false; store.lastOk = Date.now();
    renderBar();
    const chart = views.market.chart, names = {};
    (snap.portfolio ? snap.portfolio.holdings : []).forEach((h) => { names[h.ticker] = h.name; });
    chart.setNames(names);
    if (snap.status && snap.status.replay_symbol) chart.follow(snap.status.replay_symbol);
    views.control.render();
    if (store.page === "trade") views.desk.render();
    views.mesh.render();
  }
  let jobWatch = false;
  function applyJob(j) {
    if (!j) return;
    $("jobNote").textContent = j.running ? `실행 중: ${j.label} (${String(j.started).slice(11, 19)} 시작)` : j.label ? `마지막 작업: ${j.label}` : "";
    if (j.running) jobWatch = true;
    else if (jobWatch && j.label) {
      jobWatch = false;
      const last = (j.log || "").trim().split("\n").slice(-3).join(" / ");
      say(`끝남: ${j.label}${last ? " · " + last : ""}`, /FAIL|Error|error/.test(last));
    }
  }
  let sayTimer = null;
  function say(text, bad) {
    const m = $("cmdMsg"); m.textContent = text; m.title = text; m.classList.toggle("bad", !!bad);
    clearTimeout(sayTimer); sayTimer = setTimeout(() => { m.textContent = ""; }, bad ? 12000 : 6000);
  }

  /* ---------- 자료 ---------- */
  async function refreshSnapshot() {
    const snap = await api.get(`/api/snapshot?view=${store.view}`);
    store.failed = !snap;
    if (snap) applySnapshot(snap);
    offline(store.failed && api.state() !== "live");
  }
  async function loadTickers() {
    const t = await api.get(`/api/tickers?view=${store.view}`);
    if (t) views.market.chart.setTickers(t.tickers);
  }
  async function loadPods() {
    const d = await api.get("/api/pods");
    if (!d) return;
    store.pods = d;
    views.control.renderPods(); views.desk.renderPods();
  }
  async function command(action, extra) {
    say("처리 중…");
    const r = await api.post("/api/command", { action, ...(extra || {}) });
    if (r.status === 401) { showLogin("세션이 만료되었습니다. 다시 로그인하세요."); return r.status; }
    const msg = (r.body && r.body.message) || `서버(${window.location.host})에 연결할 수 없습니다${r.status ? ` (응답 ${r.status})` : ""}.`;
    say(msg.split("\n")[0], r.status !== 200);
    if ((action === "status" || action === "mode_info") && r.status === 200) U.sheet(action === "status" ? "계좌 현황" : "모드 확인", (body) => msg.split("\n").forEach((l) => body.appendChild(el("p", "news-line", l))));
    if (action === "mode" && r.status !== 200 && store.snap && store.snap.status) $("modeSel").value = store.snap.status.mode;
    jobWatch = true;
    refreshSnapshot(); loadTickers(); loadPods(); api.get("/api/job").then(applyJob);
    return r.status;
  }

  /* ---------- 화면 전환 ---------- */
  function setPage(p) {
    if (!PAGES[p]) p = "trade";
    store.page = p;
    Object.keys(PAGES).forEach((k) => { $(PAGES[k][0]).setAttribute("aria-pressed", String(k === p)); $(PAGES[k][1]).hidden = k !== p; });
    $("main").scrollTop = 0;
    if (p === "trade") { loadPods(); views.desk.show(); }
    if (p === "market") views.market.show();
    if (p === "telemetry") views.mesh.show();
    if (p === "research") views.research.show();
    if (p === "system") views.control.show();
  }
  function openSymbol(sym) { setPage("market"); views.market.setPane("chart"); views.market.chart.open(sym); }
  function openAgent(id) {
    const snap = store.snap, a = snap && snap.agents.find((x) => x.id === id);
    if (!a) return;
    clear($("dlgAvatar")).appendChild(window.Avatars.make(a));
    $("dlgName").textContent = `${a.id}. ${a.role}`;
    $("dlgRole").textContent = `별명 ${a.name}`;
    const meta = clear($("dlgMeta")), TEAM = { chief: "최고 조율자", analysis: "분석팀", debate: "토론과 투표", decide: "결정과 집행", dev: "개발팀" };
    [["모델", a.model], ["소속", TEAM[a.team] || a.team], ["모드", a.mode === "TRADE" ? "투자 사이클" : "개발 점검"]].forEach(([k, v]) => meta.appendChild(add(el("div"), el("dt", null, k), el("dd", null, v))));
    $("dlgQuote").textContent = `“${a.quote}”`;
    $("dlgPersona").textContent = snap.status ? `${a.persona}. 지금(${snap.status.mode_ko})의 사고방식: ${snap.status.stances[id]}` : a.persona;
    const last = snap.messages.filter((m) => m.agent === id).pop();
    $("dlgSaid").textContent = last ? last.text : "오늘은 아직 발언이 없습니다.";
    const raw = a.mode === "TRADE" ? snap.raw_steps.trade[id] : snap.raw_steps.dev[id];
    const box = clear($("dlgRaw"));
    if (raw && typeof raw === "object") Object.keys(raw).forEach((k) => box.appendChild(U.tree(raw[k], k)));
    else box.appendChild(U.muted(raw ? String(raw) : "원본 출력이 없습니다."));
    $("agentDlg").showModal();
  }
  function setView(v) {
    if (store.view === v) return;
    store.view = v; store.snap = null;
    $("viewPaper").setAttribute("aria-pressed", String(v === "paper")); $("viewLive").setAttribute("aria-pressed", String(v === "live"));
    views.mesh.stopReplay();
    views.control.render(); api.connect(); refreshSnapshot(); loadTickers(); views.market.refresh(); views.research.refresh();
    if (store.page === "system") views.control.show();
  }
  function setColors(mode, save) {
    document.documentElement.setAttribute("data-colors", mode);
    $("colorBtn").textContent = mode === "kr" ? "색상 한국식" : "색상 미국식";
    if (save) { try { localStorage.setItem("qta_colors", mode); } catch (e) { /* 저장 불가는 무시 */ } }
    if (views.market) views.market.chart.applyColors();
  }
  const toggleColors = () => setColors(document.documentElement.getAttribute("data-colors") === "kr" ? "us" : "kr", true);

  /* ---------- 로그인 ---------- */
  function showLogin(msg) {
    store.started = false; api.close();
    document.querySelectorAll("dialog[open]").forEach((d) => d.close());
    $("app").hidden = true; $("login").hidden = false;
    if (msg) $("loginErr").textContent = msg;
    $("lgUser").focus();
  }
  function init() {
    if (views.desk) return;
    views.market = market.createMarket({ api, isActive: on("market") });
    views.control = control.createControl({ api, els, command, say, loadPods, isActive: on("system") });
    views.desk = desk.createDesk({ api, els, openSymbol, openAgent, switchPod: (k) => views.control.switchPod(k), styleOf: (s) => views.market.chart.styleOf(s), isActive: on("trade") });
    views.mesh = mesh.createMesh({ api, els, openAgent, isActive: on("telemetry") });
    views.research = research.createResearch({ api, els, previewFrame, isActive: on("research") });
    Object.keys(PAGES).forEach((k) => $(PAGES[k][0]).addEventListener("click", () => setPage(k)));
    $("pageReports").addEventListener("click", () => { if (store.page !== "research") setPage("research"); });
    $("viewPaper").addEventListener("click", () => setView("paper"));
    $("viewLive").addEventListener("click", () => setView("live"));
    $("colorBtn").addEventListener("click", toggleColors);
    $("agentDlg").addEventListener("click", (e) => { if (e.target === $("agentDlg")) $("agentDlg").close(); });
    const palette = U.createPalette((q) => {
      const list = Object.keys(PAGES).map((k) => ({ label: `화면: ${$(PAGES[k][0]).lastChild.textContent}`, run: () => setPage(k) }));
      list.push({ label: "화면: 기관 보고서", run: () => { setPage("research"); views.research.setSeg("reports"); } },
        { label: "조직도 열기", run: () => views.control.openOrg() }, { label: "상승·하락 색 바꾸기", run: toggleColors });
      document.querySelectorAll("#system button[data-cmd]:not([hidden])").forEach((b) => { if (!b.disabled) list.push({ label: `명령: ${b.textContent}`, run: () => views.control.run(b.dataset.cmd) }); });
      const sym = q.toUpperCase();
      if (/^[A-Z][A-Z0-9.\-]{0,5}$/.test(sym)) list.push({ label: `${sym} 차트 열기`, always: true, run: () => openSymbol(sym) });
      return list;
    });
    $("paletteBtn").addEventListener("click", () => palette.show());
    document.addEventListener("keydown", (e) => { if (store.started && (e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); palette.show(); } });
    api.watch(() => store.started);
    setInterval(() => { if (store.started) views.market.tick(); }, 1000);
    setInterval(() => { if (store.started && !document.hidden && api.state() !== "live") { refreshSnapshot(); api.get("/api/job").then(applyJob); } }, 4000);
    setInterval(() => { if (store.started && !document.hidden) { loadTickers(); if (store.page === "trade") { loadPods(); views.desk.telemetry(); } } }, 15000);
  }
  async function startApp() {
    $("login").hidden = true; $("app").hidden = false;
    if (store.started) return;
    store.started = true;
    init();
    api.connect();
    refreshSnapshot(); loadTickers(); loadPods(); api.get("/api/job").then(applyJob);
    api.get("/api/telemetry").then((d) => { if (d) { store.telemetry = d; views.desk.telemetry(); } });
    setPage(store.page);
  }
  async function boot() {
    const me = await api.get("/api/me");
    if (!me) { showLogin("서버에 연결할 수 없습니다."); return; }
    if (!me.has_admin) $("loginSub").textContent = "관리자 계정이 아직 없습니다. 터미널에서 python scripts/dashboard_auth.py add 아이디 를 실행하세요.";
    if (me.user) startApp(); else showLogin();
  }
  $("loginForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("loginErr").textContent = ""; $("loginBtn").disabled = true;
    const r = await api.post("/api/login", { user: $("lgUser").value, password: $("lgPw").value });
    $("loginBtn").disabled = false;
    if (r.status === 200) { $("lgPw").value = ""; startApp(); }
    else if (r.status === 429) $("loginErr").textContent = `시도가 너무 많습니다. ${Math.ceil(((r.body && r.body.retry_after) || 900) / 60)}분 뒤에 다시 하세요.`;
    else if (r.status === 503) $("loginErr").textContent = "관리자 계정이 없습니다. 터미널에서 먼저 만드세요.";
    else if (r.status === 0) $("loginErr").textContent = "서버에 연결할 수 없습니다.";
    else $("loginErr").textContent = "아이디 또는 비밀번호가 맞지 않습니다.";
  });

  let saved = null;
  try { saved = localStorage.getItem("qta_colors"); } catch (e) { saved = null; }   // 예전 화면은 따옴표 없이 저장했다
  setColors(saved === "us" ? "us" : "kr", false);
  boot();
}).catch((e) => {
  const p = document.querySelector(".boot-fail");
  if (p) p.classList.remove("boot-fail");
  console.error(e);
});
