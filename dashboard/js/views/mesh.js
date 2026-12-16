/* AI 메시: ANIP 카드 · 교정 점수판 · 토큰 잔량 · 텔레메트리 · 에이전트 대화 기록. */
import { $, el, add, clear, button, num, fx, stamp, clock, table, kv, meter, badge, muted, skeleton, changed, allocBar, cmeTable, FAM_KO, REG_KO } from "../ui.js";
import { store } from "../store.js";
import { RUN_KO } from "./desk.js";

const GATE_STEPS = [["generated", "제안"], ["spec", "명세"], ["lookahead", "룩어헤드"], ["passed", "관문 통과"], ["shadow", "그림자"], ["scorecard", "성적표"], ["promoted", "모의승격"]];
const PEN_KO = { regime_fragility: "국면 취약", tail_correlation: "꼬리 상관", liquidity_cliff: "유동성 절벽", factor_crowding: "요인 쏠림", hidden_event: "숨은 이벤트" };
const WEEK = ["일", "월", "화", "수", "목", "금", "토"];
/* scripts/belief_fusion.py direction() 과 같은 규칙 */
const direction = (f) => (f.expected_return_bps > 0 && f.p_up > 0.5 ? "LONG" : f.expected_return_bps < 0 && f.p_up < 0.5 ? "SHORT" : "FLAT");

