"use strict";
/* 스웜 관측소 v2 메인 스크립트. 서버가 준 문장은 전부 textContent 로만 그린다. */

const TEAM = {
  chief: { label: "최고 조율자" }, analysis: { label: "분석팀" }, debate: { label: "토론과 투표" }, decide: { label: "결정과 집행" }, dev: { label: "개발팀" },
};
const $ = (id) => document.getElementById(id);
const state = { snap: null, etag: null, view: "paper", page: "trade", channel: "trade", replay: null, lastOk: 0, seen: new Set(), failed: false, user: null, news: null, started: false, newsTab: "sym", jobWatch: false, journalDate: null, perfSig: null, perfChart: null };

function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.setAttribute("class", cls);
  if (text !== undefined && text !== null) n.textContent = text;
  return n;
}
function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); return n; }
const usd = (v, d = 2) => (v < 0 ? "-$" : "$") + Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const pct = (v, d = 1, sign = true) => (sign && v > 0 ? "+" : v < 0 ? "-" : "") + Math.abs(v * 100).toFixed(d) + "%";
const dir = (v) => (v > 0.00005 ? "up" : v < -0.00005 ? "down" : "flat");
const arrow = (v) => (v > 0.00005 ? "▲ " : v < -0.00005 ? "▼ " : "");
const agentOf = (id) => (state.snap ? state.snap.agents.find((a) => a.id === id) : null);
const MODE_CLS = { beast: "beast", scalp: "scalp", long: "long" };

/* ---------- 통신 ---------- */
const api = {
  view: () => state.view,
  async get(path) {
    try {
      const r = await fetch(path, { cache: "no-store", credentials: "same-origin" });
      if (r.status === 401) { showLogin(); return null; }
      return r.ok ? await r.json() : null;
    } catch (e) { return null; }
  },
  async post(path, body) {
    try {
      const r = await fetch(path, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-Swarm": "1" }, body: JSON.stringify(body) });
      let js = null; try { js = await r.json(); } catch (e) { js = null; }
      return { status: r.status, body: js };
    } catch (e) { return { status: 0, body: null }; }
  },
};

/* ---------- 로그인 ---------- */
function showLogin(msg) {
  state.started = false;
  $("app").hidden = true; $("login").hidden = false;
  if (msg) $("loginErr").textContent = msg;
  $("lgUser").focus();
}
async function boot() {
  const me = await api.get("/api/me");
  if (!me) { showLogin("서버에 연결할 수 없습니다."); return; }
  if (!me.has_admin) { $("loginSub").textContent = "관리자 계정이 아직 없습니다. 터미널에서 python scripts/dashboard_auth.py add 아이디 를 실행하세요."; }
  if (me.user) startApp(me.label || "관리자"); else showLogin();
}
$("loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("loginErr").textContent = ""; $("loginBtn").disabled = true;
  const r = await api.post("/api/login", { user: $("lgUser").value, password: $("lgPw").value });
  $("loginBtn").disabled = false;
  if (r.status === 200) { $("lgPw").value = ""; startApp(r.body.label || "관리자"); }
  else if (r.status === 429) $("loginErr").textContent = `시도가 너무 많습니다. ${Math.ceil((r.body.retry_after || 900) / 60)}분 뒤에 다시 하세요.`;
  else if (r.status === 503) $("loginErr").textContent = "관리자 계정이 없습니다. 터미널에서 먼저 만드세요.";
  else if (r.status === 0) $("loginErr").textContent = "서버에 연결할 수 없습니다.";
  else $("loginErr").textContent = "아이디 또는 비밀번호가 맞지 않습니다.";
});

function startApp(user) {
  state.user = user;
  $("login").hidden = true; $("app").hidden = false;
  if (state.started) return;
  state.started = true;
  Trading.init(api, { onPane: renderPane });
  Trading.applyColors();
  poll(); loadTickers(); pollJob();
}

/* ---------- 자동 시작 스위치 ---------- */
$("autoStart").addEventListener("change", async () => {
  const on = $("autoStart").checked;
  if (on && !window.confirm("미국장이 열릴 때마다 모의투자 사이클을 자동으로 시작합니다. Claude 사용량이 듭니다. 켤까요?")) { $("autoStart").checked = false; return; }
  await command("auto_start", { on });
});

/* ---------- 명령 버튼 ---------- */
const CONFIRM = {
  start: "최고 조율자와 투자팀의 투자 사이클을 시작합니다(모의투자, Claude 사용량이 듭니다). 계속할까요?",
  stop: "진행 중인 작업을 멈추고 자동 집행을 해제합니다. 계속할까요?",
  pause: "신규 주문을 중단합니다. 계속할까요?",
  resume: "긴급 정지를 해제합니다. 계속할까요?",
  send_journal: "오늘 매매일지 엑셀을 텔레그램으로 보냅니다. 계속할까요?",
  end_replay: "재현 화면을 끝내고 실시간 데이터로 돌아갑니다. 가상 보유 종목은 그대로입니다. 계속할까요?",
  shutdown: "사이클을 멈추고 대시보드와 수집기를 모두 끕니다. 이 화면도 끊깁니다. 계속할까요?",
};
function say(text, bad) { const m = $("cmdMsg"); m.textContent = text; m.title = text; m.classList.toggle("bad", !!bad); }
async function command(action, extra) {
  say("처리 중…");
  const r = await api.post("/api/command", { action, ...(extra || {}) });
  if (r.status === 401) { showLogin("세션이 만료되었습니다. 다시 로그인하세요."); return; }
  const msg = (r.body && r.body.message) || `서버(${window.location.host})에 연결할 수 없습니다${r.status ? ` (응답 ${r.status})` : ""}. 주소가 127.0.0.1:8501 인지 확인하세요.`;
  say(msg.split("\n")[0], r.status !== 200);
  if ((action === "status" || action === "mode_info") && r.status === 200) window.alert(msg);
  if (action === "mode" && r.status !== 200 && state.snap) $("modeSel").value = state.snap.status.mode;
  state.etag = null; state.jobWatch = true; poll(); loadTickers(); pollJob(); loadUsage(); setTimeout(loadUsage, 6000);
}
document.querySelectorAll("button[data-cmd]").forEach((b) => b.addEventListener("click", async () => {
  const action = b.dataset.cmd, extra = {};
  if (action === "start") extra.mode = $("modeSel").value;
  if (action === "panic_sell") {
    const typed = window.prompt("모의 장부의 모든 보유 종목을 청산하고 매매를 중단합니다.\n계속하려면 '전량청산' 을 입력하세요.");
    if (typed === null) return;
    extra.confirm = typed.trim();
  } else if (CONFIRM[action] && !window.confirm(CONFIRM[action])) return;
  b.disabled = true;
  try { await command(action, extra); } finally { b.disabled = false; }
}));
$("modeSel").addEventListener("change", () => command("mode", { mode: $("modeSel").value }));
async function pollJob() {
  if (!state.started) return;
  const j = await api.get("/api/job");
  if (!j) return;
  if (j.running) { state.jobWatch = true; say(`실행 중: ${j.label} (${String(j.started).slice(11, 19)} 시작)`); }
  else if (state.jobWatch && j.label) {
    state.jobWatch = false;
    const last = (j.log || "").trim().split("\n").slice(-3).join(" / ");
    say(`끝남: ${j.label}${last ? " · " + last : ""}`, /FAIL|Error|error/.test(last));
  }
}

/* ---------- 색상(한국식/미국식) ---------- */
function setColors(mode, save) {
  document.documentElement.setAttribute("data-colors", mode);
  $("colorBtn").textContent = mode === "kr" ? "색상 한국식" : "색상 미국식";
  if (save) { try { localStorage.setItem("swarm_colors", mode); } catch (e) { /* 저장 불가는 무시 */ } }
  if (window.Trading) Trading.applyColors();
}
$("colorBtn").addEventListener("click", () => setColors(document.documentElement.getAttribute("data-colors") === "kr" ? "us" : "kr", true));
try { const c = localStorage.getItem("swarm_colors"); if (c === "us" || c === "kr") setColors(c, false); else setColors("kr", false); } catch (e) { setColors("kr", false); }

