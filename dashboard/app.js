"use strict";
/* Quant Agent 조립부: 로그인, 화면 전환, 실시간 연결, 명령. 화면별 코드는 js/ 에 있다.
   서버가 준 문장은 전부 textContent 로만 그린다. (tests/test_js_syntax.py 가 검사할 수 있게 import 는 동적으로 한다) */
Promise.all([import("./js/api.js"), import("./js/store.js"), import("./js/ui.js"), import("./js/views/desk.js"), import("./js/views/market.js"), import("./js/views/mesh.js"), import("./js/views/research.js"), import("./js/views/control.js"), import("./js/views/home.js")]).then(([A, S, U, desk, market, mesh, research, control, home]) => {
  const { store } = S, { $, el, add, clear } = U;
  const els = {
    feed: $("feed"), tabTrade: $("tabTrade"), tabDev: $("tabDev"), podSel: $("podSel"), podAlloc: $("podAlloc"), beliefStream: $("beliefStream"),
    alphaLab: $("alphaLab"), repList: $("repList"), repView: $("repView"), docRows: $("docRows"), sysPods: $("sysPods"), rehearsalBtn: $("rehearsalBtn"),
    reports: $("reports"), modeSum: $("modeSum"), anipStrip: $("anipStrip"),
  };
  const PAGES = { home: ["pageHome", "homeView"], trade: ["pageTrade", "tradeLayout"], market: ["pageMarket", "marketView"], telemetry: ["pageTelemetry", "telemetry"],
    research: ["pageResearch", "research"] };
  const PAGE_KO = { home: "홈", trade: "운용 데스크", market: "마켓·차트", telemetry: "AI 메시", research: "리서치·보고서" };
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

  /* ---------- 설정 창 ---------- */
  let alerts = 0, jobRunning = false;
  const CATS = ["setCtl", "setAna", "setRules", "setDoc", "setSvc", "setPc", "setOrg"];
  let cat = "setCtl";
  function setCat(next) {
    cat = next;
    CATS.forEach((c) => { $(c).hidden = c !== cat; $("setTab" + c.slice(3)).setAttribute("aria-selected", String(c === cat)); });
    views.control.watchOrg(cat === "setOrg");
    if (cat === "setPc") loadMetrics();
  }

  /* ---------- PC · 엔진 성능: 보이는 곳만 5초마다 ---------- */
  function paintMetrics() {
    const m = store.metrics || null;
    U.sysCompact($("sysBox"), m);
    U.pcMonitor($("pcBox"), m); U.enginePerf($("perfBoxMesh"), m);
    U.pcMonitor($("pcModal"), m); U.enginePerf($("perfModal"), m);
  }
  async function loadMetrics() {
    const d = await api.get("/api/runtime_metrics");
    if (d) store.metrics = d;
    paintMetrics();
  }
  const metricsWanted = () => store.page === "trade" || store.page === "telemetry" || $("settingsDlg").open;
  function openSettings(next) {
    const dlg = $("settingsDlg");
    if (!dlg.open) dlg.showModal();
    setCat(next || cat);
    views.control.show();
  }
  function closeSettings() { if ($("settingsDlg").open) $("settingsDlg").close(); }
  function statusDot() {
    const halted = !!(store.snap && store.snap.portfolio && store.snap.portfolio.halted);
    $("settingsDot").setAttribute("class", "dot " + (halted ? "bad" : jobRunning || alerts ? "warn" : "ok"));
  }
  function badgeCount(id, n) { const b = $(id); b.hidden = !n; b.textContent = n ? String(n) : ""; }
  function usSession() {
    let parts;
    try { parts = new Date().toLocaleString("en-US", { timeZone: "America/New_York", weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false }); } catch (e) { return "US 시간 확인 불가"; }
    const hit = parts.match(/(\d{1,2}):(\d{2})/);
    if (!hit) return "US 시간 확인 불가";
    const min = (Number(hit[1]) % 24) * 60 + Number(hit[2]);
    if (/Sat|Sun/.test(parts)) return "US 주말 휴장";
    return min >= 570 && min < 960 ? "US 정규장 시간" : min >= 240 && min < 570 ? "US 프리마켓" : min >= 960 && min < 1200 ? "US 애프터" : "US 장외";
  }

  /* ---------- 그리기 ---------- */
  function renderBar() {
    const s = store.snap, live = s.view === "live";
    $("bookPill").setAttribute("class", "pill book " + (live ? "live" : "paper"));
    $("bookText").textContent = live ? "실전투자" : "모의투자";
    $("haltPill").hidden = !(s.portfolio && s.portfolio.halted === true);
    $("usSession").textContent = usSession();
    $("settingsBadge").textContent = live ? "실전 보기" : "모의투자";
    $("settingsBadge").setAttribute("class", "pill " + (live ? "live" : "paper"));
    const c = s.cycle;
    badgeCount("navTradeBadge", c && c.run ? (c.run.active || []).length : 0);
    badgeCount("navMarketBadge", s.portfolio ? s.portfolio.holdings.length : 0);
    statusDot();
  }
  function applySnapshot(snap) {
    if (!snap || snap.view !== store.view) return;
    store.snap = snap; store.failed = false; store.lastOk = Date.now();
    renderBar();
    const chart = views.market.chart, names = {};
    (snap.portfolio ? snap.portfolio.holdings : []).forEach((h) => { names[h.ticker] = h.name; });
    chart.setNames(names);
    if (snap.status && snap.status.replay_running && snap.status.replay_symbol) chart.follow(snap.status.replay_symbol);
    views.control.render();
    if (store.page === "trade") views.desk.render();
    views.mesh.render();
  }
  let jobWatch = false;
  function applyJob(j) {
    if (!j) return;
    const note = j.running ? `실행 중: ${j.label} (${String(j.started).slice(11, 19)} 시작)` : j.label ? `마지막 작업: ${j.label}` : "";
    document.querySelectorAll(".job-note").forEach((n) => { n.textContent = note; });
    $("jobLog").textContent = (j.log || "").trim().split("\n").slice(-8).join("\n");
    if (jobRunning !== !!j.running) { jobRunning = !!j.running; if (store.snap) renderBar(); }
    if (j.running) jobWatch = true;
    else if (jobWatch && j.label) {
      jobWatch = false;
      const last = (j.log || "").trim().split("\n").slice(-3).join(" / ");
      say(`끝남: ${j.label}${last ? " · " + last : ""}`, /FAIL|Error|error/.test(last));
    }
  }
  let sayTimer = null;
  function say(text, bad) {
    const m = $("cmdMsg"); $("settingsMsg").textContent = text; m.textContent = text; m.title = text; m.classList.toggle("bad", !!bad);
    clearTimeout(sayTimer); sayTimer = setTimeout(() => { m.textContent = ""; $("settingsMsg").textContent = ""; }, bad ? 12000 : 6000);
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
    if ((action === "status" || action === "mode_info") && r.status === 200) U.sheet(action === "status" ? "계좌 현황" : "운용 규칙 확인", (body) => msg.split("\n").forEach((l) => body.appendChild(el("p", "news-line", l))));
    jobWatch = true;
    refreshSnapshot(); loadTickers(); loadPods(); api.get("/api/job").then(applyJob);
    return r.status;
  }

  /* ---------- 화면 전환 ---------- */
  function setPage(p) {
    if (!PAGES[p]) p = "home";
    store.page = p;
    Object.keys(PAGES).forEach((k) => { $(PAGES[k][0]).setAttribute("aria-pressed", String(k === p)); $(PAGES[k][1]).hidden = k !== p; });
    closeSettings();
    $("main").scrollTop = 0;
    if (p === "trade" || p === "telemetry") paintMetrics();
    if (p === "home") views.home.show();
    if (p === "trade") { loadPods(); views.desk.show(); views.mesh.render(); }
    if (p === "market") views.market.show();
    if (p === "telemetry") views.mesh.show();
    if (p === "research") views.research.show();
  }
  function openSymbol(sym) { setPage("market"); views.market.setPane("chart"); views.market.chart.open(sym); }
  function openAgent(id) {
    const snap = store.snap, a = snap && snap.agents.find((x) => x.id === id);
    if (!a) return;
    clear($("dlgAvatar")).appendChild(window.Avatars.make(a));
    $("dlgName").textContent = `${a.id}. ${a.role}`;
    $("dlgRole").textContent = `별명 ${a.name}`;
    const meta = clear($("dlgMeta")), TEAM = { chief: "최고 조율자", analysis: "분석팀", debate: "토론과 투표", decide: "결정과 집행", dev: "개발팀", watch: "감시", backoffice: "서류 대체", gemini: "외부 AI 조직", antigravity: "외부 AI 조직", codex: "외부 AI 조직", external: "외부 AI 조직" };
    [["모델", a.model_label || a.model], ["소속", TEAM[a.team] || a.team], ["구분", a.mode === "TRADE" ? "투자 사이클" : a.mode === "DEV" ? "개발 점검" : "외부 AI 조직"], ...(a.provider_label ? [["공급자", a.provider_label]] : []), ...(a.activity ? [["활동", a.activity]] : []),
      ...(a.node ? [["인지 노드", a.node.name], ["입력", a.node.input], ["출력", a.node.output]] : [])].forEach(([k, v]) => meta.appendChild(add(el("div"), el("dt", null, k), el("dd", null, v))));
    $("dlgQuote").textContent = `“${a.quote}”`;
    $("dlgPersona").textContent = snap.status && snap.status.stances[id] ? `${a.persona}. 지금(${snap.status.mode_ko})의 사고방식: ${snap.status.stances[id]}` : a.persona;
    const last = snap.messages.filter((m) => m.agent === id).pop();
    $("dlgSaid").textContent = last ? last.text : "오늘은 아직 발언이 없습니다.";
    const raw = a.mode === "TRADE" ? (snap.raw_steps.trade || {})[id] : (snap.raw_steps.dev || {})[id];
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
    if ($("settingsDlg").open) views.control.show();
  }
  function setColors(mode, save) {
    document.documentElement.setAttribute("data-colors", mode);
    $("colorBtn").textContent = mode === "us" ? "색 US" : "색 토스";
    if (save) { try { localStorage.setItem("qta_colors2", mode); } catch (e) { /* 저장 불가는 무시 */ } }
    if (views.market) views.market.chart.applyColors();
    if (views.home) views.home.applyColors();
  }
  const toggleColors = () => setColors(document.documentElement.getAttribute("data-colors") === "us" ? "toss" : "us", true);
  const THEMES = { dark: "themeDark", light: "themeLight", system: "themeSystem" };
  function setTheme(mode, save) {
    const root = document.documentElement;
    if (mode === "system") root.removeAttribute("data-theme"); else root.setAttribute("data-theme", mode);
    Object.keys(THEMES).forEach((k) => $(THEMES[k]).setAttribute("aria-pressed", String(k === mode)));
    document.querySelectorAll('meta[name="theme-color"]').forEach((m) => {
      const light = mode === "light" || (mode === "system" && String(m.getAttribute("media")).includes("light"));
      m.setAttribute("content", light ? "#f5f5f7" : "#101013");
    });
    if (save) { try { localStorage.setItem("qta_theme", mode); } catch (e) { /* 저장 불가는 무시 */ } }
    if (views.market) views.market.chart.applyColors();
    if (views.home) views.home.applyColors();
  }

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
    views.control = control.createControl({ api, els, command, say, loadPods, isActive: () => store.started && $("settingsDlg").open, showOrgPane: () => openSettings("setOrg") });
    views.desk = desk.createDesk({ api, els, openSymbol, openAgent, switchPod: (k) => views.control.switchPod(k), styleOf: (s) => views.market.chart.styleOf(s), isActive: on("trade"),
      onAlerts: (n) => { alerts = n; statusDot(); } });
    views.mesh = mesh.createMesh({ api, els, openAgent, openSymbol, run: (c) => views.control.run(c), isActive: on("telemetry"), isDesk: on("trade") });
    views.research = research.createResearch({ api, els, previewFrame, isActive: on("research") });
    views.home = home.createHome({ api, openSymbol, isActive: on("home") });
    Object.keys(PAGES).forEach((k) => $(PAGES[k][0]).addEventListener("click", () => setPage(k)));
    $("pageReports").addEventListener("click", () => { if (store.page !== "research") setPage("research"); });
    $("viewPaper").addEventListener("click", () => setView("paper"));
    $("viewLive").addEventListener("click", () => setView("live"));
    $("colorBtn").addEventListener("click", toggleColors);
    $("drawerSettings").addEventListener("click", () => openSettings());
    $("sessionSetupBtn").addEventListener("click", () => openSettings("setCtl"));
    Object.keys(THEMES).forEach((k) => $(THEMES[k]).addEventListener("click", () => setTheme(k, true)));
    $("settingsClose").addEventListener("click", closeSettings);
    $("settingsDlg").addEventListener("close", () => views.control.watchOrg(false));
    CATS.forEach((c) => $("setTab" + c.slice(3)).addEventListener("click", () => setCat(c)));
    $("agentDlg").addEventListener("click", (e) => { if (e.target === $("agentDlg")) $("agentDlg").close(); });
    const palette = U.createPalette((q) => {
      const list = Object.keys(PAGES).map((k) => ({ label: `화면: ${PAGE_KO[k]}`, run: () => setPage(k) }));
      list.push({ label: "화면: 기관 보고서", run: () => { setPage("research"); views.research.setSeg("reports"); } },
        { label: "조직도 열기", run: () => openSettings("setOrg") }, { label: "제어·진단 열기", run: () => openSettings() }, { label: "상승·하락 색 바꾸기", run: toggleColors });
      document.querySelectorAll("#settingsDlg button[data-cmd]:not([hidden])").forEach((b) => { if (!b.disabled) list.push({ label: `명령: ${b.textContent}`, run: () => views.control.run(b.dataset.cmd) }); });
      const sym = q.toUpperCase();
      if (/^[A-Z][A-Z0-9.\-]{0,5}$/.test(sym)) list.push({ label: `${sym} 차트 열기`, always: true, run: () => openSymbol(sym) });
      return list;
    });
    $("drawerPalette").addEventListener("click", () => palette.show());
    document.addEventListener("keydown", (e) => {
      if (!store.started || e.metaKey || e.ctrlKey || e.altKey) return;
      const t = e.target && e.target.tagName;
      if (t === "INPUT" || t === "SELECT" || t === "TEXTAREA" || document.querySelector("dialog[open]")) return;
      if (e.key === ",") { e.preventDefault(); openSettings(); return; }
      if (e.key === "/") { e.preventDefault(); palette.show(); return; }
      const k = Object.keys(PAGES).filter((x) => x !== "home")[Number(e.key) - 1];
      if (k) setPage(k);
    });
    document.addEventListener("keydown", (e) => { if (store.started && (e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); palette.show(); } });
    api.watch(() => store.started);
    setInterval(() => { if (store.started && !document.hidden && metricsWanted()) loadMetrics(); }, 5000);
    setInterval(() => { if (store.started) { views.market.tick(); views.home.tick(); } }, 1000);
    setInterval(() => { if (store.started && !document.hidden && api.state() !== "live") { refreshSnapshot(); api.get("/api/job").then(applyJob); } }, 4000);
    setInterval(() => { if (store.started && !document.hidden) { loadTickers(); if (store.page === "trade") { loadPods(); views.desk.telemetry(); loadTelemetry(); }
      else if (store.page === "telemetry") loadTelemetry(); } }, 15000);
  }
  async function loadTelemetry() {
    const d = await api.get("/api/telemetry");
    if (!d) return;
    store.telemetry = d; views.desk.telemetry(); views.mesh.telemetry();
    const v = d.telemetry && d.telemetry.vetoes_today;
    badgeCount("navTelemetryBadge", Array.isArray(v) ? v.length : 0);
  }
  async function startApp() {
    $("login").hidden = true; $("app").hidden = false;
    if (store.started) return;
    store.started = true;
    init();
    api.connect();
    refreshSnapshot(); loadTickers(); loadPods(); api.get("/api/job").then(applyJob);
    loadTelemetry(); loadMetrics();
    api.get("/api/reports").then((d) => { if (d) badgeCount("navResearchBadge", (d.reports || []).length); });
    setPage(store.page);
  }
  async function boot() {
    const me = await api.get("/api/me");
    if (!me) { showLogin("서버에 연결할 수 없습니다."); return; }
    if (!me.has_admin) {   // 처음 한 번: 이 맥에서 본인 아이디·비밀번호를 만든다
      store.setupMode = true;
      $("loginSub").textContent = "처음 설정입니다. 사용할 아이디와 비밀번호(12자 이상)를 정하세요. 이 맥에서만 만들 수 있습니다.";
      $("lgPw2Row").hidden = false; $("lgPw2").required = true; $("lgPw").autocomplete = "new-password"; $("loginBtn").textContent = "계정 만들기";
    }
    if (me.user) startApp(); else showLogin();
  }
  $("loginForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("loginErr").textContent = "";
    if (store.setupMode && $("lgPw").value !== $("lgPw2").value) { $("loginErr").textContent = "비밀번호 확인이 다릅니다."; return; }
    $("loginBtn").disabled = true;
    const r = await api.post(store.setupMode ? "/api/setup" : "/api/login", { user: $("lgUser").value, password: $("lgPw").value });
    $("loginBtn").disabled = false;
    if (r.status === 200) { $("lgPw").value = ""; $("lgPw2").value = ""; store.setupMode = false; startApp(); }
    else if (store.setupMode && r.status === 400) $("loginErr").textContent = (r.body && r.body.message) || "아이디 또는 비밀번호 형식이 맞지 않습니다.";
    else if (store.setupMode && r.status === 403) $("loginErr").textContent = "계정은 이 맥에서(127.0.0.1) 접속해 만들어야 합니다.";
    else if (store.setupMode && r.status === 409) { store.setupMode = false; location.reload(); }
    else if (r.status === 429) $("loginErr").textContent = `시도가 너무 많습니다. ${Math.ceil(((r.body && r.body.retry_after) || 900) / 60)}분 뒤에 다시 하세요.`;
    else if (r.status === 503) $("loginErr").textContent = "관리자 계정이 없습니다. 터미널에서 먼저 만드세요.";
    else if (r.status === 0) $("loginErr").textContent = "서버에 연결할 수 없습니다.";
    else $("loginErr").textContent = "아이디 또는 비밀번호가 맞지 않습니다.";
  });

  let saved = null;
  try { saved = localStorage.getItem("qta_colors2"); } catch (e) { saved = null; }   // 예전 화면은 따옴표 없이 저장했다
  setColors(saved === "toss" ? "toss" : "us", false);
  let theme = null;
  try { theme = localStorage.getItem("qta_theme"); } catch (e) { theme = null; }
  setTheme(theme === "light" || theme === "system" ? theme : "dark", false);
  boot();
}).catch((e) => {
  const p = document.querySelector(".boot-fail");
  if (p) p.classList.remove("boot-fail");
  console.error(e);
});
