/* 제어·진단: 명령·포드·모드, 점검표, 브로커 경로, 서비스, 무결성, 공동개발, 조직도. */
import { $, el, add, clear, button, stamp, table, kv, badge, muted, skeleton, changed, cmeTable, meter, confirmSheet, sheet, POD_KO } from "../ui.js";
import { store } from "../store.js";
import { RUN_KO } from "./desk.js";

const LEVEL_KO = { PASS: "정상", WARN: "주의", ACTION: "조치 필요" };
const LEVEL_CLS = { PASS: "ok", WARN: "warn", ACTION: "bad" };
const CONFIRM = {
  start: "최고 조율자와 투자팀의 투자 사이클을 시작합니다(모의투자, Claude 사용량이 듭니다). 계속할까요?",
  stop: "진행 중인 작업을 멈추고 자동 집행을 해제합니다. 계속할까요?",
  pause: "신규 주문을 중단합니다. 계속할까요?",
  resume: "긴급 정지를 해제합니다. 계속할까요?",
  send_journal: "오늘 매매일지 엑셀을 텔레그램으로 보냅니다. 계속할까요?",
  end_replay: "재현 화면을 끝내고 실시간 데이터로 돌아갑니다. 가상 보유 종목은 그대로입니다. 계속할까요?",
  shutdown: "사이클을 멈추고 대시보드와 수집기를 모두 끕니다. 이 화면도 끊깁니다. 계속할까요?",
};
const PANIC = "전량청산";

