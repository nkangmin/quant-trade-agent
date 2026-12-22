/* 운용 데스크: 상단 띠(NAV·위험·국면·포드·투입), 작전 편성판, 보유·주문·감시·시장. 대화 플로어는 mesh.js 가 그린다. */
import { $, el, add, clear, button, usd, pct, dir, arrow, num, fx, stamp, table, kv, badge, muted, skeleton, changed, allocBar, sheet, FAM_KO, POD_KO } from "../ui.js";
import { store } from "../store.js";

export const RUN_KO = { queued: "대기열", running: "진행 중", waiting: "대기 중", completed: "완료", failed: "실패", cancelled: "중단", stale: "멈춤(오래됨)" };
const RUN_TYPE_KO = { replay: "과거 장 재생", paper: "실시간 모의투자", backtest: "백테스트", shadow: "섀도 운용" };

const REGIME_TONE = { BULL: "bull", BEAR_CRASH: "bear", OVERHEATED: "warn", SIDEWAYS: "dim" };
const STEPS = [["collect", "수집", ["00", "22", "23", "24", "25"]], ["analysis", "분석", ["01", "02", "03", "04"]], ["debate", "토론", ["05", "06", "07", "08", "09", "10", "12"]],
  ["decide", "결정", ["11"]], ["verify", "18 검증", ["18"]], ["exec", "집행·보고", ["19", "20"]]];
const GROUPS = [["총괄", "chief"], ["분석", "analysis"], ["토론·투표", "debate"], ["결정·집행", "decide"], ["개발", "dev"], ["감시", "watch"], ["서류 대체", "backoffice"], ["외부 AI 조직", "external"]];
const STATE_KO = { running: "작업 중", planned: "투입 예정", completed: "완료", vetoed: "거부", failed: "실패", cooldown: "쿨다운", idle: "미투입" };
const stepOf = (id) => STEPS.find((s) => s[2].includes(id));