/* ---------- 메시지 ---------- */
function disp(a) { return a.role; }   // 이름 대신 맡은 역할을 표시한다
function visibleMessages() {
  const all = state.snap.messages;
  if (!state.replay) return all;
  const r = state.replay;
  return all.filter((m) => m.channel !== r.channel || r.shown.has(m.id));
}
function chip(c) {
  const n = el("span", "chip " + (c.tone || "flat"));
  n.appendChild(el("b", null, c.t));
  if (c.v) n.appendChild(el("span", null, c.v));
  return n;
}
function avatarEl(a, extra) {
  const s = Avatars.make(a);
  s.addEventListener("click", () => openAgent(a.id));
  if (extra) s.classList.add(extra);
  return s;
}
// 대화 시각: 서버가 준 "YYYY-MM-DDTHH:MM:SS"(이 맥의 시간 = 한국시간)를 그대로 읽는다
const WEEK = ["일", "월", "화", "수", "목", "금", "토"];
function dayOf(ts) { return ts ? String(ts).slice(0, 10) : null; }
function dayLabel(day) {
  const [y, mo, d] = day.split("-").map(Number);
  return `${y}년 ${mo}월 ${d}일 (${WEEK[new Date(y, mo - 1, d).getDay()]})`;
}
function timeLabel(ts) {
  if (!ts) return "시각 기록 없음";
  const day = dayOf(ts), [, mo, d] = day.split("-");
  return `${mo}-${d} ${String(ts).slice(11, 19)}`;
}

function renderMessage(m, fresh) {
  if (m.agent === "SYSTEM") { const li = el("li", "sys"); li.appendChild(el("span", null, m.text)); return li; }
  const a = agentOf(m.agent);
  if (!a) return null;
  const li = el("li", "msg" + (m.kind === "veto" ? " veto-msg" : "") + (m.kind === "talk" ? " talk" : "") + (fresh ? " fresh" : ""));
  li.appendChild(avatarEl(a));
  const b = el("div", "bubble");
  const who = el("div", "who");
  who.appendChild(el("span", "nm", disp(a)));
  who.appendChild(el("span", "rl", a.name));
  who.appendChild(el("span", "model " + a.model, a.model));
  b.appendChild(who);
  b.appendChild(el("time", "msg-time num", timeLabel(m.ts)));
  const to = m.reply_to || m.to;
  if (to) { const r = agentOf(String(to).padStart(2, "0")); if (r) b.appendChild(el("p", "reply", `${disp(r)}에게`)); }
  b.appendChild(el("p", "text", m.text));
  if (m.kind === "approved") b.appendChild(el("span", "stamp approved", "승인"));
  if (m.kind === "veto") b.appendChild(el("span", "stamp veto", "거부"));
  if (m.orders && m.orders.length) {
    const t = el("div", "ticket");
    m.orders.forEach((o) => {
      const row = el("div", "ticket-row");
      row.appendChild(el("span", "tk", o.ticker));
      let ln = `${o.side === "SELL" ? "매도" : "매수"} ${o.qty}주, 지정가 ${usd(Number(o.limit))}`;
      if (o.stop) ln += `, 손절 ${usd(Number(o.stop))}`;
      if (o.target) ln += `, 목표 ${usd(Number(o.target))}`;
      row.appendChild(el("span", "ln num", ln));
      if (o.reason) row.appendChild(el("span", "why", o.reason));
      t.appendChild(row);
    });
    b.appendChild(t);
  }
  if (m.chips && m.chips.length) { const c = el("div", "chips"); m.chips.forEach((x) => c.appendChild(chip(x))); b.appendChild(c); }
  if (m.items && m.items.length) {
    const wrap = m.kind === "proposal" ? el("details", "more") : el("div");
    if (m.kind === "proposal") wrap.appendChild(el("summary", null, `종목별 근거 ${m.items.length}개 보기`));
    const ul = el("ul", "items"); m.items.forEach((t) => ul.appendChild(el("li", null, t))); wrap.appendChild(ul); b.appendChild(wrap);
  }
  li.appendChild(b);
  return li;
}
function typingRow(agentId, label) {
  const a = agentOf(agentId);
  if (!a) return null;
  const li = el("li", "msg typing");
  li.appendChild(avatarEl(a));
  const b = el("div", "bubble"), who = el("div", "who");
  who.appendChild(el("span", "nm", disp(a))); who.appendChild(el("span", "rl", label)); b.appendChild(who);
  const d = el("span", "dots"); d.appendChild(el("i")); d.appendChild(el("i")); d.appendChild(el("i")); b.appendChild(d);
  li.appendChild(b);
  return li;
}
function channelMessages(ch) {
  const structured = visibleMessages().filter((m) => m.channel === ch);
  const talk = state.replay ? [] : (state.snap.talk || []).filter((m) => m.channel === ch).map((m, i) => Object.assign({ id: `talk-${ch}-${m.ts || i}-${i}` }, m));
  return structured.concat(talk);
}
function renderFeed() {
  const snap = state.snap, feed = $("feed");
  const nearBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 90;
  const all = channelMessages(state.channel);
  clear(feed);
  if (!all.length) {
    const e = el("li", "empty");
    const rn = snap.cycle.run;
    e.appendChild(el("b", null, state.channel === "trade" ? "아직 토론 기록이 없습니다" : "아직 개발 회의 기록이 없습니다"));
    if (state.channel === "trade" && rn) e.appendChild(el("span", null, `실행 ${rn.run_id}: ${RUN_KO[rn.status] || rn.status} · ${rn.stage || "-"} · 이 실행에서 기록된 발언이 아직 없습니다.` + (rn.last_error ? ` 마지막 오류: ${rn.last_error.text}` : "")));
    else e.appendChild(el("span", null, state.channel === "trade" ? "Claude Code에서 /start 를 보내면 여기에 대화가 쌓입니다." : "Claude Code에서 개발 점검을 실행하면 13~17번의 회의가 보입니다."));
    feed.appendChild(e);
  }
  const firstLoad = state.seen.size === 0;
  // 모든 발언에 시각이 있으면 시간순으로 섞고, 날짜가 바뀌는 곳에 구분 줄을 넣는다
  const spoken = all.filter((m) => m.agent !== "SYSTEM");
  const ordered = spoken.every((m) => m.ts)
    ? all.slice().sort((x, y) => (x.agent === "SYSTEM" ? -1 : y.agent === "SYSTEM" ? 1 : String(x.ts).localeCompare(String(y.ts))))
    : all;
  let lastDay = null;
  ordered.forEach((m) => {
    const day = dayOf(m.ts);
    if (day && day !== lastDay) { lastDay = day; const li = el("li", "sys day"); li.appendChild(el("span", null, dayLabel(day))); feed.appendChild(li); }
    const n = renderMessage(m, !firstLoad && !state.seen.has(m.id) && !state.replay); if (n) feed.appendChild(n);
  });
  channelMessages("trade").concat(channelMessages("dev")).forEach((m) => state.seen.add(m.id));
  let typing = null;
  if (state.replay && state.replay.channel === state.channel && state.replay.next) typing = typingRow(state.replay.next, "말할 차례");
  else if (!state.replay && state.channel === "trade" && snap.cycle.running && snap.cycle.next_agent) typing = typingRow(snap.cycle.next_agent, "생각하는 중");
  if (typing) feed.appendChild(typing);
  if (nearBottom || state.replay || firstLoad) feed.scrollTop = feed.scrollHeight;
  $("countTrade").textContent = channelMessages("trade").filter((m) => m.agent !== "SYSTEM").length;
  $("countDev").textContent = channelMessages("dev").length;
  const c = snap.cycle; let note = "";
  if (state.channel === "trade") {
    if (!c.date) note = "";
    else if (!c.is_today && !c.running) note = `오늘(${c.today}) 사이클은 아직 시작되지 않았습니다. 마지막 기록: ${c.date}`;
    else if (c.running) note = "진행 중입니다. 새 발언은 자동으로 나타납니다.";
  } else if (c.dev_date && c.dev_date !== c.today) note = `개발 회의의 마지막 기록: ${c.dev_date}`;
  $("roomNote").textContent = note;
}

/* ---------- 상단 바 ---------- */
function renderBar() {
  const s = state.snap, bar = clear($("barState")), isLive = s.view === "live";
  bar.appendChild(el("span", "pill " + (isLive ? "live" : "paper"), isLive ? "실전 장부" : "모의투자 장부"));
  if (s.status) bar.appendChild(el("span", "pill mode " + (MODE_CLS[s.status.mode] || ""), s.status.mode_ko));
  const m = s.market;
  if (m) { bar.appendChild(el("span", "pill plain", s.regime_ko[m.regime] || m.regime)); bar.appendChild(el("span", "pill plain num", `VIX ${Number(m.vix).toFixed(1)}`)); }
  if (s.portfolio && s.portfolio.halted) bar.appendChild(el("span", "pill halt", "긴급 정지 상태"));
  const fresh = el("span", "pill plain"); fresh.id = "fresh"; bar.appendChild(fresh);
  updateFresh();
}
function updateFresh() {
  const f = $("fresh"); if (!f) return;
  const sec = Math.round((Date.now() - state.lastOk) / 1000);
  if (state.failed) { f.className = "pill bad"; f.textContent = "서버에 연결되지 않습니다"; return; }
  f.className = "pill plain"; f.textContent = sec < 2 ? "방금 갱신" : `${sec}초 전 갱신`;
}