export function createControl({ api, els, command, say, loadPods, isActive }) {
  let loadedAt = 0, orgTimer = null, orgSig = "";
  [els.docRows, els.sysPods, $("services"), $("integrity"), $("coDev")].forEach((n) => n.appendChild(skeleton()));

  /* ---------- 명령 ---------- */
  async function run(action) {
    const extra = {};
    if (action === "start") extra.mode = $("modeSel").value;
    if (action === "panic_sell") {
      if (!await confirmSheet("전량 청산(모의)", "모의 장부의 모든 보유 종목을 청산하고 매매를 중단합니다.", { ok: "다음", danger: true })) return;
      if (!await confirmSheet("다시 확인합니다", `되돌릴 수 없습니다. 계속하려면 '${PANIC}' 을 입력하세요.`, { ok: "전량 청산", danger: true, phrase: PANIC })) return;
      extra.confirm = PANIC;
    } else if (CONFIRM[action] && !await confirmSheet("확인", CONFIRM[action], { danger: action === "shutdown" })) return;
    await command(action, extra);
  }
  document.querySelectorAll("button[data-cmd]").forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    try { await run(b.dataset.cmd); } finally { b.disabled = false; applyViewLock(); }
  }));
  els.rehearsalBtn.addEventListener("click", async () => {
    if (!await confirmSheet("모의 리허설", "모의 리허설을 실행합니다(실제 LLM 호출·주문 없음). 계속할까요?")) return;
    els.rehearsalBtn.disabled = true;
    try { await command("rehearsal"); } finally { els.rehearsalBtn.disabled = false; applyViewLock(); }
  });
  $("autoStart").addEventListener("change", async () => {
    const on = $("autoStart").checked;
    if (on && !await confirmSheet("개장 시 자동 시작", "미국장이 열릴 때마다 모의투자 사이클을 자동으로 시작합니다. Claude 사용량이 듭니다. 켤까요?")) { $("autoStart").checked = false; return; }
    await command("auto_start", { on });
  });
  /* 조작은 모의투자 화면에서만. 안전 동작(중지·중단·종료)은 언제나 가능하다. */
  function applyViewLock() {
    const live = store.view === "live";
    document.querySelectorAll("[data-paper]").forEach((b) => { b.disabled = live; });
    $("modeSel").disabled = live; els.podSel.disabled = live; $("autoStart").disabled = live; $("podSheetBtn").disabled = live;
  }

  async function switchPod(key) {
    const d = store.pods || {};
    const status = await command("pod", { pod: key });
    const pod = (d.pods || []).find((p) => p.key === key);
    if (status === 200 && pod) $("modeSel").value = pod.legacy;          // 바로 누르는 /start 가 이전 모드를 보내지 않게
    else if (status !== 200 && d.current) els.podSel.value = d.current;
    loadPods();
  }
  els.podSel.addEventListener("change", async () => {
    const key = els.podSel.value;
    if (await confirmSheet("운용 포드 바꾸기", `${els.podSel.selectedOptions[0].textContent} 포드로 바꿀까요?`)) switchPod(key);
    else if (store.pods) els.podSel.value = store.pods.current;
  });
  $("modeSel").addEventListener("change", async () => { await command("mode", { mode: $("modeSel").value }); loadPods(); });

  function renderPodSelect() {
    const d = store.pods, sel = els.podSel;
    if (!d || document.activeElement === sel) return;
    const sig = (d.pods || []).map((p) => p.key).join(",");
    if (sel.dataset.sig !== sig) {
      clear(sel);
      (d.pods || []).forEach((p) => { const o = el("option", null, `${p.id} · ${p.ko}`); o.value = p.key; sel.appendChild(o); });
      sel.dataset.sig = sig;
    }
    if (d.current) sel.value = d.current;
  }

  function render() {
    const snap = store.snap;
    applyViewLock();
    if (!snap || !snap.status) return;
    const s = snap.status, l = s.limits, sel = $("modeSel");
    if (document.activeElement !== sel) sel.value = s.mode;
    els.modeSum.textContent = `투자 모드: ${s.mode_ko}`;
    $("startBtn").textContent = `▶ 투자 시작 /start ${{ beast: 1, scalp: 2, long: 3 }[s.mode]}`;
    if (document.activeElement !== $("autoStart")) $("autoStart").checked = !!s.auto_start;
    const run = snap.cycle && snap.cycle.run, live = run && ["running", "waiting", "queued"].includes(run.status);
    $("endReplay").hidden = !s.replay; $("replayTag").hidden = !s.replay;
    const base = s.sim_time ? `과거 장 재생: 한국 ${s.sim_time}` : `과거 시점 재현 중: 한국 ${s.replay} 까지의 데이터`;
    $("replayTag").textContent = !s.replay ? "" : live ? `${base} · 진행 중 (${run.run_id})` : run ? `${base} · ${RUN_KO[run.status] || run.status} — 지금 진행 중인 재생은 없습니다` : `${base} · 실행 기록 없음(진행 여부 확인 불가)`;
    const box = $("modeCard");
    if (!changed(box, [s.mode_ko, s.common, l])) return;
    add(clear(box), el("p", "news-line", s.mode_ko), muted(s.common), kv("모드 자금", (l.alloc * 100).toFixed(0) + "%"), kv("종목당 상한", (l.single * 100).toFixed(0) + "%"), kv("동시 보유", `${l.positions}개`),
      kv("손절폭", `${(l.stop[0] * 100).toFixed(1)}~${(l.stop[1] * 100).toFixed(0)}%`), kv("최소 손익비", String(l.rr)), kv("보유 기간", l.hold), kv("회의(뉴욕)", l.meetings.join(" ")));
  }

  /* ---------- 진단 ---------- */
  async function doctor() {
    const d = await api.get("/api/doctor"), meta = $("docMeta"), rows = els.docRows;
    if (!d) { meta.textContent = "점검 결과를 불러오지 못했습니다."; return; }
    const c = d.counts || {};
    meta.textContent = (d.running ? "점검 중… " : "") + (d.ts ? `마지막 점검 ${String(d.ts).slice(0, 19).replace("T", " ")} · ` : "아직 점검 결과 없음 · ") +
      `정상 ${c.PASS || 0} · 주의 ${c.WARN || 0} · 조치 ${c.ACTION || 0}` + (d.error ? ` · ${d.error}` : "");
    if (!changed(rows, d.rows)) return;
    clear(rows);
    if ((d.rows || []).length) rows.appendChild(table(["상태", "항목", "내용"], d.rows.map((r) => [badge(LEVEL_KO[r.level] || r.level, LEVEL_CLS[r.level]), r.name, r.detail])));
  }
  function brokers() {
    const p = store.pods, sp = els.sysPods;
    if (!p) return;
    if (!changed(sp, p)) return;
    clear(sp);
    sp.appendChild(table(["#", "포드", "기본 모드", "거래소", "최대 보유"], (p.pods || []).map((x) =>
      [x.id, x.ko + (x.key === p.current ? " (현재)" : ""), x.legacy, (x.exchanges || []).join(" "), x.max_hold_days === null ? "제한 없음" : x.max_hold_days === 0 ? "당일" : `${x.max_hold_days}일`])));
    const cov = p.coverage || {}, br = p.broker || {}, eq = br.equities || {}, fu = br.futures || {};
    add(sp, el("h3", null, "거래소 범위"), table(["거래소", "다루는 포드"], Object.keys(cov).map((k) => [k, cov[k].map((x) => POD_KO[x] || x).join(", ")])),
      el("h3", null, "브로커 경로"), table(["구분", "브로커", "자산", "비고"], [
        ["주식·ETF", eq.broker || "-", (eq.asset_classes || []).join(", ") || "-", eq.futures_supported ? "선물 지원" : "선물 미지원"],
        ["선물", fu.broker || "-", (fu.asset_classes || []).join(", ") || "-", `${fu.paper_only ? "모의 전용" : ""}${fu.stub ? " · 연결 준비 중" : ""}${Array.isArray(fu.contracts) ? ` · 계약 ${fu.contracts.length}종` : ""}`]]),
      muted("모의/실전 여부는 이 화면에서 판단하지 않습니다(키를 읽지 않음). 실전 주문은 터미널·텔레그램에서만 합니다."),
      el("h3", null, "CME 선물 노출"), cmeTable(p.cme_exposure));
  }
  async function system() {
    const d = await api.get("/api/system"), box = $("services"), integ = $("integrity");
    if (!d) return;
    const ago = (s) => (s === null ? "없음" : s < 90 ? `${s}초 전` : s < 5400 ? `${Math.round(s / 60)}분 전` : `${Math.round(s / 3600)}시간 전`);
    if (changed(box, [d.services, d.auto, d.errors, d.actions])) {
      clear(box);
      add(box, table(["기능", "상태"], d.services.map((s) => [s.name, s.running ? "● 켜짐" : "○ 꺼짐"])),
        d.services.some((s) => !s.running) ? button("btn", "꺼진 수집기 켜기", () => command("restart_services")) : null,
        el("h3", null, "자동 시작"), el("p", "news-line", `${d.auto.enabled ? "켜짐" : "꺼짐"} · 다음 개장(한국시간) ${d.auto.next || "-"}${d.auto.last ? ` · 마지막 시도 ${d.auto.last_date}: ${d.auto.last}` : ""}`),
        el("h3", null, "최근 오류"));
      if (!d.errors.length) box.appendChild(muted("최근 오류가 없습니다."));
      d.errors.forEach((e) => box.appendChild(el("p", "news-line", e)));
      box.appendChild(el("h3", null, "최근 명령 기록"));
      box.appendChild(d.actions.length ? table(["시각", "명령", "결과"], d.actions.map((a) => [String(a.ts).replace("T", " "), a.action, a.result])) : muted("아직 없습니다."));
    }
    const perf = await api.get(`/api/performance?view=${store.view}`);
    if (!changed(integ, [d.fresh, perf && perf.integrity])) return;
    clear(integ);
    const i = perf && perf.integrity;
    integ.appendChild(el("p", "news-line", !i ? "장부 점검 결과가 없습니다." : i.problems.length ? `장부 점검 이상: ${i.problems.join(" · ")}` : `장부 점검 이상 없음 (${i.date})`));
    integ.appendChild(table(["데이터", "마지막 갱신"], d.fresh.map((f) => [f.name, ago(f.age)])));
  }
  async function coDev() {
    const d = await api.get("/api/co_dev"), box = $("coDev");
    if (!d || !changed(box, d)) return;
    clear(box);
    const p = d.progress || { done: 0, total: 0 };
    add(box, kv("상태", d.stop_requested ? "중지 요청됨" : d.running ? "실행 중" : "대기"), meter("백로그", p.total ? p.done / p.total : 0, `${p.done}/${p.total}`, "ok"));
    if ((d.backlog || []).length) box.appendChild(table(["ID", "과제", "우선순위", "상태"], d.backlog.map((b) => [b.id, b.title, b.priority, b.status])));
    else box.appendChild(muted("백로그가 없습니다."));
    (d.recent_cycles || []).slice(-6).reverse().forEach((c) => {
      const det = add(el("details"), el("summary", null, `${c.task_id || c.id} · ${c.title || ""} · ${c.status || ""}`));
      (c.debate || []).forEach((m) => det.appendChild(add(el("div", "scard"), el("b", null, `${m.who || "-"}${m.verdict ? " · " + m.verdict : ""}`), el("span", null, m.text || ""))));
      if (c.diff_summary) det.appendChild(el("p", "news-line", `변경 요약: ${typeof c.diff_summary === "object" ? Object.values(c.diff_summary).join(" · ") : c.diff_summary}`));
      if (c.gate) det.appendChild(el("p", "news-line", `관문 결과: ${typeof c.gate === "object" ? Object.entries(c.gate).map(([k, v]) => `${k} ${v === true ? "통과" : v === false ? "실패" : v}`).join(" · ") : c.gate}`));
      det.appendChild(muted(stamp(c.ts)));
      box.appendChild(det);
    });
  }
  function load() { loadedAt = Date.now(); doctor(); system(); coDev(); loadPods().then(brokers); }
  $("docRefresh").addEventListener("click", load);
  setInterval(() => { if (isActive() && !document.hidden && Date.now() - loadedAt > 15000) load(); }, 5000);

  /* ---------- 조직도 ---------- */
  async function loadOrg() {
    const d = await api.get("/api/org");
    if (!d) return;
    const sig = JSON.stringify(d), updated = orgSig && sig !== orgSig, body = $("orgBody");
    if (sig === orgSig) return;
    orgSig = sig;
    clear(body);
    body.appendChild(el("p", "news-line", "주인님 ▸ 00 최고 조율자 ▸ 아래 세 조직"));
    d.companies.forEach((c) => {
      const box = add(el("section"), el("h3", null, `${c.name} — ${c.note}`));
      c.groups.forEach((g) => {
        const ul = el("ul", "org-list");
        g.members.forEach((m) => {
          const n = m.node;
          ul.appendChild(add(el("li"), el("span", null, `${m.id ? m.id + " " : ""}${n ? n.name : m.name} `), el("span", "org-model", `(${m.model})`), n ? el("span", "org-io", `입력 ${n.input} → 출력 ${n.output}`) : null));
        });
        add(box, el("h4", null, g.team), ul);
      });
      body.appendChild(box);
    });
    $("orgSub").textContent = updated ? "방금 모델 설정이 바뀌어 반영했습니다." : "괄호 안은 지금 쓰는 모델입니다. 열어 두면 5초마다 확인합니다.";
  }
  function openOrg() {
    orgSig = ""; clear($("orgBody")).appendChild(skeleton());
    $("orgDlg").showModal(); loadOrg();
    clearInterval(orgTimer); orgTimer = setInterval(loadOrg, 5000);
  }
  $("orgBtn").addEventListener("click", openOrg);
  $("orgClose").addEventListener("click", () => $("orgDlg").close());
  $("orgDlg").addEventListener("close", () => clearInterval(orgTimer));

  return { render, show: () => { render(); load(); }, renderPods: () => { renderPodSelect(); if (isActive()) brokers(); }, run, switchPod, openOrg };
}
