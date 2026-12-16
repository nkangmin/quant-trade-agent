/* 운용 데스크: NAV·위험 띠·포드·보유·주문·감시 경보·진행. */
import { $, el, add, clear, button, usd, pct, dir, arrow, num, fx, stamp, table, kv, badge, muted, skeleton, changed, allocBar, sheet, FAM_KO, POD_KO } from "../ui.js";
import { store } from "../store.js";

const AG_LABEL = { QUEUED: "○ 대기", RUNNING: "● 작업 중", COMPLETED: "✓ 완료", FAILED: "✕ 실패", SKIPPED: "– 생략", VETOED: "⛔ 거부", UNKNOWN: "? 확인 불가" };
export const RUN_KO = { queued: "대기열", running: "진행 중", waiting: "대기 중", completed: "완료", failed: "실패", cancelled: "중단", stale: "멈춤(오래됨)" };
const RUN_TYPE_KO = { replay: "과거 장 재생", paper: "실시간 모의투자", backtest: "백테스트", shadow: "섀도 운용" };

export function createDesk({ api, els, openSymbol, openAgent, switchPod, styleOf, isActive }) {
  const agentOf = (id) => (store.snap ? store.snap.agents.find((a) => a.id === id) : null);
  ["holdings", "orders", "watchdog", "marketBox"].forEach((id) => $(id).appendChild(skeleton()));
  els.podAlloc.appendChild(skeleton());

  function renderEquity() {
    const s = store.snap, p = s.portfolio, ev = $("equityValue"), sub = clear($("equitySub")), g = $("gauge"), box = $("goalBox");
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

  function renderSteps() {
    const s = store.snap, c = s.cycle, ol = $("steps"), run = c.run;
    $("stageNow").textContent = run
      ? `${RUN_TYPE_KO[run.run_type] || run.run_type} · ${RUN_KO[run.status] || run.status} · ${run.stage || "-"}`
      : (s.status && s.status.stage) ? s.status.stage : (c.running ? "사이클 진행 중" : c.complete && c.is_today ? "오늘 사이클 완료" : "대기 중");
    const sum = $("stepsSummary");
    if (!run) sum.textContent = "이번 실행에 투입된 에이전트: 확인 불가 (실행 기록 없음)";
    else {
      const act = (run.active || []).map((i) => { const a = agentOf(i); return a ? a.role : i; });
      sum.textContent = `실행 ${run.run_id} · 이번 실행 투입 ${run.agents.length}명 / 조직도 등록 ${s.pipeline.length}명 · ` +
        (act.length ? `작업 중: ${act.join(", ")}` : `현재 실행 중인 에이전트 없음 (${RUN_KO[run.status] || run.status}${run.recovery ? ": " + run.recovery : ""})`);
    }
    if (!changed(ol, [s.pipeline, run && run.agents, c.done, c.next_agent, c.running])) return;
    clear(ol);
    const vetoes = new Set(s.messages.filter((m) => m.kind === "veto").map((m) => m.agent));
    const ag = {}; if (run) run.agents.forEach((a) => { ag[a.id] = a; });
    s.pipeline.forEach((id) => {
      const a = agentOf(id); if (!a) return;
      let cls, lab = null;
      if (run) {
        const st = ag[id] && ag[id].state;
        cls = st ? "st-" + st.toLowerCase() : "st-none";
        lab = st ? AG_LABEL[st] : "미투입";
      } else cls = c.done.includes(id) ? (vetoes.has(id) ? "done veto" : "done") : (c.running && c.next_agent === id ? "now" : "");
      const b = button(null, null, () => openAgent(id));
      add(b, el("span", "dot"), el("span", null, a.role));
      if (lab) b.appendChild(el("span", "st-text", lab));
      ol.appendChild(add(el("li", cls), b));
    });
  }
  function renderWork() {
    const rows = (store.snap.work || []).slice().reverse();
    $("workCard").hidden = !rows.length;
    const ol = $("work"), mark = { run: "● 진행", done: "✓ 완료", fail: "✕ 실패" };
    if (!changed(ol, rows)) return;
    clear(ol);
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
    if (!changed(box, d.alerts)) return;
    clear(box);
    if (!d.alerts.length) { box.appendChild(muted("감시 경보가 없습니다.")); return; }
    d.alerts.slice(-8).reverse().forEach((a) => box.appendChild(add(el("div", "row"), add(el("div"), el("div", "t", `${a.symbol || "-"} · ${a.kind || ""}`),
      el("div", "s", a.reason || ""), el("div", "s", [a.rule, a.action].filter(Boolean).join(" → "))), el("div", "r s num", stamp(a.ts).slice(5)))));
  }

  function render() {
    if (!store.snap) return;
    renderEquity(); renderHoldings(); renderOrders(); renderSteps(); renderWork(); renderMarket(); renderPods();
  }
  return { render, show: () => { render(); loadWatchdog(); }, telemetry: () => { if (!isActive()) return; loadWatchdog(); render(); }, renderPods };
}