/* ---------- 왼쪽 열 ---------- */
function renderEquity() {
  const p = state.snap.portfolio, ev = $("equityValue"), sub = clear($("equitySub")), g = $("gauge");
  if (!p) { ev.textContent = "-"; sub.textContent = state.snap.view === "live" ? "실전 장부가 아직 없습니다." : "모의 장부가 아직 없습니다."; g.hidden = true; return; }
  ev.textContent = usd(p.equity);
  const line = (txt, v) => { const d = el("div", "num " + dir(v), txt); sub.appendChild(d); };
  line(`${arrow(p.day_pnl)}오늘 ${usd(p.day_pnl)} (${pct(p.day_pct, 2)})`, p.day_pnl);
  line(`${arrow(p.total_pnl)}누적 ${usd(p.total_pnl)} (${pct(p.total_pct, 2)})`, p.total_pnl);
  g.hidden = false;
  const cap = p.regime_cap, max = Math.max(cap || 0.2, p.equity_weight, 0.2) * 1.15;
  $("gaugeLabel").textContent = `주식 비중 ${(p.equity_weight * 100).toFixed(1)}%`;
  $("gaugeFill").style.width = Math.min(100, (p.equity_weight / max) * 100) + "%";
  const tick = $("gaugeTick"); tick.style.display = cap == null ? "none" : "block";
  if (cap != null) tick.style.left = (cap / max) * 100 + "%";
  $("gaugeNote").textContent = cap == null ? "국면 정보가 없습니다" : `${state.snap.regime_ko[state.snap.market.regime]} 국면 상한 ${(cap * 100).toFixed(0)}% · 최대낙폭 ${(p.drawdown * 100).toFixed(1)}%`;
}
const clock = (s) => (s ? new Date(s * 1000).toLocaleString("ko-KR", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }) : "-");
async function loadUsage() {
  if (!state.started || document.hidden) return;
  const d = await api.get("/api/usage");
  if (!d) return;
  const box = clear($("aiUsage"));
  if (!d.tools.length) { box.appendChild(el("p", "usage-meta", "처음 확인 중입니다. 잠시 뒤에 보입니다.")); return; }
  d.tools.forEach((t) => {
    const item = el("div", "usage-tool");
    item.appendChild(el("b", null, t.name));
    item.appendChild(el("span", "usage-meta", t.note));
    t.windows.forEach((w) => {
      const row = el("div", "usage-row");
      row.appendChild(el("span", null, w.label));
      row.appendChild(el("span", "num", `남음 ${w.left}% · 사용 ${w.used}%`));
      const bar = el("progress", w.left < 10 ? "low" : w.left < 30 ? "mid" : "ok"); bar.max = 100; bar.value = w.left;
      bar.setAttribute("aria-label", `${t.name} ${w.label} 남은 양 ${w.left}%`);
      item.appendChild(row); item.appendChild(bar);
      if (w.resets) item.appendChild(el("span", "usage-meta", `초기화 ${clock(w.resets)}`));
    });
    const age = t.ts ? Math.max(0, Math.round(Date.now() / 1000 - t.ts)) : null;
    item.appendChild(el("span", "usage-meta", t.ok ? `${age}초 전 확인` : age === null ? "읽지 못했습니다" : `지금은 읽지 못해 ${clock(t.ts)} 값입니다`));
    box.appendChild(item);
  });
}
let orgTimer = null, orgSig = "";
async function loadOrg() {
  const d = await api.get("/api/org");
  if (!d) return;
  const sig = JSON.stringify(d), changed = orgSig && sig !== orgSig;
  if (sig === orgSig && $("orgBody").firstChild) return;
  orgSig = sig;
  const body = $("orgBody"), top = body.scrollTop;
  clear(body);
  body.appendChild(el("p", "org-root", "주인님 ▸ 00 최고 조율자 ▸ 아래 세 조직"));
  d.companies.forEach((c) => {
    const box = el("section", "org-co");
    box.appendChild(el("h3", null, `${c.name} — ${c.note}`));
    c.groups.forEach((g) => {
      box.appendChild(el("h4", null, g.team));
      const ul = el("ul", "org-list");
      g.members.forEach((m) => {
        const li = el("li");
        li.appendChild(el("span", null, `${m.id ? m.id + " " : ""}${m.name} `));
        li.appendChild(el("span", "org-model", `(${m.model})`));
        ul.appendChild(li);
      });
      box.appendChild(ul);
    });
    body.appendChild(box);
  });
  body.scrollTop = top;
  $("orgSub").textContent = changed ? "방금 모델 설정이 바뀌어 반영했습니다." : "괄호 안은 지금 쓰는 모델입니다. 열어 두면 5초마다 확인합니다.";
}
function openOrg() {
  orgSig = ""; clear($("orgBody")); $("orgBody").appendChild(el("p", "org-sub", "불러오는 중입니다."));
  $("orgDlg").showModal(); loadOrg();
  clearInterval(orgTimer); orgTimer = setInterval(loadOrg, 5000);
}
$("orgBtn").addEventListener("click", openOrg);
$("orgClose").addEventListener("click", () => $("orgDlg").close());
$("orgDlg").addEventListener("close", () => clearInterval(orgTimer));
function renderWork() {
  const rows = (state.snap.work || []).slice().reverse();
  $("workCard").hidden = !rows.length;
  const ol = clear($("work")), mark = { run: "● 진행", done: "✓ 완료", fail: "✕ 실패" };
  rows.forEach((r) => {
    const li = el("li", `work-${r.status}`);
    li.appendChild(el("span", "work-meta", `${String(r.ts || "").slice(5, 16).replace("T", " ")} ${mark[r.status] || ""}`));
    li.appendChild(el("span", null, r.text));
    ol.appendChild(li);
  });
}
const AG_LABEL = { QUEUED: ["○", "대기"], RUNNING: ["●", "작업 중"], COMPLETED: ["✓", "완료"], FAILED: ["✕", "실패"], SKIPPED: ["–", "생략"], VETOED: ["⛔", "거부"], UNKNOWN: ["?", "확인 불가"] };
const RUN_KO = { queued: "대기열", running: "진행 중", waiting: "대기 중", completed: "완료", failed: "실패", cancelled: "중단", stale: "멈춤(오래됨)" };
const RUN_TYPE_KO = { replay: "과거 장 재생", paper: "실시간 모의투자", backtest: "백테스트", shadow: "섀도 운용" };
function renderSteps() {
  const s = state.snap, c = s.cycle, ol = clear($("steps")), run = c.run;
  $("stageNow").textContent = run
    ? `${RUN_TYPE_KO[run.run_type] || run.run_type} · ${RUN_KO[run.status] || run.status} · ${run.stage || "-"}`
    : (s.status && s.status.stage) ? s.status.stage : (c.running ? "사이클 진행 중" : c.complete && c.is_today ? "오늘 사이클 완료" : "대기 중");
  const vetoes = new Set(s.messages.filter((m) => m.kind === "veto").map((m) => m.agent));
  const ag = {}; if (run) run.agents.forEach((a) => { ag[a.id] = a; });
  s.pipeline.forEach((id) => {
    const a = agentOf(id); if (!a) return;
    let cls, lab = null;
    if (run) {
      const st = ag[id] && ag[id].state;
      cls = st ? "st-" + st.toLowerCase() + (st === "RUNNING" ? " now" : "") : "st-none";
      lab = st ? AG_LABEL[st] : ["", "이번 실행 미투입"];
    } else cls = c.done.includes(id) ? (vetoes.has(id) ? "done veto" : "done") : (c.running && c.next_agent === id ? "now" : "");
    const li = el("li", cls); li.appendChild(el("span", "dot")); li.appendChild(el("span", null, disp(a)));
    if (lab) { li.appendChild(el("span", "st-text", `${lab[0]} ${lab[1]}`.trim())); li.setAttribute("aria-label", `${disp(a)} ${lab[1]}`); }
    li.addEventListener("click", () => openAgent(id)); ol.appendChild(li);
  });
  const sum = $("stepsSummary");
  if (sum) {
    if (!run) sum.textContent = "이번 실행에 투입된 에이전트: 확인 불가 (실행 기록 없음)";
    else {
      const n = run.agents.length, act = (run.active || []).map((i) => { const a = agentOf(i); return a ? disp(a) : i; });
      sum.textContent = `실행 ${run.run_id} · 이번 실행 투입 ${n}명 / 조직도 등록 ${s.pipeline.length}명 · ` +
        (act.length ? `작업 중: ${act.join(", ")}` : `현재 실행 중인 에이전트 없음 (${RUN_KO[run.status] || run.status}${run.recovery ? ": " + run.recovery : ""})`);
    }
  }
}
function renderHoldings() {
  const box = clear($("holdings")), p = state.snap.portfolio;
  if (!p || !p.holdings.length) { box.appendChild(el("p", "empty-hint", p ? `보유 종목이 없습니다. 현금 ${usd(p.cash)}` : "장부가 아직 없습니다.")); return; }
  p.holdings.forEach((h) => {
    const r = el("div", "row"); r.setAttribute("role", "button"); r.tabIndex = 0;
    const l = el("div"); l.appendChild(el("div", "t", h.ticker)); l.appendChild(el("div", "s num", `${h.qty}주 · 비중 ${(h.weight * 100).toFixed(1)}%`));
    const rr = el("div", "r num"); rr.appendChild(el("div", dir(h.pnl_pct), `${arrow(h.pnl_pct)}${pct(h.pnl_pct, 1, false)}`));
    rr.appendChild(el("div", "s", h.stop_gap == null ? "손절가 없음" : `손절까지 ${pct(-Math.abs(h.stop_gap), 1, false)}`));
    r.appendChild(l); r.appendChild(rr);
    const go = () => Trading.select(h.ticker);
    r.addEventListener("click", go); r.addEventListener("keydown", (e) => { if (e.key === "Enter") go(); });
    box.appendChild(r);
  });
  box.appendChild(el("p", "empty-hint", `현금 ${usd(p.cash)}`));
}
function renderMarket() {
  const box = clear($("market")), m = state.snap.market;
  if (!m) { box.appendChild(el("p", "empty-hint", "시장 데이터가 아직 없습니다.")); return; }
  const add = (k, v) => { const r = el("div", "kv"); r.appendChild(el("span", null, k)); r.appendChild(el("span", "num", v)); box.appendChild(r); };
  add("국면", `${state.snap.regime_ko[m.regime] || m.regime}`); add("VIX", Number(m.vix).toFixed(1));
  if (m.qqq) { add("QQQ", usd(m.qqq.close)); add("200일선 대비", pct(m.qqq.close / m.qqq.sma200 - 1, 1)); add("QQQ RSI", Number(m.qqq.rsi).toFixed(1)); }
  add("데이터", m.data_source === "YFINANCE" ? "실데이터" : m.data_source);
}