export function createDesk({ api, els, openSymbol, openAgent, switchPod, styleOf, isActive, onAlerts }) {
  let filter = "planned";
  let provider = "all";
  const PROV_IDS = [["provAll", "all"], ["provClaude", "claude"], ["provGemini", "gemini"], ["provAntigravity", "antigravity"], ["provCodex", "codex"]];
  const agentOf = (id) => (store.snap ? store.snap.agents.find((a) => a.id === id) : null);
  ["holdings", "orders", "watchdog", "marketBox"].forEach((id) => $(id).appendChild(skeleton()));
  els.podAlloc.appendChild(skeleton());

  function renderEquity() {
    const s = store.snap, p = s.portfolio, ev = $("equityValue"), sub = clear($("equitySub")), g = $("gauge"), box = $("goalBox");
    const m = s.market, badgeEl = $("regimeBadge"), cash = $("cashPill");
    badgeEl.textContent = m ? m.regime : "-";
    badgeEl.setAttribute("class", "badge " + ((m && REGIME_TONE[m.regime]) || "dim"));
    $("regimeInfo").textContent = m ? `VIX ${fx(m.vix, 1)}${m.qqq ? ` · QQQ 200일선 대비 ${pct(m.qqq.close / m.qqq.sma200 - 1, 1)}` : ""}` : "시장 데이터가 아직 없습니다.";
    cash.hidden = !p || !p.equity;
    if (p && p.equity) cash.textContent = `현금 비율 ${((p.cash / p.equity) * 100).toFixed(1)}%`;
    $("goalEmpty").hidden = !!(p && p.goal);
    if (!p) { ev.textContent = "-"; sub.textContent = s.view === "live" ? "실전 장부가 아직 없습니다." : "모의 장부가 아직 없습니다."; g.hidden = true; box.hidden = true; return; }
    ev.textContent = usd(p.equity);
    const line = (txt, v) => sub.appendChild(el("div", "num " + dir(v), txt));
    line(`${arrow(p.day_pnl)}오늘 ${usd(p.day_pnl)} (${pct(p.day_pct, 2)})`, p.day_pnl);
    line(`${arrow(p.total_pnl)}누적 ${usd(p.total_pnl)} (${pct(p.total_pct, 2)})`, p.total_pnl);
    const goal = p.goal;
    box.hidden = !goal;
    if (goal) {
      const r = goal.day_return, lo = -goal.limit, hi = goal.target;
      $("goalLabel").textContent = `오늘 ${pct(r, 2)}`;
      $("goalLabel").setAttribute("class", "goal-label num " + dir(r));
      $("goalDot").style.left = `${Math.min(Math.max((r - lo) / (hi - lo), 0), 1) * 100}%`;
      $("goalDot").setAttribute("class", "goal-dot " + (r >= hi ? "hit" : r <= lo * 0.8 ? "danger" : ""));
      $("goalZero").style.left = `${(-lo / (hi - lo)) * 100}%`;
      $("goalBreaker").style.left = `${Math.max((-0.025 - lo) / (hi - lo), 0) * 100}%`;
      $("goalNote").textContent = `보유분 전부 손절 시 추가 -${usd(goal.open_risk)} · 새 매수에 남은 손실 예산 ${usd(goal.left)}`;
    }
    g.hidden = false;
    const cap = p.regime_cap, max = Math.max(cap || 0.2, p.equity_weight, 0.2) * 1.15;
    $("gaugeLabel").textContent = `주식 비중 ${(p.equity_weight * 100).toFixed(1)}%`;
    $("gaugeFill").style.width = Math.min(100, (p.equity_weight / max) * 100) + "%";
    const tick = $("gaugeTick"); tick.hidden = cap == null;
    if (cap != null) tick.style.left = (cap / max) * 100 + "%";
    $("gaugeNote").textContent = cap == null || !s.market ? "국면 정보가 없습니다" : `${s.regime_ko[s.market.regime]} 국면 상한 ${(cap * 100).toFixed(0)}% · 최대낙폭 ${(p.drawdown * 100).toFixed(1)}%`;
  }

  function renderHoldings() {
    const box = $("holdings"), p = store.snap.portfolio;
    const symbols = (store.telemetry && store.telemetry.anip && store.telemetry.anip.symbols) || {};
    const pod = store.pods && store.pods.current;
    if (!changed(box, [p && p.holdings, p && p.cash, symbols, pod, (p ? p.holdings : []).map((h) => styleOf(h.ticker))])) return;
    clear(box);
    if (!p || !p.holdings.length) { box.appendChild(muted(p ? `보유 종목이 없습니다. 현금 ${usd(p.cash)}` : "장부가 아직 없습니다.")); return; }
    p.holdings.forEach((h) => {
      const beliefs = (symbols[h.ticker] && symbols[h.ticker].beliefs) || [];
      const fams = [...new Set(beliefs.map((b) => b.model_family || b.family).filter(Boolean))];
      const trigger = (beliefs.find((b) => b.falsification_trigger) || {}).falsification_trigger;
      const l = el("div"), r = el("div", "r num");
      const badges = el("div");
      const style = styleOf(h.ticker);
      if (style) badges.appendChild(badge(style, "acc"));
      else if (pod) badges.appendChild(badge(POD_KO[pod] || pod, "acc"));
      fams.forEach((f) => badges.appendChild(badge(FAM_KO[f] || f)));
      add(l, el("div", "t", h.ticker), el("div", "s num", `${h.name && h.name !== h.ticker ? h.name + " · " : ""}${h.qty}주 · 비중 ${(h.weight * 100).toFixed(1)}%`), badges,
        el("div", "s", trigger ? `무효화 조건: ${trigger}` : "무효화 조건 기록 없음"));
      add(r, el("div", "", usd(h.value)), el("div", dir(h.pnl_pct), `${arrow(h.pnl_pct)}${pct(h.pnl_pct, 1, false)}`),
        el("div", "s", h.stop_gap == null ? "손절가 없음" : `손절까지 ${pct(Math.abs(h.stop_gap), 1, false)}`));
      const near = h.stop_gap == null ? null : Math.abs(h.stop_gap), cushion = el("span", "cushion " + (near === null ? "none" : near < 0.02 ? "danger" : near < 0.05 ? "warn" : "safe")), fill = el("i");
      if (near !== null) fill.style.width = Math.min(100, near * 1000) + "%";
      l.appendChild(add(cushion, fill));
      const row = add(el("div", "row"), l, r); row.setAttribute("role", "button"); row.tabIndex = 0;
      row.addEventListener("click", () => openSymbol(h.ticker));
      row.addEventListener("keydown", (e) => { if (e.key === "Enter") openSymbol(h.ticker); });
      box.appendChild(row);
    });
    box.appendChild(muted(`현금 ${usd(p.cash)}`));
  }

  function renderOrders() {
    const box = $("orders"), os = store.snap.proposal_orders || [];
    if (!changed(box, os)) return;
    clear(box);
    if (!os.length) { box.appendChild(muted("오늘의 주문안이 아직 없습니다.")); return; }
    box.appendChild(table(["종목", "구분", "수량", "지정가", "손절", "근거"], os.map((o) => [o.ticker, o.side === "SELL" ? "매도" : "매수", o.qty,
      o.limit_price != null ? usd(Number(o.limit_price)) : "-", o.stop_loss != null ? usd(Number(o.stop_loss)) : "-", o.reason || ""])));
  }

  /* ---------- 편성 ---------- */
  const EXT_STATES = ["planned", "running", "completed", "idle", "cooldown"];
  const PROVIDERS = ["claude", "gemini", "antigravity", "codex"];
  const PROV_KO = { claude: "Claude", gemini: "Gemini", antigravity: "Antigravity", codex: "Codex" };
  const provOf = (a) => (PROVIDERS.includes(a.provider) ? a.provider : "claude");
  const teamOf = (a) => (GROUPS.some((g) => g[1] === a.team) ? a.team : "external");
  function agentState(a) {
    // 바깥 동료: 끝난 실행의 "투입 예정"은 남기지 않는다.
    if (EXT_STATES.includes(a.state)) return a.state === "planned" && store.snap.cycle.run?.status === "completed" ? "idle" : a.state;
    const s = store.snap, c = s.cycle, run = c.run, vetoed = s.messages.some((m) => m.kind === "veto" && m.agent === a.id);
    const r = run && run.agents.find((x) => x.id === a.id);
    if (r) {
      const map = { RUNNING: "running", COMPLETED: "completed", VETOED: "vetoed", FAILED: "failed", QUEUED: "planned" };
      return vetoed && r.state === "COMPLETED" ? "vetoed" : map[r.state] || "idle";
    }
    if (!run && c.done.includes(a.id)) return vetoed ? "vetoed" : "completed";
    if (!run && c.running && c.next_agent === a.id) return "running";
    return ((s.deployment && s.deployment.planned_agents) || []).includes(a.id) && !(run && run.status === "completed") ? "planned" : "idle";
  }
  function activity(a, state) {
    if (a.activity) return a.activity;
    const s = store.snap, d = s.deployment || {}, node = a.node || {};
    const last = s.messages.filter((m) => m.agent === a.id).pop();
    const said = last ? last.text : "";
    if (state === "running") return `● ${(d.candidates || [])[0] || ""} ${node.output || "작업"} 작성 중...`;
    if (state === "completed") return `✓ ${said || "완료"}`;
    if (state === "vetoed") return `⛔ ${said || "거부"}`;
    if (state === "failed") return "✕ 실패";
    if (state === "cooldown") return "– 쿨다운 대기";
    if (state === "planned") return `◎ 투입 예정 · 입력: ${node.input || "-"}`;
    return (d.candidates || []).length ? "– 이번 라운드 미투입" : "– 금일 후보 없음 대기";
  }
  function renderRoster() {
    const s = store.snap, d = s.deployment || {}, box = $("roster"), c = s.cycle, run = c.run;
    const states = s.agents.map((a) => [a, agentState(a)]);
    const count = (k) => states.filter((x) => x[1] === k).length;
    const running = count("running"), done = count("completed") + count("vetoed"), planned = (d.planned_agents || []).length;
    const total = d.total_roster || s.agents.length;
    $("deployCount").textContent = running || ((c.running || d.demo) && done) ? `가동 중 ${running}명 · 완료 ${done}명 / ${total}명` : `투입 예정 ${planned}명 / 전체 ${total}명`;
    const byProv = d.by_provider || {};
    $("deployProviders").textContent = PROVIDERS.map((k) => `${PROV_KO[k]} ${byProv[k] ? byProv[k].planned : "-"}`).join(" · ");
    const cur = (states.find((x) => x[1] === "running") || [])[0];
    const curStep = cur ? stepOf(cur.id) : c.running && c.next_agent ? stepOf(c.next_agent) : null;
    const stepper = clear($("stepper"));
    STEPS.forEach((st) => stepper.appendChild(el("li", curStep === st ? "now" : st[2].some((i) => states.some((x) => x[0].id === i && x[1] === "completed")) ? "done" : "", st[1])));
    $("stageNow").textContent = `단계 ${curStep ? curStep[1] : "대기"} · ` + (run
      ? `${RUN_TYPE_KO[run.run_type] || run.run_type} · ${RUN_KO[run.status] || run.status}${run.status === "running" && run.stage ? ` · ${run.stage}` : ""}`
      : (s.status && s.status.stage) ? s.status.stage : (c.running ? "사이클 진행 중" : c.complete && c.is_today ? "오늘 사이클 완료" : "대기 중"));
    const sum = $("stepsSummary");
    if (!run) sum.textContent = d.standby_reason || "이번 실행에 투입된 에이전트: 확인 불가 (실행 기록 없음)";
    else {
      const act = (run.active || []).map((i) => { const a = agentOf(i); return a ? a.role : i; });
      sum.textContent = `실행 ${run.run_id} · 이번 실행 투입 ${run.agents.length}명 / 조직도 등록 ${total}명 · ` +
        (act.length ? `작업 중: ${act.join(", ")}` : `현재 실행 중인 에이전트 없음 (${RUN_KO[run.status] || run.status}${run.recovery ? ": " + run.recovery : ""})`);
    }
    const shown = states.filter(([, st]) => st !== "idle" && st !== "cooldown").length;
    $("rosterPlanned").textContent = `투입 예정/활성 (${shown}명)`; $("rosterAll").textContent = `전체 ${total}명`;
    $("rosterPlanned").setAttribute("aria-pressed", String(filter === "planned")); $("rosterAll").setAttribute("aria-pressed", String(filter === "all"));
    PROV_IDS.forEach(([id, k]) => $(id).setAttribute("aria-pressed", String(provider === k)));
    if (!changed(box, [filter, provider, states.map(([a, st]) => [a.id, st, a.model_label || a.model, activity(a, st)])])) return;
    clear(box);
    GROUPS.forEach(([title, team]) => {
      const rows = states.filter(([a, st]) => teamOf(a) === team && (provider === "all" || provOf(a) === provider) && (filter === "all" || (st !== "idle" && st !== "cooldown")));
      if (!rows.length) return;
      box.appendChild(el("h3", "roster-group", title));
      rows.forEach(([a, st]) => {
        const b = button("agent-card st-" + st, null, () => openAgent(a.id));
        b.setAttribute("data-provider", provOf(a));
        const av = add(el("span", "ring"), window.Avatars.make(a, 30));
        const head = add(el("span", "agent-head"), el("b", null, `${a.id} ${a.role}`), el("span", "model", a.model_label || a.model), el("span", "node-tag", [teamOf(a) === "external" ? a.provider_label : null, a.node && a.node.name].filter(Boolean).join(" · ")));
        add(b, av, add(el("span", "agent-text"), head, el("span", "agent-sub", activity(a, st))), el("span", "st-text", STATE_KO[st]));
        box.appendChild(b);
      });
    });
    if (!box.firstChild) box.appendChild(muted(`${d.standby_reason || "투입 예정 에이전트가 없습니다."} '전체'를 누르면 명부를 봅니다.`));
  }
  function renderWork() {
    const rows = (store.snap.work || []).slice().reverse();
    const ol = $("work"), mark = { run: "● 진행", done: "✓ 완료", fail: "✕ 실패" };
    if (!changed(ol, rows)) return;
    clear(ol);
    if (!rows.length) ol.appendChild(el("li", "empty", "작업 로그가 아직 없습니다."));
    rows.forEach((r) => ol.appendChild(add(el("li", `work-${r.status}`), el("span", "work-meta", `${String(r.ts || "").slice(5, 16).replace("T", " ")} ${mark[r.status] || ""}`), el("span", null, r.text))));
  }
  function renderMarket() {
    const box = clear($("marketBox")), m = store.snap.market;
    if (!m) { box.appendChild(muted("시장 데이터가 아직 없습니다.")); return; }
    add(box, kv("국면", store.snap.regime_ko[m.regime] || m.regime), kv("VIX", fx(m.vix, 1)));
    if (m.qqq) add(box, kv("QQQ", usd(m.qqq.close)), kv("200일선 대비", pct(m.qqq.close / m.qqq.sma200 - 1, 1)), kv("QQQ RSI", fx(m.qqq.rsi, 1)));
    box.appendChild(kv("데이터", m.data_source === "YFINANCE" ? "실데이터" : m.data_source));
  }

  function renderPods() {
    const d = store.pods; if (!d) return;
    const cur = (d.pods || []).find((p) => p.key === d.current);
    $("podNow").textContent = cur ? `현재 포드: ${cur.ko}` : "현재 포드 확인 불가";
    if (changed(els.podAlloc, d.allocation)) clear(els.podAlloc).appendChild(allocBar(d.allocation));
  }
  $("podSheetBtn").addEventListener("click", async () => {
    const d = store.pods; if (!d) return;
    let picked = null;
    await sheet("운용 포드 바꾸기", (body, actions, close) => {
      body.appendChild(muted("방어 포드는 여기(또는 제어 화면)에서 포드를 바꿔야만 풀립니다. 배분은 참고용이며 한도를 늘리지 않습니다."));
      (d.pods || []).forEach((p) => body.appendChild(button("btn" + (p.key === d.current ? " primary" : ""), `${p.id} · ${p.ko}${p.key === d.current ? " (현재)" : ""}`, () => { picked = p.key; close("ok"); })));
    });
    if (picked && picked !== d.current) switchPod(picked);
  });

  async function loadWatchdog() {
    const d = await api.get("/api/watchdog");
    if (!d) return;
    const box = $("watchdog");
    if (onAlerts) onAlerts(d.alerts.length);
    if (!changed(box, d.alerts)) return;
    box.setAttribute("class", d.alerts.length ? "alerting" : "");
    clear(box);
    if (!d.alerts.length) { box.appendChild(muted("감시 경보가 없습니다.")); return; }
    d.alerts.slice(-8).reverse().forEach((a) => box.appendChild(add(el("div", "row"), add(el("div"), el("div", "t", `${a.symbol || "-"} · ${a.kind || ""}`),
      el("div", "s", a.reason || ""), el("div", "s", [a.rule, a.action].filter(Boolean).join(" → "))), el("div", "r s num", stamp(a.ts).slice(5)))));
  }

  function render() {
    if (!store.snap) return;
    renderEquity(); renderHoldings(); renderOrders(); renderRoster(); renderWork(); renderMarket(); renderPods();
  }
  $("rosterPlanned").addEventListener("click", () => { filter = "planned"; if (store.snap) renderRoster(); });
  PROV_IDS.forEach(([id, k]) => $(id).addEventListener("click", () => { provider = k; if (store.snap) renderRoster(); }));
  $("rosterAll").addEventListener("click", () => { filter = "all"; if (store.snap) renderRoster(); });

  return { render, show: () => { render(); loadWatchdog(); }, telemetry: () => { if (!isActive()) return; loadWatchdog(); render(); }, renderPods };
}