export function createMesh({ api, els, openAgent, isActive }) {
  const agentOf = (id) => (store.snap ? store.snap.agents.find((a) => a.id === id) : null);
  [els.beliefStream, $("aiUsage"), $("calib")].forEach((n) => n.appendChild(skeleton()));

  /* ---------- ANIP ---------- */
  function anipCard(sym, e) {
    const f = e.fused || {}, d = direction(f), kelly = num(e.kelly);
    const card = el("section", "card");
    card.appendChild(add(el("div", "anip-head"), el("b", null, sym), badge(d, d === "LONG" ? "bull" : d === "SHORT" ? "bear" : "dim")));
    add(card, kv("상승 확률 p_up", fx(f.p_up, 3)), kv("기대수익 E[r]", fx(f.expected_return_bps, 1) + " bps"), kv("불일치 JSD", fx(f.jsd, 3)),
      kv("크기 배수", "×" + fx(f.size_multiplier)), kv("스트레스 배수", "×" + fx(e.stress_multiplier)),
      kv("부호 켈리", kelly === null ? "-" : `${d === "SHORT" ? "-" : d === "LONG" ? "+" : ""}${(Math.abs(kelly) * 100).toFixed(1)}%`));
    const fam = f.family_p_up || {};
    add(card, el("h3", null, "Claude vs Gemini"),
      meter("Claude", fam.claude, num(fam.claude) === null ? "-" : fx(fam.claude, 2), "ok"), meter("Gemini", fam.gemini, num(fam.gemini) === null ? "-" : fx(fam.gemini, 2), "ok"));
    const stress = Array.isArray(e.stress) ? e.stress : [];
    card.appendChild(el("h3", null, "레드팀 감점"));
    const pens = Object.keys(PEN_KO).map((k) => [k, Math.max(0, ...stress.map((s) => (s && s.penalties && num(s.penalties[k])) || 0))]).filter((p) => p[1] > 0);
    if (!pens.length) card.appendChild(muted("감점 없음"));
    pens.forEach(([k, v]) => card.appendChild(meter(PEN_KO[k], v, fx(v), v > 0.5 ? "bad" : "warn")));
    if (stress.some((s) => s && s.veto_request)) card.appendChild(badge("VETO 요청", "bad"));
    card.appendChild(el("h3", null, "무효화 규칙"));
    const rules = [...new Set((e.beliefs || []).map((b) => b && b.falsification_trigger).filter(Boolean))];
    if (!rules.length) card.appendChild(muted("기록 없음"));
    rules.forEach((r) => card.appendChild(el("p", "news-line", r)));
    if (f.need_more_data) card.appendChild(badge("데이터 부족", "warn"));
    if ((e.beliefs || []).length) {
      const det = el("details");
      add(det, el("summary", null, `모델별 믿음 ${e.beliefs.length}건`), table(["모델", "p_up", "μ(bps)", "σ(bps)", "불확실성"], e.beliefs.map((b) => [FAM_KO[b.model_family || b.family] || b.model_family || "-", fx(b.p_up, 3), fx(b.expected_return_bps, 1), fx(b.return_std_bps, 1), fx(b.epistemic_uncertainty, 3)])));
      card.appendChild(det);
    }
    return card;
  }
  function renderStream(d) {
    const box = els.beliefStream, syms = (d.anip && d.anip.symbols) || {}, tel = d.telemetry || {};
    if (!changed(box, [syms, tel.vetoes_today])) return;
    clear(box);
    (Array.isArray(tel.vetoes_today) ? tel.vetoes_today : []).slice(-4).forEach((v) => box.appendChild(add(el("div", "scard veto"), el("b", null, "VETO"), el("span", null, typeof v === "object" ? Object.values(v).join(" · ") : String(v)))));
    Object.keys(syms).sort().slice(0, 8).forEach((s) => {
      const f = syms[s].fused || {}, pu = num(f.p_up);
      box.appendChild(add(el("div", "scard " + (pu === null ? "" : pu >= 0.55 ? "up" : pu <= 0.45 ? "down" : "")), el("b", null, s),
        el("span", "num", `p↑ ${fx(pu)} · μ ${fx(f.expected_return_bps, 0)}bps · JSD ${fx(f.jsd)} · 크기×${fx(f.size_multiplier)}`)));
    });
    if (!box.firstChild) box.appendChild(muted("아직 ANIP 믿음이 없습니다. 아래 대화 기록을 펼쳐 보세요."));
  }

  function tcard(title, ...kids) { return add(el("section", "card"), el("h2", null, title), ...kids); }
  function renderTelemetry() {
    const d = store.telemetry; if (!d) return;
    renderStream(d);
    const tel = d.telemetry || {}, anip = d.anip || {}, hyp = d.hypotheses || {}, syms = anip.symbols || {};
    const cards = $("anipCards");
    if (changed(cards, syms)) {
      clear(cards);
      Object.keys(syms).sort().forEach((s) => cards.appendChild(anipCard(s, syms[s] || {})));
      if (!cards.firstChild) cards.appendChild(tcard("ANIP", muted("ANIP 텐서 데이터가 아직 없습니다.")));
    }
    const ms = tel.model_scores || {}, cal = $("calib");
    if (changed(cal, ms)) {
      clear(cal);
      const rows = Object.keys(ms).sort().map((f) => [FAM_KO[f] || f, fx((ms[f] || {}).brier, 4), fx((ms[f] || {}).bss, 3), fx((ms[f] || {}).logloss, 4), (ms[f] || {}).n ?? "-"]);
      cal.appendChild(rows.length ? table(["모델", "Brier", "BSS", "LogLoss", "표본"], rows) : muted("교정 점수가 아직 없습니다."));
    }
    const grid = $("teleGrid");
    if (!changed(grid, d)) return;
    clear(grid);
    const rp = tel.regime_posterior || {};
    grid.appendChild(tcard("HMM 국면 확률", ...["BULL", "SIDEWAYS", "VOLATILE", "CRASH"].map((k) => meter(REG_KO[k], rp[k], num(rp[k]) === null ? "-" : (rp[k] * 100).toFixed(1) + "%", k === "CRASH" ? "bad" : k === "VOLATILE" ? "warn" : "ok"))));
    const cp = num(tel.bocpd_change_prob), vtr = num(tel.vix_term_ratio);
    grid.appendChild(tcard("변화점 · VIX 기간구조",
      meter("BOCPD 변화점", cp, cp === null ? "-" : (cp * 100).toFixed(1) + "%", cp > 0.5 ? "bad" : cp > 0.2 ? "warn" : "ok"),
      meter("VIX/VIX3M", vtr === null ? 0 : vtr / 1.5, fx(vtr, 3), vtr > 1 ? "bad" : vtr > 0.9 ? "warn" : "ok"),
      muted("VIX/VIX3M 이 1 을 넘으면 단기 공포가 장기보다 큰 역전 구간입니다.")));
    const rmt = tel.rmt || {}, ar = num(rmt.absorption_ratio);
    grid.appendChild(tcard("RMT 시스템 위험", meter("흡수율", ar, ar === null ? "-" : (ar * 100).toFixed(1) + "%", ar > 0.8 ? "bad" : ar > 0.6 ? "warn" : "ok"), muted(`유효 순위 ${fx(rmt.effective_rank, 1)}`)));
    const get = (k) => (tel[k] !== undefined && tel[k] !== null ? tel[k] : d[k]);
    const pe = get("permutation_entropy"), vx = get("vix"), vt = get("vetoes_today"), tl = get("transfer_entropy");
    const links = Array.isArray(tl) ? tl : (tl && Array.isArray(tl.links) ? tl.links : []);
    const lrows = links.filter((x) => x && typeof x === "object").slice(0, 12).map((x) => [x.src ?? "-", x.dst ?? "-", fx(x.te, 4)]);
    grid.appendChild(tcard("시장 · 정보이론 지표",
      kv("VIX", fx(num(vx) !== null ? vx : vx && (vx.close ?? vx.value), 1)), kv("순열 엔트로피", fx(num(pe) !== null ? pe : pe && pe.value, 3)),
      kv("오늘 거부", `${Array.isArray(vt) ? vt.length : num(vt) !== null ? vt : "-"}건`),
      lrows.length ? table(["원천", "대상", "전달 엔트로피"], lrows) : muted("전달 엔트로피 링크: -")));
    const jm = num(tel.jsd_mean), jb = tel.jsd_by_symbol || {};
    grid.appendChild(tcard("Claude–Gemini 불일치(JSD)", meter("평균", jm === null ? 0 : jm / 0.693, fx(jm, 3), jm > 0.25 ? "bad" : "ok"),
      ...Object.keys(jb).sort().map((s) => meter(s, (num(jb[s]) || 0) / 0.693, fx(jb[s], 3), jb[s] > 0.25 ? "bad" : "ok"))));
    const hs = tel.hypotheses || {}, by = hyp.by_status || {};
    const ALIAS = { spec: "specified", lookahead: "lookahead_tested", passed: "gauntlet", promoted: "promoted_paper" };
    const cnt = (k) => (num(hs[k]) !== null ? hs[k] : num(by[k]) !== null ? by[k] : num(by[ALIAS[k]]) !== null ? by[ALIAS[k]] : 0);
    const steps = el("div", "tsteps");
    GATE_STEPS.forEach(([k, label], i) => steps.appendChild(add(el("div", "tstep"), el("b", "num", String(cnt(k))), el("span", null, (i ? "→ " : "") + label))));
    const rej = el("ul", "tlist"); (hyp.rejected || []).slice(-10).forEach((h) => rej.appendChild(el("li", "news-line", `${h.id} ${h.statement} — ${h.reason || "사유 없음"}`)));
    grid.appendChild(tcard("알파 팩토리 관문", steps, el("h3", null, `기각 ${num(hs.rejected) !== null ? hs.rejected : (hyp.rejected || []).length}건`), rej));
    const lu = tel.llm_usage || {}, ub = d.usage_board || {}, fam = ub.llm_families, tools = Array.isArray(ub.tools) ? ub.tools : [];
    const urows = ["claude", "gemini", "codex", "antigravity"].map((k) => {
      const f = (Array.isArray(fam) ? fam.find((x) => x && (x.key === k || x.name === k)) : fam && fam[k]) || {};
      const t = tools.find((x) => x && (x.key === k || String(x.name || "").toLowerCase().includes(k))) || {};
      const w = (Array.isArray(t.windows) && t.windows[0]) || {}, u = lu[k] || {};
      return [k, f.calls ?? u.calls ?? "-", f.ok ?? u.ok ?? "-", f.fail ?? u.fail ?? "-", u.quota_hits ?? "-", u.cooldown_until ? clock(u.cooldown_until) : "-", num(w.used) === null ? "-" : fx(w.used, 0) + "%"];
    });
    grid.appendChild(tcard("LLM 사용량", table(["도구", "호출", "성공", "실패", "쿼터 초과", "쿨다운 해제", "사용률"], urows)));
    grid.appendChild(tcard("포드 배분 (참고용)", allocBar(tel.pod_allocation)));
    grid.appendChild(tcard("CME 선물 노출 (모의 장부)", cmeTable(tel.cme_futures_summary)));
  }

  async function loadUsage() {
    const d = await api.get("/api/usage");
    if (!d) return;
    const box = clear($("aiUsage"));
    if (!d.tools.length) { box.appendChild(muted("처음 확인 중입니다. 잠시 뒤에 보입니다.")); return; }
    d.tools.forEach((t) => {
      const item = add(el("div", "stack"), el("b", null, t.name), muted(t.note || ""));
      t.windows.forEach((w) => {
        const bar = el("progress", w.left < 10 ? "low" : w.left < 30 ? "mid" : "ok"); bar.max = 100; bar.value = w.left;
        bar.setAttribute("aria-label", `${t.name} ${w.label} 남은 양 ${w.left}%`);
        add(item, kv(w.label, `남음 ${w.left}% · 사용 ${w.used}%`), bar, w.resets ? muted(`초기화 ${clock(w.resets)}`) : null);
      });
      const age = t.ts ? Math.max(0, Math.round(Date.now() / 1000 - t.ts)) : null;
      item.appendChild(muted(t.ok ? `${age}초 전 확인` : age === null ? "읽지 못했습니다" : `지금은 읽지 못해 ${clock(t.ts)} 값입니다`));
      box.appendChild(item);
    });
  }

  /* ---------- 에이전트 대화 기록 ---------- */
  function visibleMessages() {
    const all = store.snap.messages, r = store.replay;
    return r ? all.filter((m) => m.channel !== r.channel || r.shown.has(m.id)) : all;
  }
  function channelMessages(ch) {
    const talk = store.replay ? [] : (store.snap.talk || []).filter((m) => m.channel === ch).map((m, i) => Object.assign({ id: `talk-${ch}-${m.ts || i}-${i}` }, m));
    return visibleMessages().filter((m) => m.channel === ch).concat(talk);
  }
  const dayOf = (ts) => (ts ? String(ts).slice(0, 10) : null);
  const dayLabel = (day) => { const [y, mo, d] = day.split("-").map(Number); return `${y}년 ${mo}월 ${d}일 (${WEEK[new Date(y, mo - 1, d).getDay()]})`; };
  const timeLabel = (ts) => (ts ? `${dayOf(ts).slice(5)} ${String(ts).slice(11, 19)}` : "시각 기록 없음");
  function avatar(a) {
    const b = button("avatar-btn", null, () => openAgent(a.id));
    b.setAttribute("aria-label", `${a.role} 소개`);
    b.appendChild(window.Avatars.make(a));
    return b;
  }
  function renderMessage(m) {
    if (m.agent === "SYSTEM") return add(el("li", "sys"), el("span", null, m.text));
    const a = agentOf(m.agent);
    if (!a) return null;
    const b = el("div", "bubble");
    add(b, add(el("div", "who"), el("span", "nm", a.role), el("span", "rl", a.name), el("span", "model", a.model)), el("time", "msg-time num", timeLabel(m.ts)));
    const to = m.reply_to || m.to;
    if (to) { const r = agentOf(String(to).padStart(2, "0")); if (r) b.appendChild(el("p", "reply", `${r.role}에게`)); }
    b.appendChild(el("p", null, m.text));
    if (m.kind === "approved") b.appendChild(el("span", "stamp approved", "승인"));
    if (m.kind === "veto") b.appendChild(el("span", "stamp veto", "거부"));
    if (m.orders && m.orders.length) {
      const t = el("div", "ticket");
      m.orders.forEach((o) => {
        let ln = `${o.side === "SELL" ? "매도" : "매수"} ${o.qty}주, 지정가 $${fx(Number(o.limit))}`;
        if (o.stop) ln += `, 손절 $${fx(Number(o.stop))}`;
        if (o.target) ln += `, 목표 $${fx(Number(o.target))}`;
        t.appendChild(add(el("div", "ticket-row"), el("span", "tk", o.ticker), el("span", "num", ln), o.reason ? el("span", "why", o.reason) : null));
      });
      b.appendChild(t);
    }
    if (m.chips && m.chips.length) { const c = el("div"); m.chips.forEach((x) => c.appendChild(add(el("span", "chip " + (x.tone || "flat")), el("b", null, x.t), x.v ? el("span", null, x.v) : null))); b.appendChild(c); }
    if (m.items && m.items.length) {
      const wrap = m.kind === "proposal" ? add(el("details"), el("summary", null, `종목별 근거 ${m.items.length}개 보기`)) : el("div");
      const ul = el("ul", "items"); m.items.forEach((t) => ul.appendChild(el("li", null, t))); wrap.appendChild(ul); b.appendChild(wrap);
    }
    return add(el("li", "msg" + (m.kind === "veto" ? " veto-msg" : "")), avatar(a), b);
  }
  function typingRow(id, label) {
    const a = agentOf(id); if (!a) return null;
    return add(el("li", "msg typing"), avatar(a), add(el("div", "bubble"), add(el("div", "who"), el("span", "nm", a.role), el("span", "rl", label)), add(el("span", "dots"), el("i"), el("i"), el("i"))));
  }
  function renderFeed() {
    const snap = store.snap; if (!snap) return;
    const feed = els.feed, all = channelMessages(store.channel), c = snap.cycle;
    $("countTrade").textContent = channelMessages("trade").filter((m) => m.agent !== "SYSTEM").length;
    $("countDev").textContent = channelMessages("dev").length;
    let note = "";
    if (store.channel === "trade") {
      if (c.date && !c.is_today && !c.running) note = `오늘(${c.today}) 사이클은 아직 시작되지 않았습니다. 마지막 기록: ${c.date}`;
      else if (c.date && c.running) note = "진행 중입니다. 새 발언은 자동으로 나타납니다.";
    } else if (c.dev_date && c.dev_date !== c.today) note = `개발 회의의 마지막 기록: ${c.dev_date}`;
    $("roomNote").textContent = note;
    if (!changed(feed, [store.channel, all, c.running, c.next_agent, store.replay && [store.replay.next, store.replay.shown.size]])) return;
    const nearBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 90, first = !feed.firstChild;
    clear(feed);
    if (!all.length) {
      const rn = c.run;
      const hint = store.channel === "trade" && rn ? `실행 ${rn.run_id}: ${RUN_KO[rn.status] || rn.status} · ${rn.stage || "-"} · 이 실행에서 기록된 발언이 아직 없습니다.` + (rn.last_error ? ` 마지막 오류: ${rn.last_error.text}` : "")
        : store.channel === "trade" ? "Claude Code에서 /start 를 보내면 여기에 대화가 쌓입니다." : "Claude Code에서 개발 점검을 실행하면 13~17번의 회의가 보입니다.";
      feed.appendChild(add(el("li", "empty"), el("b", null, store.channel === "trade" ? "아직 토론 기록이 없습니다" : "아직 개발 회의 기록이 없습니다"), el("span", null, hint)));
    }
    const ordered = all.filter((m) => m.agent !== "SYSTEM").every((m) => m.ts)
      ? all.slice().sort((x, y) => (x.agent === "SYSTEM" ? -1 : y.agent === "SYSTEM" ? 1 : String(x.ts).localeCompare(String(y.ts)))) : all;
    let lastDay = null;
    ordered.forEach((m) => {
      const day = dayOf(m.ts);
      if (day && day !== lastDay) { lastDay = day; feed.appendChild(add(el("li", "sys"), el("span", null, dayLabel(day)))); }
      const n = renderMessage(m); if (n) feed.appendChild(n);
    });
    const r = store.replay;
    const typing = r && r.channel === store.channel && r.next ? typingRow(r.next, "말할 차례")
      : !r && store.channel === "trade" && c.running && c.next_agent ? typingRow(c.next_agent, "생각하는 중") : null;
    if (typing) feed.appendChild(typing);
    if (nearBottom || r || first) feed.scrollTop = feed.scrollHeight;
  }
  function stopReplay() {
    if (store.replay) clearTimeout(store.replay.timer);
    store.replay = null; $("replayBtn").textContent = "토론 다시 보기"; renderFeed();
  }
  function startReplay() {
    if (!store.snap) return;
    const ch = store.channel, list = store.snap.messages.filter((m) => m.channel === ch);
    if (!list.length) return;
    store.replay = { channel: ch, shown: new Set(), next: null, timer: null };
    $("replayBtn").textContent = "건너뛰기";
    let i = 0;
    const step = () => {
      const r = store.replay; if (!r) return;
      if (i >= list.length) { stopReplay(); return; }
      const m = list[i]; r.next = m.agent === "SYSTEM" ? null : m.agent; renderFeed();
      r.timer = setTimeout(() => { if (store.replay !== r) return; r.shown.add(m.id); i += 1; r.next = null; renderFeed(); r.timer = setTimeout(step, m.agent === "SYSTEM" ? 500 : 650); }, m.agent === "SYSTEM" ? 300 : 1100);
    };
    step();
  }
  function setChannel(ch) {
    store.channel = ch;
    els.tabTrade.setAttribute("aria-selected", String(ch === "trade")); els.tabDev.setAttribute("aria-selected", String(ch === "dev"));
    if (store.replay) stopReplay(); else renderFeed();
    els.feed.scrollTop = els.feed.scrollHeight;
  }
  els.tabTrade.addEventListener("click", () => setChannel("trade"));
  els.tabDev.addEventListener("click", () => setChannel("dev"));
  $("replayBtn").addEventListener("click", () => (store.replay ? stopReplay() : startReplay()));
  $("legacyLog").addEventListener("toggle", () => { if ($("legacyLog").open) { els.feed.qtaSig = null; renderFeed(); } });

  setInterval(() => { if (isActive() && !document.hidden) loadUsage(); }, 15000);
  async function show() {
    renderFeed(); loadUsage();
    store.telemetry = (await api.get("/api/telemetry")) || store.telemetry;
    renderTelemetry();
  }
  return { show, render: () => { if (isActive() && !store.replay) renderFeed(); }, telemetry: () => { if (isActive()) renderTelemetry(); }, stopReplay };
}