/* ---------- 하단 패널(뉴스·주문·일지) ---------- */
function table(headers, rows) {
  const t = el("table", "orders-t"), h = el("tr"), th = el("thead"), tb = el("tbody");
  headers.forEach((x) => h.appendChild(el("th", null, x))); th.appendChild(h); t.appendChild(th);
  rows.forEach((cells) => { const r = el("tr"); cells.forEach((v) => r.appendChild(el("td", null, String(v ?? "-")))); tb.appendChild(r); });
  t.appendChild(tb);
  return t;
}
async function renderPane(p) {
  const body = $("paneBody");
  if (p === "orders") clear(body);
  if (p === "perf") {
    const d = await api.get(`/api/performance?view=${state.view}`);
    if (Trading.pane() !== "perf" || !d) return;
    const sig = JSON.stringify(d);
    if (sig === state.perfSig && body.firstChild) return;
    state.perfSig = sig; clear(body);
    if (state.perfChart) { state.perfChart.remove(); state.perfChart = null; }
    const na = (v, f) => (v === null || v === undefined ? "-" : f(v));
    const grid = el("div", "stats");
    [["총자산", usd(d.equity)], ["누적 수익률", pct(d.total_return, 2)], ["최대낙폭", pct(d.mdd, 2, false)], ["실현손익", usd(d.realized)],
      ["매수 / 매도", `${d.buys} / ${d.sells}`], ["승률", na(d.win_rate, (v) => pct(v, 0, false))], ["평균 이익", na(d.avg_win, usd)],
      ["평균 손실", na(d.avg_loss, usd)], ["손익비(PF)", na(d.profit_factor, String)], ["거부된 주문", String(d.rejected)],
      ["거래당 기대손익", na(d.expectancy, usd)], ["최장 연속 손실", `${d.worst_streak}번`]]
      .forEach(([k, v]) => { const c = el("div", "stat"); c.appendChild(el("span", null, k)); c.appendChild(el("b", "num", v)); grid.appendChild(c); });
    body.appendChild(grid);
    const title = (t) => body.appendChild(el("div", "news-day", t));
    if (d.scorecard) {
      const s = d.scorecard;
      title("성적표: 에이전트 · 규칙만 · QQQ");
      if (s.days) {
        const p = (v) => (v === null || v === undefined ? "-" : pct(v, 2));
        body.appendChild(table(["구분", "누적 수익률", "최대낙폭", "샤프"], [["에이전트", s.agents], ["규칙만 (에이전트 없음)", s.rules], ["QQQ 보유", s.qqq]]
          .map(([k, x]) => [k, p(x.total), x.mdd === null ? "-" : pct(x.mdd, 2, false), x.sharpe === null ? "-" : String(x.sharpe)])));
      }
      body.appendChild(el("p", "news-line", s.verdict));
    }
    if (d.experiments && d.experiments.runs) body.appendChild(el("p", "news-line", `과거 검증 ${d.experiments.runs}회 · 시험한 조합 ${d.experiments.tried}개 · 통과 ${d.experiments.passed}개 (우연으로도 약 ${d.experiments.expected_by_luck}개)`));
    if (d.integrity) body.appendChild(el("p", "news-line", d.integrity.problems.length ? `장부 점검 이상: ${d.integrity.problems.join(" · ")}` : `장부 점검 이상 없음 (${d.integrity.date})`));
    title("오늘의 손실 방지");
    body.appendChild(el("p", "news-line", d.guard.blocked ? `손실 ${d.guard.streak}번 연속: 오늘 신규 매수 중단`
      : `연속 손실 ${d.guard.streak}번 (3번이면 오늘 매수 중단)${d.guard.no_rebuy.length ? ` · 재매수 금지 ${d.guard.no_rebuy.join(", ")}` : ""}${d.guard.relative_strength ? " · QQQ보다 약한 종목 차단 중" : ""}`));
    if (d.by_mode.length) {
      title("모드별 성과");
      body.appendChild(table(["모드", "청산", "승률", "실현손익"], d.by_mode.map((m) => [m.mode, String(m.closed), pct(m.win_rate, 0, false), usd(m.realized)])));
    }
    if (d.backtest) {
      title(`진입 규칙 과거 검증 (${d.backtest.from} ~ ${d.backtest.to})`);
      const r = (v) => na(v, (x) => `${x > 0 ? "+" : ""}${x.toFixed(2)}R`);
      body.appendChild(table(["모드", "조건", "앞 기간", "뒤 기간", "거래 수"], d.backtest.rows.map((x) => [x.mode, x.rule, r(x.before), r(x.after), String(x.n)])));
      body.appendChild(el("p", "news-line", "R = 손절까지의 거리를 1로 본 거래당 평균 손익. 음수는 과거에 손실이었다는 뜻입니다. 지금 목록의 종목만 본 결과라 실제보다 좋게 나올 수 있고, 앞으로의 수익을 보장하지 않습니다."));
    }
    if (d.intraday && d.intraday.report.length) {
      title("단타 분봉·지수 (지금)");
      d.intraday.report.forEach((l) => body.appendChild(el("p", "news-line", l)));
    }
    if (d.intraday && d.intraday.rows.length) {
      title(`분봉 진입 방식 검증 (${d.intraday.from} ~ ${d.intraday.to}, ${d.intraday.days}거래일)`);
      const two = (v) => v.map((x) => (x === null || x === undefined ? "-" : `${x > 0 ? "+" : ""}${x.toFixed(2)}%`)).join(" / ");
      body.appendChild(table(["방식", "조건", "비용 전 앞/뒤", "비용 후 앞/뒤", "거래 수"], d.intraday.rows.map((x) => [x.rule, x.filter, two(x.gross), two(x.net), String(x.n)])));
      body.appendChild(el("p", "news-line", d.intraday.passed.length ? `통과: ${d.intraday.passed.join(", ")}` : "비용을 뺀 뒤 두 기간 모두 이익인 방식은 없습니다."));
    }
    if (d.engines && d.engines.research) {
      title("전 종목 공식 연구 판정");
      d.engines.research.forEach((l) => body.appendChild(el("p", "news-line", l)));
    }
    if (d.engines && d.engines.reports.length) {
      title("스윙·장기 엔진 (지금)");
      d.engines.reports.forEach((l) => body.appendChild(el("p", "news-line", l)));
    }
    if (d.engines && d.engines.long.length) {
      title(`장기 전략 비교 (${d.engines.from} ~ ${d.engines.to})`);
      body.appendChild(table(["방식", "연 수익률", "최대낙폭", "샤프"], d.engines.long.map((x) => [x.name, na(x.cagr, (v) => pct(v, 0)), na(x.mdd, (v) => pct(v, 0, false)), na(x.sharpe, String)])));
      body.appendChild(el("p", "news-line", `${d.engines.passed.length ? `통과: ${d.engines.passed.join(", ")}` : "균등보유보다 두 기간 모두 나은 방식은 없습니다."} 지금 목록의 종목으로 과거를 본 것이라 수익률이 크게 부풀어 있습니다.`));
    }
    if (d.curve.length < 2 || typeof LightweightCharts === "undefined") {
      body.appendChild(el("p", "empty-hint", "자산 곡선은 하루 보고서가 이틀 이상 쌓이면 그려집니다."));
    } else {
      const host = el("div", "perf-chart"); body.appendChild(host);
      state.perfChart = LightweightCharts.createChart(host, { autoSize: true, layout: { background: { type: "solid", color: "transparent" }, textColor: "#8d96a8", attributionLogo: false }, grid: { vertLines: { visible: false } } });
      state.perfChart.addAreaSeries({ lineColor: "#0a84ff", topColor: "rgba(10,132,255,.3)", bottomColor: "rgba(10,132,255,0)" }).setData(d.curve);
      state.perfChart.timeScale().fitContent();
    }
  } else if (p === "fut") {
    const d = await api.get(`/api/futures?view=${state.view}`);
    if (Trading.pane() !== "fut" || !d) return;
    clear(body);
    body.appendChild(el("div", "news-day", "선물 모의 장부"));
    body.appendChild(el("p", "news-line", d.note));
    const mp = d.margin_used_pct === null ? "-" : `${(d.margin_used_pct * 100).toFixed(1)}%`;
    body.appendChild(table(["항목", "값"], [["자산(미실현 포함)", `$${d.equity.toLocaleString()}`], ["미실현 손익", `$${d.unrealized}`],
      ["보유 종목", String(d.positions)], ["증거금 사용률", `${mp} (60% 초과 신규 금지 · 80% 초과 전량 정리)`],
      ["손절 시 예상 손실(갭 1.5배)", `$${d.open_stop_loss_usd}`], ["전량 정리 필요", d.flatten_needed ? "예" : "아니오"]]));
    if (!d.rows.length) body.appendChild(el("p", "empty-hint", "보유 중인 선물이 없습니다."));
    else body.appendChild(table(["종목", "방향", "계약", "진입", "현재", "손절", "목표", "만기", "손익($)"],
      d.rows.map((r) => [r.symbol, r.side === "BUY" ? "매수" : "매도", String(r.qty), String(r.entry), String(r.last), String(r.stop), String(r.target), r.expiry, String(r.pnl)])));
  } else if (p === "sys") {
    const d = await api.get("/api/system");
    if (Trading.pane() !== "sys" || !d) return;
    const top = body.scrollTop;
    clear(body);
    const head = (t) => body.appendChild(el("div", "news-day", t));
    head("실행 중인 기능");
    body.appendChild(table(["기능", "상태"], d.services.map((s) => [s.name, s.running ? "● 켜짐" : "○ 꺼짐"])));
    if (d.services.some((s) => !s.running)) {
      const b = el("button", "mini", "꺼진 수집기 켜기"); b.type = "button"; b.addEventListener("click", () => command("restart_services")); body.appendChild(b);
    }
    head("자동 시작");
    body.appendChild(el("p", "news-line", `${d.auto.enabled ? "켜짐" : "꺼짐"} · 다음 개장(한국시간) ${d.auto.next || "-"}${d.auto.last ? ` · 마지막 시도 ${d.auto.last_date}: ${d.auto.last}` : ""}`));
    const ago = (s) => (s === null ? "없음" : s < 90 ? `${s}초 전` : s < 5400 ? `${Math.round(s / 60)}분 전` : `${Math.round(s / 3600)}시간 전`);
    head("데이터 갱신");
    body.appendChild(table(["데이터", "마지막 갱신"], d.fresh.map((f) => [f.name, ago(f.age)])));
    head("최근 오류");
    if (!d.errors.length) body.appendChild(el("p", "news-line", "최근 오류가 없습니다."));
    d.errors.forEach((e) => body.appendChild(el("p", "news-line", e)));
    head("최근 명령 기록");
    if (!d.actions.length) body.appendChild(el("p", "news-line", "아직 없습니다."));
    else body.appendChild(table(["시각", "명령", "결과"], d.actions.map((a) => [String(a.ts).replace("T", " "), a.action, a.result])));
    body.scrollTop = top;
  } else if (p === "journal") {
    const j = await api.get(`/api/journal${state.journalDate ? `?date=${state.journalDate}` : ""}`);
    if (Trading.pane() !== "journal" || !j) return;
    const top = body.scrollTop;
    clear(body);
    const bar = el("div", "chips");
    const pick = el("select", "mini");
    (j.dates.includes(j.date) ? j.dates : [...j.dates, j.date]).slice().reverse().forEach((d) => { const o = el("option", null, `${d} 거래일`); o.value = d; pick.appendChild(o); });
    pick.value = j.date; pick.setAttribute("aria-label", "거래일 선택");
    pick.addEventListener("change", () => { state.journalDate = pick.value; renderPane("journal"); });
    const link = el("a", "dl", "⬇ 엑셀 내려받기");
    link.setAttribute("href", `/api/journal.xlsx?date=${j.date}&view=${state.view}`); link.setAttribute("download", "");
    bar.appendChild(pick); bar.appendChild(link); body.appendChild(bar);
    if (!j.rows.length) { body.appendChild(el("p", "empty-hint", "이 거래일에 기록된 매매가 없습니다.")); return; }
    body.appendChild(table(["시각(한국)", "종목", "구분", "상태", "수량", "가격", "금액", "실현손익", "수수료", "근거"],
      j.rows.slice().reverse().map((r) => [r.time_kst, r.ticker, r.side === "SELL" ? "매도" : "매수", r.status, r.qty,
        r.price != null ? usd(Number(r.price)) : "-", r.amount ? usd(Number(r.amount)) : "-", r.realized_pnl != null ? usd(Number(r.realized_pnl)) : "-", r.fee != null ? usd(Number(r.fee), 3) : "-", r.reason || ""])));
    body.scrollTop = top;
  } else if (p === "news") {
    const sym = Trading.selected();
    const n = await api.get(`/api/news${sym ? `?symbol=${encodeURIComponent(sym)}` : ""}`);
    if (Trading.pane() !== "news" || sym !== Trading.selected() || !n) return;
    const top = body.scrollTop;                 // 10초마다 다시 그려도 읽던 위치 유지
    clear(body);
    const head = (text) => body.appendChild(el("div", "news-line h", text));
    // 모든 시각은 한국시간. 날짜가 바뀔 때마다 구분 줄을 넣고, 줄마다 날짜·시각을 앞에 붙인다.
    const kst = (ts, opt) => new Intl.DateTimeFormat("ko-KR", { timeZone: "Asia/Seoul", hourCycle: "h23", ...opt }).format(new Date(ts * 1000));
    const when = (ts) => (ts ? `${kst(ts, { month: "2-digit", day: "2-digit", weekday: "short" })} ${kst(ts, { hour: "2-digit", minute: "2-digit", second: "2-digit" })}` : "시각 미상");
    const list = (items) => {
      let day = null;
      items.slice().sort((a, b) => b.ts - a.ts).forEach((i) => {
        const d = i.ts ? kst(i.ts, { year: "numeric", month: "long", day: "numeric", weekday: "long" }) : "시각을 알 수 없는 글";
        if (d !== day) { day = d; body.appendChild(el("div", "news-day", d)); }
        const r = el("div", "news-row");
        r.appendChild(el("time", "num", when(i.ts)));
        r.appendChild(el("span", "news-src", i.src + (i.mood === "Bullish" ? " · 강세" : i.mood === "Bearish" ? " · 약세" : "")));
        r.appendChild(el("span", "news-title", i.title));
        body.appendChild(r);
      });
    };
    const bar = el("div", "chips");
    [["sym", sym ? `${sym} 종목` : "선택 종목"], ["trend", "커뮤니티 화제"], ["market", `전체 뉴스 ${n.market.length}`]].forEach(([k, label]) => {
      const c = el("button", "mini", label); c.type = "button"; c.setAttribute("aria-pressed", String(state.newsTab === k));
      c.addEventListener("click", () => { state.newsTab = k; body.scrollTop = 0; renderPane("news"); });
      bar.appendChild(c);
    });
    body.appendChild(bar);
    if (state.newsTab === "trend") {
      head("Reddit(ApeWisdom 집계)·StockTwits 에서 많이 언급되는 종목. 화제라는 것이 매수 근거는 아닙니다.");
      head(`집계 시각 ${when(n.trends_ts)} (한국시간)`);
      if (!n.trends.length) head("수집 중입니다.");
      else body.appendChild(table(["순위", "종목", "언급(24시간)", "하루 전", "출처"], n.trends.map((t, i) => [i + 1, t.symbol, t.mentions || "-", t.prev || "-", t.sources.join(", ")])));
    } else if (state.newsTab === "market") {
      head(`마지막 수집 ${when(n.market_ts)} · 한국시간 · 외부 글이며 검증되지 않았습니다${n.market_errors.length ? " · 수집 실패: " + n.market_errors.join(", ") : ""}`);
      list(n.market);
    } else if (sym) {
      head(`마지막 수집 ${when(n.ts)} (한국시간)`);
      head(`${sym} 뉴스 · 공시`);
      if (n.news.length) list(n.news); else head(n.ts ? "새 소식이 없습니다." : "수집 중입니다. 몇 초 뒤 나타납니다.");
      head(`${sym} 커뮤니티 (검증되지 않은 개인 의견)`);
      if (n.community.length) list(n.community); else head(n.ts ? "글이 없습니다." : "수집 중입니다.");
      if (n.errors.length) head(`수집 실패: ${n.errors.join(", ")}`);
    }
    body.scrollTop = top;
  } else if (p === "orders") {
    const os = state.snap ? state.snap.proposal_orders : [];
    if (!os.length) { body.appendChild(el("p", "empty-hint", "오늘의 주문안이 아직 없습니다.")); return; }
    body.appendChild(table(["종목", "구분", "수량", "지정가", "손절", "근거"], os.map((o) => [o.ticker, o.side === "SELL" ? "매도" : "매수", o.qty,
      o.limit_price != null ? usd(Number(o.limit_price)) : "-", o.stop_loss != null ? usd(Number(o.stop_loss)) : "-", o.reason || ""])));
  }
}

