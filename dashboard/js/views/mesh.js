/* AI 메시: ANIP 카드 · 교정 점수판 · 토큰 잔량 · 텔레메트리 · 에이전트 대화 기록. */
import { $, el, add, clear, button, num, fx, stamp, clock, table, kv, meter, badge, muted, skeleton, changed, allocBar, cmeTable, FAM_KO, REG_KO } from "../ui.js";
import { store } from "../store.js";
import { RUN_KO } from "./desk.js";

// 초기화 시각은 epoch 초 또는 이미 만든 글로 온다.
const kst = (v) => (Number(v) > 1e9 ? new Date(Number(v) * 1000).toLocaleString("ko-KR", { timeZone: "Asia/Seoul", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : v || "-");
const GATE_STEPS = [["generated", "제안"], ["spec", "명세(현재)"], ["lookahead", "룩어헤드(현재)"], ["passed", "통과(누적)"], ["shadow", "그림자"], ["scorecard", "성적표"], ["promoted", "모의승격"]];
const PEN_KO = { regime_fragility: "국면 취약", tail_correlation: "꼬리 상관", liquidity_cliff: "유동성 절벽", factor_crowding: "요인 쏠림", hidden_event: "숨은 이벤트" };
const WEEK = ["일", "월", "화", "수", "목", "금", "토"];
/* scripts/belief_fusion.py direction() 과 같은 규칙 */
const direction = (f) => (f.expected_return_bps > 0 && f.p_up > 0.5 ? "LONG" : f.expected_return_bps < 0 && f.p_up < 0.5 ? "SHORT" : "FLAT");

export function createMesh({ api, els, openAgent, openSymbol, run, isActive, isDesk }) {
  let filter = "all";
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
    if (!box.firstChild) box.appendChild(muted("아직 ANIP 믿음이 없습니다."));
  }

  function renderStrip() {
    const d = store.telemetry, box = els.anipStrip; if (!d) return;
    const syms = (d.anip && d.anip.symbols) || {}, tel = d.telemetry || {}, vetoes = Array.isArray(tel.vetoes_today) ? tel.vetoes_today : [];
    if (!changed(box, [syms, vetoes])) return;
    clear(box);
    vetoes.slice(-4).forEach((v) => box.appendChild(el("span", "apill veto", `VETO ${typeof v === "object" ? Object.values(v).join(" · ") : v}`)));
    Object.keys(syms).sort().slice(0, 12).forEach((s) => {
      const f = syms[s].fused || {}, fam = f.family_p_up || {}, p = (v) => (num(v) === null ? "-" : fx(v, 2));
      box.appendChild(add(button("apill", null, () => openSymbol(s)), el("b", null, s), el("span", "num", `Claude ${p(fam.claude)} · Gemini ${p(fam.gemini)} · E[r] ${fx(f.expected_return_bps, 0)}bps · JSD ${fx(f.jsd)}`)));
    });
    if (!box.firstChild) box.appendChild(muted("ANIP 믿음·VETO 없음"));
  }

  const fill = (id, data, kids) => { const n = $(id); if (changed(n, data)) { clear(n); add(n, ...kids()); } };
  const pctText = (v) => (num(v) === null ? "-" : (v * 100).toFixed(1) + "%");
  const AI_ORGS = [["claude", "Claude Code"], ["gemini", "Gemini API"], ["antigravity", "Antigravity Pro"], ["codex", "Codex"]];

  /* 조직별 한 장: 남은 양·초기화 시각(/api/usage)과 호출·실패·쿨다운(/api/telemetry)을 합친다. */
  function renderOrgs() {
    const box = $("aiUsage"), d = store.telemetry || {}, lu = (d.telemetry && d.telemetry.llm_usage) || {}, ub = d.usage_board || {}, fam = ub.llm_families;
    const tools = (store.usage && store.usage.tools) || (Array.isArray(ub.tools) ? ub.tools : []);
    if (!store.telemetry && !store.usage) return;
    if (!changed(box, [tools, lu, fam || null])) return;
    clear(box);
    AI_ORGS.forEach(([k, name]) => {
      const f = (Array.isArray(fam) ? fam.find((x) => x && (x.key === k || x.name === k)) : fam && fam[k]) || {};
      const t = tools.find((x) => x && (x.key === k || String(x.name || "").toLowerCase().includes(k))) || {};
      const u = lu[k] || {}, wins = Array.isArray(t.windows) ? t.windows : [];
      const cooling = num(u.cooldown_until) !== null && u.cooldown_until * 1000 > Date.now();
      const item = add(el("div", "org org-" + k), add(el("div", "org-head"), el("b", null, name), badge(cooling ? "쿨다운" : t.ok === false ? "확인 실패" : wins.length ? "정상" : "확인 전", cooling || t.ok === false ? "warn" : wins.length ? "ok" : "dim")));
      wins.forEach((w) => {
        if (num(w.left) === null) return;
        const bar = el("progress", w.left < 10 ? "low" : w.left < 30 ? "mid" : "ok"); bar.max = 100; bar.value = w.left;
        add(item, add(el("div", "org-win"), el("span", null, w.label), el("b", "num", `남음 ${fx(w.left, 0)}%`)), bar, muted(`초기화 ${kst(w.resets)} (KST)`));
      });
      if (!wins.length) item.appendChild(muted(t.note || "남은 양: -"));
      item.appendChild(el("p", "org-stat num", `호출 ${f.calls ?? u.calls ?? "-"} · 성공 ${f.ok ?? u.ok ?? "-"} · 실패 ${f.fail ?? u.fail ?? "-"} · 쿼터 초과 ${u.quota_hits ?? "-"} · 쿨다운 해제 ${u.cooldown_until ? clock(u.cooldown_until) : "-"}`));
      box.appendChild(item);
    });
    if (store.usage && !tools.length) box.appendChild(muted("처음 확인 중입니다. 잠시 뒤에 보입니다."));
  }

  function renderRouting(d) {
    const r = d.routing || null;
    fill("routingBox", r, () => {
      if (!r) return [muted("라우팅 정책 자료 없음")];
      const rows = (r.tasks || []).map((t) => [t.task, ...[0, 1, 2].map((i) => { const m = (t.chain || [])[i]; return m ? (m === t.active ? badge(m, "acc") : m) : "-"; })]);
      return [add(el("p", "news-line"), badge(r.tier || "-", "acc"), el("span", null, ` ${r.effort_policy || ""}`)), rows.length ? table(["작업", "1순위", "2순위", "3순위"], rows) : muted("작업 경로 없음")];
    });
  }

  function renderPreview(d, live) {
    const p = d.signal_preview || null;
    fill("signalPreview", [live, p], () => {
      if (live) return [];
      const top = (p && p.top) || [];
      return [el("h3", null, "실시간 ANIP 라운드 대기 — 최신 정량 시그널 & 융합 규격"),
        muted(`포드 ${(p && p.pod) || "-"} · 국면 ${(p && (REG_KO[p.regime] || p.regime)) || "-"} · 후보 ${p && p.candidates && p.candidates.length ? p.candidates.join(", ") : "-"}`),
        top.length ? table(["TA 상위", "점수"], top.slice(0, 6).map((x) => [x.symbol, fx(x.score, 2)])) : muted("TA 점수 없음"),
        ...((p && p.fusion) || []).map((x) => muted(`· ${x}`)),
        muted("정량 지표이며 모델의 믿음(belief)이 아닙니다.")];
    });
  }

  function renderTelemetry() {
    const d = store.telemetry; if (!d) return;
    renderStream(d);
    const tel = d.telemetry || {}, anip = d.anip || {}, hyp = d.hypotheses || {}, syms = anip.symbols || {};
    const cards = $("anipCards");
    if (changed(cards, syms)) {
      clear(cards);
      Object.keys(syms).sort().forEach((s) => cards.appendChild(anipCard(s, syms[s] || {})));
    }
    renderPreview(d, Object.keys(syms).length > 0);
    renderOrgs();
    renderRouting(d);

    const ms = tel.model_scores || {};
    fill("calib", ms, () => {
      const rows = Object.keys(ms).sort().map((f) => [FAM_KO[f] || f, fx((ms[f] || {}).brier, 4), fx((ms[f] || {}).bss, 3), fx((ms[f] || {}).logloss, 4), (ms[f] || {}).n ?? "-"]);
      return [rows.length ? table(["모델", "Brier", "BSS", "LogLoss", "표본"], rows) : muted("교정 점수가 아직 없습니다.")];
    });
    const eb = d.eval_budget || null;
    fill("evalBox", eb, () => [meter("평가 예산", eb && num(eb.used) !== null && eb.limit ? eb.used / eb.limit : 0, eb ? `${eb.used ?? "-"} / ${eb.limit ?? "-"}회` : "-", "ok"),
      muted(`(에이전트, 공급자)당 최대 ${(eb && eb.per_agent_cap) ?? "-"}개. 실제 호출은 주인님 승인 뒤에만 합니다.`)]);

    const rp = tel.regime_posterior || {}, cp = num(tel.bocpd_change_prob), vtr = num(tel.vix_term_ratio);
    fill("regimeBox", [rp, cp, vtr], () => [...["BULL", "SIDEWAYS", "VOLATILE", "CRASH"].map((k) => meter(REG_KO[k], rp[k], pctText(rp[k]), k === "CRASH" ? "bad" : k === "VOLATILE" ? "warn" : "ok")),
      meter("BOCPD 변화점", cp, pctText(cp), cp > 0.5 ? "bad" : cp > 0.2 ? "warn" : "ok"),
      meter("VIX/VIX3M", vtr === null ? 0 : vtr / 1.5, fx(vtr, 3), vtr > 1 ? "bad" : vtr > 0.9 ? "warn" : "ok"),
      muted("VIX/VIX3M 이 1 을 넘으면 단기 공포가 장기보다 큰 역전 구간입니다.")]);

    const rmt = tel.rmt || {}, ar = num(rmt.absorption_ratio);
    const get = (k) => (tel[k] !== undefined && tel[k] !== null ? tel[k] : d[k]);
    const pe = get("permutation_entropy"), vx = get("vix"), vt = get("vetoes_today"), tl = get("transfer_entropy");
    const links = Array.isArray(tl) ? tl : (tl && Array.isArray(tl.links) ? tl.links : []);
    const jm = num(tel.jsd_mean), jb = tel.jsd_by_symbol || {};
    fill("rmtBox", [rmt, pe || null, vx || null, vt || null, links, jm, jb], () => {
      const lrows = links.filter((x) => x && typeof x === "object").slice(0, 12).map((x) => [x.src ?? "-", x.dst ?? "-", fx(x.te, 4)]);
      return [meter("흡수율", ar, pctText(ar), ar > 0.8 ? "bad" : ar > 0.6 ? "warn" : "ok"), kv("유효 순위", fx(rmt.effective_rank, 1)),
        kv("VIX", fx(num(vx) !== null ? vx : vx && (vx.close ?? vx.value), 1)), kv("순열 엔트로피", fx(num(pe) !== null ? pe : pe && pe.value, 3)),
        kv("오늘 거부", `${Array.isArray(vt) ? vt.length : num(vt) !== null ? vt : "-"}건`),
        lrows.length ? table(["원천", "대상", "전달 엔트로피"], lrows) : muted("전달 엔트로피 링크: -"),
        meter("Claude–Gemini JSD", jm === null ? 0 : jm / 0.693, fx(jm, 3), jm > 0.25 ? "bad" : "ok"),
        ...Object.keys(jb).sort().map((s) => meter(s, (num(jb[s]) || 0) / 0.693, fx(jb[s], 3), jb[s] > 0.25 ? "bad" : "ok"))];
    });

    const hs = tel.hypotheses || {}, by = hyp.by_status || {};
    fill("gateBox", [hs, hyp], () => {
      const ALIAS = { spec: "specified", lookahead: "lookahead_tested", passed: "gauntlet", promoted: "promoted_paper" };
      const cnt = (k) => (num(hs[k]) !== null ? hs[k] : num(by[k]) !== null ? by[k] : num(by[ALIAS[k]]) !== null ? by[ALIAS[k]] : 0);
      const steps = el("div", "tsteps");
      GATE_STEPS.forEach(([k, label], i) => steps.appendChild(add(el("div", "tstep"), el("b", "num", String(cnt(k))), el("span", null, (i ? "→ " : "") + label))));
      const rej = el("ul", "tlist"); (hyp.rejected || []).slice(-10).forEach((h) => rej.appendChild(el("li", "news-line", `${h.id} ${h.statement} — ${h.reason || "사유 없음"}`)));
      return [steps, kv("누적 가설", `${hyp.total ?? "-"}건`), el("h3", null, `기각 ${num(hs.rejected) !== null ? hs.rejected : (hyp.rejected || []).length}건`), rej];
    });

    const mix = d.roster_mix || null;
    fill("mixBox", [tel.pod_allocation || null, mix], () => {
      const bars = (title, map) => {
        const keys = Object.keys(map || {}), sum = keys.reduce((t, k) => t + (num(map[k]) || 0), 0);
        return [el("h3", null, title), ...(keys.length ? keys.map((k) => meter(k, sum ? map[k] / sum : 0, `${map[k]}명`, "ok")) : [muted("자료 없음")])];
      };
      return [el("h3", null, "포드 배분 (참고용)"), allocBar(tel.pod_allocation), ...bars("AI 조직별", mix && mix.providers), ...bars("모델별", mix && mix.models)];
    });

    fill("cmeBox", [tel.cme_futures_summary || null, syms, tel.vetoes_today || null], () => {
      const rules = Object.keys(syms).sort().map((s) => [s, [...new Set(((syms[s] || {}).beliefs || []).map((x) => x && x.falsification_trigger).filter(Boolean))]]).filter((x) => x[1].length);
      return [el("h3", null, "CME 선물 노출 (모의 장부)"), cmeTable(tel.cme_futures_summary), el("h3", null, "가설 무효화 감시"),
        ...(rules.length ? rules.map(([s, v]) => muted(`${s}: ${v.join(" · ")}`)) : [muted("감시 중인 무효화 규칙 없음")])];
    });
  }

  async function loadUsage() {
    const d = await api.get("/api/usage");
    if (!d) return;
    store.usage = d;
    renderOrgs();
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
  function ticket(o) {
    const lim = num(Number(o.limit)), stop = num(Number(o.stop)), target = num(Number(o.target));
    const rr = o.stop && o.target && lim !== null && lim > stop ? (target - lim) / (lim - stop) : null;
    let ln = `${o.qty}주, 지정가 $${fx(Number(o.limit))}`;
    if (o.stop) ln += `, 손절 $${fx(Number(o.stop))}`;
    if (o.target) ln += `, 목표 $${fx(Number(o.target))}`;
    if (rr !== null) ln += `, 손익비 ${rr.toFixed(2)}`;
    return add(el("div", "ticket-row"), el("span", "tk", o.ticker), badge(o.side === "SELL" ? "SELL 매도" : "BUY 매수", o.side === "SELL" ? "bear" : "bull"), el("span", "num", ln), o.reason ? el("span", "why", o.reason) : null);
  }
  function renderMessage(m) {
    if (m.agent === "SYSTEM") return add(el("li", "sys"), el("span", null, m.text));
    const a = agentOf(m.agent);
    if (!a) return null;
    const b = el("div", "bubble");
    add(b, add(el("div", "who"), el("span", "nm", `${a.id} ${a.role}`), el("span", "rl", a.name), el("span", "model", a.model_label || a.model)), el("time", "msg-time num", timeLabel(m.ts)));
    const to = m.reply_to || m.to;
    if (to) {
      const r = agentOf(String(to).padStart(2, "0"));
      if (r) b.appendChild(el("p", "reply", `${a.id} ${a.role} → ${r.id} ${r.role}에게 ${m.kind === "veto" ? "VETO" : a.team === "debate" ? "반박" : "전달"}`));
    }
    b.appendChild(el("p", null, m.text));
    if (m.kind === "approved") b.appendChild(el("span", "stamp approved", "승인 APPROVED"));
    if (m.kind === "veto") b.appendChild(el("span", "stamp veto", "거부 VETO"));
    if (m.orders && m.orders.length) { const t = el("div", "ticket"); m.orders.forEach((o) => t.appendChild(ticket(o))); b.appendChild(t); }
    if (m.chips && m.chips.length) { const c = el("div"); m.chips.forEach((x) => c.appendChild(add(el("span", "chip " + (x.tone || "flat")), el("b", null, x.t), x.v ? el("span", null, x.v) : null))); b.appendChild(c); }
    if (m.items && m.items.length) {
      const wrap = m.kind === "proposal" ? add(el("details"), el("summary", null, `종목별 근거 ${m.items.length}개 보기`)) : el("div");
      const ul = el("ul", "items"); m.items.forEach((t) => ul.appendChild(el("li", null, t))); wrap.appendChild(ul); b.appendChild(wrap);
    }
    return add(el("li", `msg team-${a.team}` + (m.kind === "veto" ? " veto-msg" : m.kind === "approved" ? " ok-msg" : "")), avatar(a), b);
  }
  function typingRow(id, label) {
    const a = agentOf(id); if (!a) return null;
    return add(el("li", "msg typing"), avatar(a), add(el("div", "bubble"), add(el("div", "who"), el("span", "nm", a.role), el("span", "rl", label)), add(el("span", "dots"), el("i"), el("i"), el("i"))));
  }
  const keep = (m) => filter === "all" ? true : filter === "debate" ? !!(m.reply_to || m.to || (agentOf(m.agent) || {}).team === "debate")
    : !!((m.orders && m.orders.length) || ["veto", "approved", "proposal"].includes(m.kind));
  function standby() {
    const d = store.snap.deployment; if (!d) return null;
    const seq = (d.planned_steps.length ? d.planned_steps : d.template_steps).map((s) => s.join("·")).join(" → ");
    const go = button("cmd primary", "▶ 모의 세션 개시", () => run("start")), scan = button("cmd", "포드 후보 스캔", () => run("run_pod_scan"));
    go.disabled = scan.disabled = store.view === "live";
    return add(el("li", "standby card"), el("b", null, `대기 브리핑 · ${d.pod_ko} 포드`), el("span", "num", `${d.planned_steps.length ? "편성" : "기본 편성"} ${seq}`),
      el("span", null, d.candidates.length ? `후보: ${d.candidates.join(", ")}` : d.standby_reason), add(el("div", "btn-row"), go, scan));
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
    if (store.channel === "work") return;
    if (!changed(feed, [store.channel, filter, store.view, snap.deployment, all, c.running, c.next_agent, store.replay && [store.replay.next, store.replay.shown.size]])) return;
    const nearBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 90, first = !feed.firstChild;
    clear(feed);
    if (!all.length) {
      const rn = c.run;
      const hint = store.channel === "trade" && rn ? `실행 ${rn.run_id}: ${RUN_KO[rn.status] || rn.status} · ${rn.stage || "-"} · 이 실행에서 기록된 발언이 아직 없습니다.` + (rn.last_error ? ` 마지막 오류: ${rn.last_error.text}` : "")
        : store.channel === "trade" ? "Claude Code에서 /start 를 보내면 여기에 대화가 쌓입니다." : "Claude Code에서 개발 점검을 실행하면 13~17번의 회의가 보입니다.";
      const card = store.channel === "trade" ? standby() : null;
      if (card) feed.appendChild(card);
      feed.appendChild(add(el("li", "empty"), el("b", null, store.channel === "trade" ? "아직 토론 기록이 없습니다" : "아직 개발 회의 기록이 없습니다"), el("span", null, hint)));
    }
    const shown = all.filter((m) => m.agent === "SYSTEM" || keep(m));
    const ordered = all.filter((m) => m.agent !== "SYSTEM").every((m) => m.ts)
      ? shown.slice().sort((x, y) => (x.agent === "SYSTEM" ? -1 : y.agent === "SYSTEM" ? 1 : String(x.ts).localeCompare(String(y.ts)))) : shown;
    $("pulse").textContent = c.running ? "● 실시간 교신 중" : "대기 중";
    $("pulse").setAttribute("class", "pill" + (c.running ? " live-pulse" : ""));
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
    $("tabWork").setAttribute("aria-selected", String(ch === "work"));
    const work = ch === "work";
    els.feed.hidden = work; $("workCard").hidden = !work; $("replayBtn").hidden = work; $("feedFilter").hidden = work; $("roomNote").hidden = work;
    if (store.replay) stopReplay(); else renderFeed();
    els.feed.scrollTop = els.feed.scrollHeight;
  }
  els.tabTrade.addEventListener("click", () => setChannel("trade"));
  els.tabDev.addEventListener("click", () => setChannel("dev"));
  $("replayBtn").addEventListener("click", () => (store.replay ? stopReplay() : startReplay()));
  $("tabWork").addEventListener("click", () => setChannel("work"));
  ["fltAll", "fltDebate", "fltOrders"].forEach((id) => $(id).addEventListener("click", () => {
    filter = $(id).dataset.filter;
    ["fltAll", "fltDebate", "fltOrders"].forEach((x) => $(x).setAttribute("aria-pressed", String(x === id)));
    renderFeed();
  }));

  setInterval(() => { if (isActive() && !document.hidden) loadUsage(); }, 15000);
  async function show() {
    loadUsage();
    store.telemetry = (await api.get("/api/telemetry")) || store.telemetry;
    renderTelemetry();
  }
  return { show, render: () => { if (isDesk() && !store.replay) renderFeed(); }, telemetry: () => { renderStrip(); if (isActive()) renderTelemetry(); }, stopReplay };
}