/* ---------- 에이전트 소개창 ---------- */
function openAgent(id) {
  const a = agentOf(id), snap = state.snap, dlg = $("agentDlg");
  if (!a) return;
  const av = clear($("dlgAvatar")); av.appendChild(Avatars.make(a));
  $("dlgName").textContent = `${a.id}. ${a.role}`;
  $("dlgRole").textContent = `별명 ${a.name}`;
  const meta = clear($("dlgMeta"));
  [["모델", a.model], ["소속", TEAM[a.team].label], ["모드", a.mode === "TRADE" ? "투자 사이클" : "개발 점검"]].forEach(([k, v]) => { const d = el("div"); d.appendChild(el("dt", null, k)); d.appendChild(el("dd", null, v)); meta.appendChild(d); });
  $("dlgQuote").textContent = `“${a.quote}”`;
  $("dlgPersona").textContent = `${a.persona}. 지금(${snap.status.mode_ko})의 사고방식: ${snap.status.stances[id]}`;
  const last = snap.messages.filter((m) => m.agent === id).pop();
  $("dlgSaid").textContent = last ? last.text : "오늘은 아직 발언이 없습니다.";
  const raw = a.mode === "TRADE" ? snap.raw_steps.trade[id] : snap.raw_steps.dev[id];
  $("dlgRaw").textContent = raw ? JSON.stringify(raw, null, 2) : "원본 출력이 없습니다.";
  if (typeof dlg.showModal === "function") dlg.showModal();
}

/* ---------- 목표·손실 한도 ---------- */
function renderGoal() {
  const g = state.snap.portfolio && state.snap.portfolio.goal, box = $("goalBox");
  box.hidden = !g;
  if (!g) return;
  const r = g.day_return, lo = -g.limit, hi = g.target;
  $("goalLabel").textContent = `오늘 ${pct(r, 2)}`;
  $("goalLabel").setAttribute("class", "goal-label num " + dir(r));
  $("goalDot").style.left = `${Math.min(Math.max((r - lo) / (hi - lo), 0), 1) * 100}%`;
  $("goalDot").setAttribute("class", "goal-dot " + (r >= hi ? "hit" : r <= lo * 0.8 ? "danger" : ""));
  $("goalNote").textContent = `보유분 전부 손절 시 추가 -${usd(g.open_risk)} · 새 매수에 남은 손실 예산 ${usd(g.left)}`;
}

/* ---------- 모드 ---------- */
function renderMode() {
  const s = state.snap.status, l = s.limits, sel = $("modeSel");
  if (document.activeElement !== sel) sel.value = s.mode;
  sel.setAttribute("class", "mode-" + s.mode);
  $("startBtn").textContent = `▶ 투자 시작 /start ${{ beast: 1, scalp: 2, long: 3 }[s.mode]}`;
  const box = clear($("modeCard"));
  $("endReplay").hidden = !s.replay; $("replayTag").hidden = !s.replay;
  { const rn = state.snap.cycle && state.snap.cycle.run, live = rn && (rn.status === "running" || rn.status === "waiting" || rn.status === "queued");
    const base = s.sim_time ? `과거 장 재생: 한국 ${s.sim_time}` : `과거 시점 재현 중: 한국 ${s.replay} 까지의 데이터`;
    $("replayTag").textContent = !s.replay ? "" : live ? `${base} · 진행 중 (${rn.run_id})` : rn ? `${base} · ${RUN_KO[rn.status] || rn.status} — 지금 진행 중인 재생은 없습니다` : `${base} · 실행 기록 없음(진행 여부 확인 불가)`; }
  box.appendChild(el("p", "mode-name mode-" + s.mode, s.mode_ko));
  box.appendChild(el("p", "mode-text", s.common));
  const add = (k, v) => { const r = el("div", "kv"); r.appendChild(el("span", null, k)); r.appendChild(el("span", "num", v)); box.appendChild(r); };
  add("모드 자금", pct(l.alloc, 0, false)); add("종목당 상한", pct(l.single, 0, false)); add("동시 보유", `${l.positions}개`);
  add("손절폭", `${(l.stop[0] * 100).toFixed(1)}~${(l.stop[1] * 100).toFixed(0)}%`); add("최소 손익비", String(l.rr));
  add("보유 기간", l.hold); add("회의(뉴욕)", l.meetings.join(" "));
}

/* ---------- 전체 그리기 ---------- */
function renderAll() {
  if (!state.snap) return;
  if (state.snap.status) renderMode();
  if (state.snap.status && document.activeElement !== $("autoStart")) $("autoStart").checked = !!state.snap.status.auto_start;
  renderBar(); renderEquity(); renderGoal(); renderSteps(); renderWork(); renderFeed(); renderHoldings(); renderMarket();
  if (Trading.pane() === "orders") renderPane("orders");
  if (state.snap.status && state.snap.status.replay_symbol) Trading.follow(state.snap.status.replay_symbol);
  const names = {}; (state.snap.portfolio ? state.snap.portfolio.holdings : []).forEach((h) => { names[h.ticker] = h.name; }); Trading.setNames(names);
}

/* ---------- 다시 보기 ---------- */
function stopReplay() {
  if (state.replay && state.replay.timer) clearTimeout(state.replay.timer);
  state.replay = null; const b = $("replayBtn"); b.textContent = "토론 다시 보기"; renderAll();
}
function startReplay() {
  const ch = state.channel, list = state.snap.messages.filter((m) => m.channel === ch);
  if (!list.length) return;
  state.replay = { channel: ch, shown: new Set(), next: null, timer: null };
  $("replayBtn").textContent = "건너뛰기";
  let i = 0;
  const step = () => {
    const r = state.replay; if (!r) return;
    if (i >= list.length) { stopReplay(); return; }
    const m = list[i]; r.next = m.agent === "SYSTEM" ? null : m.agent; renderAll();
    r.timer = setTimeout(() => { if (!state.replay) return; r.shown.add(m.id); i += 1; r.next = null; renderAll(); r.timer = setTimeout(step, m.agent === "SYSTEM" ? 500 : 650); }, m.agent === "SYSTEM" ? 300 : 1100);
  };
  renderAll(); step();
}

/* ---------- 폴링 ---------- */
async function poll() {
  if (!state.started) return;
  try {
    const headers = state.etag ? { "If-None-Match": state.etag } : {};
    const res = await fetch(`/api/snapshot?view=${state.view}`, { headers, cache: "no-store", credentials: "same-origin" });
    if (res.status === 401) { showLogin("세션이 만료되었습니다. 다시 로그인하세요."); return; }
    state.failed = false; state.lastOk = Date.now();
    if (res.status === 200) { state.etag = res.headers.get("ETag"); state.snap = await res.json(); if (!state.replay) renderAll(); }
    else if (res.status !== 304) state.failed = true;
  } catch (e) { state.failed = true; }
  const off = $("offline");
  off.hidden = !state.failed;
  if (state.failed) off.textContent = `서버(${window.location.host})와 연결이 끊겼습니다. 주소가 127.0.0.1:8501 인지 확인하고, 꺼져 있으면 python scripts/services.py start 로 켜세요.`;
  updateFresh();
}
async function loadTickers() {
  if (!state.started) return;
  const t = await api.get(`/api/tickers?view=${state.view}`);
  if (t) Trading.setTickers(t.tickers);
}
function setView(v) {
  if (state.view === v) return;
  state.view = v; state.etag = null; state.seen = new Set();
  $("viewPaper").setAttribute("aria-pressed", String(v === "paper")); $("viewLive").setAttribute("aria-pressed", String(v === "live"));
  if (state.replay) stopReplay();
  poll(); loadTickers();
}
function setChannel(c) {
  state.channel = c;
  $("tabTrade").setAttribute("aria-selected", String(c === "trade")); $("tabDev").setAttribute("aria-selected", String(c === "dev"));
  if (state.replay) stopReplay(); else renderAll();
  $("feed").scrollTop = $("feed").scrollHeight;
}
$("viewPaper").addEventListener("click", () => setView("paper"));
$("viewLive").addEventListener("click", () => setView("live"));
$("tabTrade").addEventListener("click", () => setChannel("trade"));
$("tabDev").addEventListener("click", () => setChannel("dev"));
$("replayBtn").addEventListener("click", () => (state.replay ? stopReplay() : startReplay()));
$("agentDlg").addEventListener("click", (e) => { if (e.target === $("agentDlg")) $("agentDlg").close(); });

/* ---------- 연구 현황 화면 ---------- */
const VERDICT_KO = { READY_FOR_PAPER_RESEARCH: "모의 연구 준비됨", HOLD: "보류 (증거 부족)", REJECTED: "폐기" };
const STATUS_KO = { PASS: "통과", HOLD: "보류", REJECTED: "폐기", INSUFFICIENT_EVIDENCE: "증거 부족", UNVERIFIED: "미검증" };
const STATUS_CLS = { PASS: "ok", HOLD: "warn", REJECTED: "bad", INSUFFICIENT_EVIDENCE: "warn", UNVERIFIED: "dim" };
function badge(st) { return el("span", "badge " + (STATUS_CLS[st] || "dim"), STATUS_KO[st] || st); }
function rsCard(title, sub) {
  const c = el("section", "card rs-card"); c.appendChild(el("h2", null, title));
  if (sub) c.appendChild(el("p", "rs-sub", sub));
  return c;
}
async function renderResearch() {
  const d = await api.get("/api/research");
  if (!d || state.page !== "research") return;
  const v = clear($("rsVerdict"));
  v.className = "rs-verdict " + (d.verdict === "REJECTED" ? "bad" : d.verdict === "HOLD" ? "warn" : "ok");
  v.appendChild(el("p", "eyebrow", "연구 판정"));
  v.appendChild(el("b", null, VERDICT_KO[d.verdict] || d.verdict));
  v.appendChild(el("p", "rs-sub", d.reason || ""));
  const st = clear($("rsStats"));
  const have = d.docs.filter((x) => x.exists).length;
  [["연구 문서", `${have} / ${d.docs.length}`], ["모델 카드", String(d.model_cards)], ["가설", String(d.hypotheses.length)],
   ["시험 기록", `${d.trials.runs}회 · ${d.trials.tried}조합`], ["통과 기록", String(d.trials.passed)]]
    .forEach(([k, x]) => { const c = el("div", "stat"); c.appendChild(el("span", null, k)); c.appendChild(el("b", "num", x)); st.appendChild(c); });
  const g = clear($("rsGrid"));
  const gates = rsCard("검증 게이트", "하나라도 미검증이면 승격하지 않습니다.");
  gates.appendChild(table(["게이트", "기준", "상태"], d.gates.map((x) => [x.name, x.about, ""])));
  [...gates.querySelectorAll("tbody tr")].forEach((tr, i) => tr.lastChild.appendChild(badge(d.gates[i].status)));
  g.appendChild(gates);
  const hy = rsCard("가설 레지스트리", "사전 등록한 가설만 검증합니다. 실패도 기록합니다.");
  if (!d.hypotheses.length) hy.appendChild(el("p", "empty-hint", "등록된 가설이 없습니다. (data/research/hypotheses.json)"));
  else { hy.appendChild(table(["ID", "가설", "순성과", "상태", "이유"], d.hypotheses.map((h) => [h.id, h.name, h.net || "-", "", h.reason || "-"])));
    [...hy.querySelectorAll("tbody tr")].forEach((tr, i) => tr.children[3].appendChild(badge(d.hypotheses[i].status))); }
  g.appendChild(hy);
  const docs = rsCard("연구 문서", "docs/quant_research/");
  docs.appendChild(table(["문서", "내용", "상태"], d.docs.map((x) => [x.title, x.about, x.exists ? `작성됨 · ${clock(x.mtime)}` : "미작성"])));
  g.appendChild(docs);
  const roles = rsCard("연구 조직 역할", "저자는 자기 결과를 승인할 수 없고, 에이전트는 주문 권한이 없습니다.");
  roles.appendChild(table(["역할", "책임"], d.roles.map((r) => [r.name, r.duty])));
  g.appendChild(roles);
  const lit = rsCard("문헌 지도 (조사 시작점)", "전문 대조 전이라 모두 미확인입니다. 채택 목록이 아닙니다.");
  const ul = el("ul", "lit");
  d.literature.forEach((l) => {
    const li = el("li"), a = el("a", null, l.title); a.href = l.url; a.target = "_blank"; a.rel = "noopener noreferrer";
    li.appendChild(a); li.appendChild(el("span", "rs-sub", ` · ${l.use}`)); li.appendChild(badge("UNVERIFIED")); ul.appendChild(li);
  });
  lit.appendChild(ul); g.appendChild(lit);
  const n = rsCard("원칙"); d.notes.forEach((t) => n.appendChild(el("p", "news-line", t))); g.appendChild(n);
}
function setPage(p) {
  state.page = p;
  $("pageTrade").setAttribute("aria-pressed", String(p === "trade")); $("pageResearch").setAttribute("aria-pressed", String(p === "research"));
  $("pageTelemetry").setAttribute("aria-pressed", String(p === "telemetry"));
  $("tradeLayout").hidden = p !== "trade"; $("research").hidden = p !== "research"; $("telemetry").hidden = p !== "telemetry";
  if (p === "research") renderResearch();
  if (p === "telemetry") renderTelemetry();
}
$("pageTelemetry").addEventListener("click", () => setPage("telemetry"));
setInterval(() => { if (state.page === "telemetry") renderTelemetry(); }, 10000);
$("pageTrade").addEventListener("click", () => setPage("trade"));
$("pageResearch").addEventListener("click", () => setPage("research"));
setInterval(() => { if (state.page === "research") renderResearch(); }, 30000);

/* ---------- Cognitive Telemetry Stream (읽기 전용, 모든 동적 텍스트는 textContent) ---------- */
const FAM_KO = { claude: "Claude", gemini: "Gemini", quant: "퀀트", stat: "통계", ml: "머신러닝" };
const REG_KO = { BULL: "강세", SIDEWAYS: "횡보", VOLATILE: "변동성", CRASH: "붕괴" };
const GATE_STEPS = [["generated", "제안"], ["spec", "명세"], ["lookahead", "룩어헤드"], ["passed", "관문 통과"], ["shadow", "그림자"], ["scorecard", "성적표"], ["promoted", "모의승격"]];
const nnum = (v) => (typeof v === "number" && isFinite(v) ? v : null);
const fx = (v, d = 2) => (nnum(v) === null ? "-" : v.toFixed(d));
function bar(frac, cls) {
  const w = el("div", "tbar"), f = el("div", "tbar-fill " + (cls || ""));
  const n = nnum(frac); f.style.width = Math.max(0, Math.min(100, (n === null ? 0 : n) * 100)).toFixed(1) + "%";
  w.appendChild(f); return w;
}
function tcard(title) { const c = el("section", "card"); c.appendChild(el("h3", null, title)); return c; }
function kv(label, frac, text, cls) {
  const r = el("div", "trow"); r.appendChild(el("span", "tlabel", label)); r.appendChild(bar(frac, cls)); r.appendChild(el("span", "num", text)); return r;
}
function tensorTable(symbols) {
  const rows = [];
  Object.keys(symbols || {}).sort().forEach((sym) => {
    const e = symbols[sym] || {}, fused = e.fused || {};
    (Array.isArray(e.beliefs) ? e.beliefs : []).forEach((b) => {
      b = b || {};
      rows.push([sym, FAM_KO[b.family] || String(b.family || b.model_family || "-"), fx(b.p_up, 3), fx(b.expected_return_bps, 1), fx(b.return_std_bps, 1),
        fx(b.epistemic_uncertainty, 3), String(b.falsification_trigger || "-")]);
    });
    rows.push([sym, "융합", fx(fused.p_up, 3), fx(fused.expected_return_bps, 1), fx(fused.return_std_bps, 1), fx(fused.epistemic_uncertainty, 3),
      `JSD ${fx(fused.jsd, 3)} · 크기×${fx(fused.size_multiplier, 2)}${fused.need_more_data ? " · 데이터 부족" : ""}`]);
  });
  if (!rows.length) return el("p", "muted", "ANIP 텐서 데이터가 아직 없습니다.");
  return table(["종목", "모델가족", "p_up", "μ(bps)", "σ(bps)", "불확실성", "무효화조건/비고"], rows);
}
async function renderTelemetry() {
  const root = $("telemetry");
  const [d, rl] = await Promise.all([api.get("/api/telemetry"), api.get("/api/reports")]);
  if (state.page !== "telemetry") return;
  clear(root);
  if (!d) { root.appendChild(el("p", "muted", "텔레메트리를 불러오지 못했습니다.")); return; }
  const tel = d.telemetry || {}, anip = d.anip || {}, hyp = d.hypotheses || {};
  root.appendChild(el("h2", null, "Cognitive Telemetry Stream"));
  const c1 = tcard("ANIP 텐서 스트림 (종목 · 모델가족)");
  c1.appendChild(tensorTable(anip.symbols)); root.appendChild(c1);

  const c2 = tcard("Claude–Gemini 불일치(JSD)");
  const jm = nnum(tel.jsd_mean);
  c2.appendChild(kv("평균 JSD", jm === null ? 0 : jm / 0.693, fx(jm, 3), jm !== null && jm > 0.25 ? "bad" : "ok"));
  Object.keys(tel.jsd_by_symbol || {}).sort().forEach((s) => { const v = nnum(tel.jsd_by_symbol[s]); c2.appendChild(kv(s, v === null ? 0 : v / 0.693, fx(v, 3), v !== null && v > 0.25 ? "bad" : "ok")); });
  root.appendChild(c2);

  const c3 = tcard("HMM 국면 확률");
  const rp = tel.regime_posterior || {};
  ["BULL", "SIDEWAYS", "VOLATILE", "CRASH"].forEach((k) => c3.appendChild(kv(REG_KO[k], nnum(rp[k]), nnum(rp[k]) === null ? "-" : (rp[k] * 100).toFixed(1) + "%", k === "CRASH" ? "bad" : k === "VOLATILE" ? "warn" : "ok")));
  root.appendChild(c3);

  const c4 = tcard("RMT 시스템 위험");
  const rmt = tel.rmt || {}, ar = nnum(rmt.absorption_ratio);
  c4.appendChild(kv("흡수율", ar, ar === null ? "-" : (ar * 100).toFixed(1) + "%", ar !== null && ar > 0.8 ? "bad" : ar !== null && ar > 0.6 ? "warn" : "ok"));
  c4.appendChild(el("p", "muted num", `유효 순위 ${fx(rmt.effective_rank, 1)}`)); root.appendChild(c4);

  const c5 = tcard("알파 팩토리 관문");
  const hs = tel.hypotheses || {}, by = hyp.by_status || {};
  const ALIAS = { spec: "specified", lookahead: "lookahead_tested", passed: "gauntlet", promoted: "promoted_paper" };
  const cnt = (k) => (nnum(hs[k]) !== null ? hs[k] : nnum(by[k]) !== null ? by[k] : nnum(by[ALIAS[k]]) !== null ? by[ALIAS[k]] : 0);
  const steps = el("div", "tsteps");
  GATE_STEPS.forEach(([k, label], i) => { const s = el("div", "tstep"); s.appendChild(el("b", "num", String(cnt(k)))); s.appendChild(el("span", null, (i ? "→ " : "") + label)); steps.appendChild(s); });
  c5.appendChild(steps);
  const rej = el("div", null); rej.appendChild(el("b", null, `기각 ${nnum(hs.rejected) !== null ? hs.rejected : (hyp.rejected || []).length}건`));
  const ul = el("ul", "tlist"); (hyp.rejected || []).slice(-10).forEach((h) => ul.appendChild(el("li", null, `${h.id} ${h.statement} — ${h.reason || "사유 없음"}`)));
  rej.appendChild(ul); c5.appendChild(rej); root.appendChild(c5);

  const c6 = tcard("모델 교정 · LLM 쿼터");
  const ms = tel.model_scores || {}, rows = Object.keys(ms).sort().map((f) => [FAM_KO[f] || f, fx((ms[f] || {}).brier, 4), fx((ms[f] || {}).bss, 3), fx((ms[f] || {}).logloss, 4), String((ms[f] || {}).n ?? "-")]);
  c6.appendChild(rows.length ? table(["모델", "Brier", "BSS", "LogLoss", "표본"], rows) : el("p", "muted", "교정 점수가 아직 없습니다."));
  const lu = tel.llm_usage || {}, lrows = Object.keys(lu).sort().map((f) => { const u = lu[f] || {}; return [FAM_KO[f] || f, String(u.calls ?? 0), String(u.ok ?? 0), String(u.fail ?? 0), String(u.quota_hits ?? 0), u.cooldown_until ? clock(u.cooldown_until) : "-"]; });
  c6.appendChild(lrows.length ? table(["LLM", "호출", "성공", "실패", "쿼터 초과", "쿨다운 해제"], lrows) : el("p", "muted", "LLM 사용 기록이 없습니다."));
  root.appendChild(c6);

  const get = (k) => (tel[k] !== undefined && tel[k] !== null ? tel[k] : d[k]);
  const c8 = tcard("시장 · 정보이론 지표");
  const sv = (v, dg) => (nnum(v) === null ? "-" : v.toFixed(dg));
  const pe = get("permutation_entropy"), vx = get("vix"), vt = get("vetoes_today");
  const peVal = nnum(pe) !== null ? pe : (pe && typeof pe === "object" ? nnum(pe.value) : null);
  c8.appendChild(el("p", "num", `VIX ${sv(nnum(vx) !== null ? vx : (vx && nnum(vx.value)), 1)} · 순열 엔트로피 ${sv(peVal, 3)} · 오늘 거부 ${Array.isArray(vt) ? vt.length : nnum(vt) !== null ? vt : "-"}건`));
  const tl = get("transfer_entropy"), links = Array.isArray(tl) ? tl : (tl && Array.isArray(tl.links) ? tl.links : []);
  const lrows2 = links.filter((x) => x && typeof x === "object").slice(0, 12).map((x) => [String(x.src ?? "-"), String(x.dst ?? "-"), fx(x.te, 4)]);
  c8.appendChild(lrows2.length ? table(["원천", "대상", "TE"], lrows2) : el("p", "muted", "전달 엔트로피 링크: -"));
  root.appendChild(c8);

  const c9 = tcard("LLM 사용량 (Claude · Gemini · Codex · Antigravity)");
  const ub = d.usage_board || {}, fam = ub.llm_families, tools = Array.isArray(ub.tools) ? ub.tools : [];
  const urows = [];
  ["claude", "gemini", "codex", "antigravity"].forEach((k) => {
    const fe = fam && !Array.isArray(fam) && typeof fam === "object" ? fam[k] : Array.isArray(fam) ? fam.find((x) => x && (x.key === k || x.name === k)) : null;
    const t = tools.find((x) => x && (x.key === k || String(x.name || "").toLowerCase().includes(k))) || {};
    const w = Array.isArray(t.windows) && t.windows[0] ? t.windows[0] : {};
    const f = fe && typeof fe === "object" ? fe : {};
    const u = (tel.llm_usage || {})[k] || {};
    urows.push([k, f.calls ?? u.calls ?? "-", f.ok ?? u.ok ?? "-", f.fail ?? u.fail ?? "-", nnum(w.used) === null ? "-" : fx(w.used, 0) + "%"]);
  });
  c9.appendChild(table(["도구", "호출", "성공", "실패", "사용률"], urows));
  root.appendChild(c9);

  const c7 = tcard("리포트");
  const list = (rl && rl.reports) || [], view = el("pre", "tpreview", "리포트를 선택하세요.");
  if (!list.length) c7.appendChild(el("p", "muted", "리포트가 아직 없습니다."));
  const ul2 = el("ul", "tlist");
  list.forEach((r) => {
    const li = el("li"), b = el("button", "link", `${r.name} (${Math.max(1, Math.round(r.size / 1024))}KB)`); b.type = "button";
    b.addEventListener("click", async () => {
      if (r.ext === "xlsx") { view.textContent = "엑셀 파일은 아래 다운로드 링크로 받습니다."; return; }
      try { const resp = await fetch("/api/report?name=" + encodeURIComponent(r.name), { credentials: "same-origin", cache: "no-store" }); view.textContent = resp.ok ? (await resp.text()).slice(0, 20000) : "불러오지 못했습니다."; } catch (e) { view.textContent = "불러오지 못했습니다."; }
    });
    const a = el("a", null, " 다운로드"); a.setAttribute("href", "/api/report?download=1&name=" + encodeURIComponent(r.name)); a.setAttribute("rel", "noopener");
    li.appendChild(b); li.appendChild(a); ul2.appendChild(li);
  });
  c7.appendChild(ul2); c7.appendChild(view); root.appendChild(c7);
}
boot();
setInterval(poll, 2500);
setInterval(loadUsage, 15000);
setInterval(pollJob, 4000);
setInterval(() => { if (state.started) { loadTickers(); } }, 15000);
setInterval(() => { if (state.started) Trading.tick(); }, 1000);
setInterval(updateFresh, 1000);
