/* 리서치·보고서: 알파 랩 / 자율 DSL / 최적화·TCA / 기관 보고서 / 성과. */
import { $, el, add, clear, button, dir, num, fx, usd, pct, stamp, clock, table, stats, badge, muted, skeleton, changed, tree, POD_KO } from "../ui.js";
import { store } from "../store.js";

const VERDICT_KO = { READY_FOR_PAPER_RESEARCH: "모의 연구 준비됨", HOLD: "보류 (증거 부족)", REJECTED: "폐기" };
const STATUS_KO = { PASS: "통과", HOLD: "보류", REJECTED: "폐기", INSUFFICIENT_EVIDENCE: "증거 부족", UNVERIFIED: "미검증" };
const STATUS_CLS = { PASS: "ok", HOLD: "warn", REJECTED: "bad", INSUFFICIENT_EVIDENCE: "warn", UNVERIFIED: "dim" };
const KIND_KO = { daily: "일간", weekly: "주간", monthly: "월간", other: "기타" };
const st = (s) => badge(STATUS_KO[s] || s, STATUS_CLS[s]);
const card = (title, sub, ...kids) => add(el("section", "card"), el("h2", null, title), sub ? muted(sub) : null, ...kids);

export
function createResearch({ api, els, previewFrame, isActive }) {
  let seg = "alpha", kind = "", reports = [], loadedAt = 0, perfChart = null;
  const panels = { alpha: $("segAlpha"), dsl: $("segDsl"), opt: $("segOpt"), reports: els.reports, perf: $("segPerf") };
  [els.alphaLab, $("v12Box"), els.repList, $("dslBox"), $("optBox"), $("tcaBox"), $("signalBox"), $("perfBox")].forEach((n) => n.appendChild(skeleton()));

  function setSeg(s) {
    seg = s;
    $("researchSeg").querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.seg === s)));
    Object.keys(panels).forEach((k) => { panels[k].hidden = k !== s; });
    load();
  }
  $("researchSeg").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => setSeg(b.dataset.seg)));

  function alphaLab(a) {
    const box = clear(els.alphaLab);
    if (!a || !a.ran) {
      add(box, el("p", "big", (a && a.label) || "미실행"), muted("알파 랩 V3 결과 파일이 아직 없습니다. 실행 전에는 성과를 표시하지 않습니다."));
      return;
    }
    box.appendChild(muted(`${a.version || ""} · ${a.ts ? stamp(a.ts) : "시각 없음"} · 가설 ${a.rows.length}개`));
    const pc = (v) => (num(v) === null ? "-" : (v * 100).toFixed(1) + "%");
    box.appendChild(table(["ID", "가설", "CAGR(순)", "샤프", "MDD", "CPCV 샤프", "관문", "시도 수", "홀드아웃", "사유·비고"], a.rows.map((r) =>
      [r.id, r.name, pc(r.cagr), fx(r.sharpe), pc(r.mdd), fx(r.cpcv_sharpe), st(r.passed === true ? "PASS" : r.passed === false ? "REJECTED" : "UNVERIFIED"), r.n_trials || "-", r.holdout_reused ? "재사용됨" : "-", r.reasons || r.note || "-"])));
    (a.limitations || []).forEach((t) => box.appendChild(muted("한계: " + t)));
    box.appendChild(muted("생존 편향(현재 상장 종목 기준) 등 한계가 있습니다. 백테스트는 미래 수익의 증명이 아닙니다."));
  }
  const v14Card = (title, sub) => {
    const body = add(el("div"), skeleton());
    $("segAlpha").appendChild(card(title, sub, body));
    return body;
  };
  const tierBox = v14Card("Tier A 탐색 결과 (H0039~H0041)", "탐색 결과이며 채택 근거가 아닙니다. 주문·한도에 연결하지 않습니다.");
  const behBox = v14Card("행동·위상 지표 (읽기 전용)", "연구용 관측값입니다. 매매 신호가 아닙니다.");

  function v14(d) {
    const none = "자료 없음", val = (v, f) => (num(v) === null ? none : f(v));
    const verdict = { rejected: "기각", not_adopted: "미채택" };
    if (changed(tierBox, d.tier_a)) {
      add(clear(tierBox), table(["ID", "가설", "통계", "판정", "비고"], (d.tier_a || []).map((r) =>
        [r.id, r.name, r.stats.length ? add(el("div"), ...r.stats.map((t) => el("div", "num", t))) : none,
          badge(verdict[r.verdict] || none, "dim"), r.notes.join(" · ") || "-"])));
    }
    if (changed(behBox, d.behavior)) {
      const b = d.behavior || { symbols: [], cot: [] };
      if (b.pending) add(clear(behBox), muted("계산 중입니다. 잠시 뒤 자동으로 표시합니다."));
      else add(clear(behBox), el("h3", null, "CGO · MAX(복권) · LPPLS · TDA · Fisher-Rao"),
        table(["종목", "기준일", "CGO", "MAX (최근 21일 상위 5)", "LPPLS 신뢰도", "TDA z (직전 120일)", "Fisher-Rao 거리"], b.symbols.map((r) =>
          [r.symbol, r.date || none, val(r.cgo, (v) => pct(v, 1)),
            val(r.max5, (v) => pct(v, 2, false) + (num(r.max_pct) === null ? "" : ` · 1년 백분위 ${Math.round(r.max_pct * 100)}`)),
            val(r.lppls, (v) => fx(v)), val(r.tda, (v) => fx(v)), val(r.fisher_rao, (v) => fx(v, 3))])),
        muted("CGO 는 거래량 기반 회전율 대용치입니다. Fisher-Rao 는 최근 63일과 직전 252일의 일간수익 정규분포 사이 거리입니다."),
        el("h3", null, "COT 투기 순포지션 쏠림"),
        table(["시장", "보고 기준일", "z (직전 156주)"], b.cot.map((r) => [r.market, r.date || none, val(r.z, (v) => fx(v))])),
        muted("양수는 롱 쏠림, 음수는 숏 쏠림입니다. 개정 편향이 있습니다(현재 빈티지)."));
    }
  }
  async function v12() {
    const d = await api.get("/api/v12"), box = $("v12Box");
    if (!d) return;
    v14(d);
    if (!changed(box, d)) return;
    clear(box);
    const none = "자료 없음";
    const perf = (p) => {
      if (num(p.cagr) === null) return "-";
      return add(el("span", "num"), el("span", dir(p.cagr), pct(p.cagr)), el("span", "muted", ` · 샤프 ${fx(p.sharpe)} · MDD ${pct(p.mdd)}`));
    };
    const verdict = { pass: ["통과", "ok"], rejected: ["기각", "bad"], skipped: ["건너뜀", "dim"], unknown: ["미검증", "dim"] };
    const a = d.alpha;
    box.appendChild(el("h3", null, "알파 랩 V5 · S1~S8"));
    if (a) {
      add(box, table(["ID", "가설", "실제비용 (CAGR·1x)", "가혹비용 (CAGR·1x)", "판정", "기각 사유"],
        a.rows.map((r) => [r.id, r.name || "-", perf(r.real), perf(r.harsh), badge(...(verdict[r.verdict] || verdict.unknown)), r.reasons || "-"])),
        muted(`${a.ts ? stamp(a.ts) : "시각 없음"} · ${a.holdout_note || "백테스트는 미래 수익의 증명이 아닙니다."}`));
    } else box.appendChild(muted(none));
    const f = d.forward, k = d.risk;
    box.appendChild(el("h3", null, "전진검증 기록"));
    box.appendChild(stats([["기록일", `Day ${f.day === null ? "-" : f.day}/${f.of}`], ["상태", f.status || none], ["마지막 기록", f.last_date || "-"],
      ["e-값(진단용)", f.e_value == null ? "-" : `${fx(f.e_value)} (최고 ${fx(f.e_max)}) / 기준 ${fx(f.e_threshold)}`]]));
    const top = (x) => (x ? `${fx(x.value)} (${x.symbol})` : none);
    const c = k.cushion;
    box.appendChild(el("h3", null, "위험 진단"));
    add(box, stats([["하방 꼬리의존 λ_L", top(k.lambda_l)], ["점프 비율", top(k.jump)], ["컨포멀 폭", k.conformal ? `${pct(k.conformal.value, 1, false)} (${k.conformal.symbol})` : none],
      ["낙폭 쿠션", c ? `×${fx(c.multiplier)} · 낙폭 ${pct(c.drawdown, 1, false)}` : none]]), muted(`종목 중 최댓값 · ${k.ts ? stamp(k.ts) : "산출 시각 없음"}`));
  }
  async function alpha() {
    const d = await api.get("/api/research");
    if (!d || !changed($("rsGrid"), d)) return;
    alphaLab(d.alpha_lab);
    add(clear($("rsVerdict")), el("p", "eyebrow", "연구 판정"), el("p", "big " + (d.verdict === "REJECTED" ? "down" : ""), VERDICT_KO[d.verdict] || d.verdict), muted(d.reason || ""));
    clear($("rsStats")).appendChild(stats([["연구 문서", `${d.docs.filter((x) => x.exists).length} / ${d.docs.length}`], ["모델 카드", String(d.model_cards)], ["가설", String(d.hypotheses.length)],
      ["시험 기록", `${d.trials.runs}회 · ${d.trials.tried}조합`], ["통과 기록", String(d.trials.passed)]]));
    const lit = el("ul", "tlist");
    d.literature.forEach((l) => {
      const a = el("a", null, l.title); a.href = l.url; a.target = "_blank"; a.rel = "noopener noreferrer";
      lit.appendChild(add(el("li", "news-line"), a, el("span", "muted", ` · ${l.use} `), st("UNVERIFIED")));
    });
    add(clear($("rsGrid")),
      card("검증 게이트", "하나라도 미검증이면 승격하지 않습니다.", table(["게이트", "기준", "상태"], d.gates.map((x) => [x.name, x.about, st(x.status)]))),
      card("가설 레지스트리", "사전 등록한 가설만 검증합니다. 실패도 기록합니다.", d.hypotheses.length ? table(["ID", "가설", "순성과", "상태", "이유"], d.hypotheses.map((h) => [h.id, h.name, h.net || "-", st(h.status), h.reason || "-"])) : muted("등록된 가설이 없습니다.")),
      card("연구 문서", "docs/quant_research/", table(["문서", "내용", "상태"], d.docs.map((x) => [x.title, x.about, x.exists ? `작성됨 · ${clock(x.mtime)}` : "미작성"]))),
      card("연구 조직 역할", "저자는 자기 결과를 승인할 수 없고, 에이전트는 주문 권한이 없습니다.", table(["역할", "책임"], d.roles.map((r) => [r.name, r.duty]))),
      card("문헌 지도 (조사 시작점)", "전문 대조 전이라 모두 미확인입니다. 채택 목록이 아닙니다.", lit),
      card("원칙", "", ...d.notes.map((t) => el("p", "news-line", t))));
  }

  async function dsl() {
    const d = await api.get("/api/alpha_dsl"), box = $("dslBox");
    if (!d || !changed(box, d)) return;
    clear(box);
    if (!d.available) { box.appendChild(muted("DSL 가설 기록이 아직 없습니다.")); return; }
    const s = d.stats;
    box.appendChild(stats([["전체", String(s.total)], ["그림자", String(s.shadow)], ["기각", String(s.failed)]]));
    (s.items || []).slice(-60).reverse().forEach((h) => {
      const det = el("details", "ast");
      det.appendChild(el("summary", null, `${h.id} · ${h.status || "-"} · ${h.causal_ok ? "인과 검사 통과" : "인과 검사 안 됨"}`));
      add(det, el("p", null, h.formula || "-"), h.ast ? tree(h.ast, "AST") : muted("AST 없음"),
        Object.keys(h.scores || {}).length ? table(["점수", "값"], Object.entries(h.scores).map(([k, v]) => [k, fx(v, 4)])) : null, muted(stamp(h.ts)));
      box.appendChild(det);
    });
  }

  async function opt() {
    const [o, t, s] = await Promise.all([api.get("/api/portfolio_opt"), api.get("/api/tca"), api.get("/api/pod_signals")]);
    const ob = $("optBox"), tb = $("tcaBox"), sb = $("signalBox");
    if (o && changed(ob, o)) {
      clear(ob);
      if (!o.rows.length) ob.appendChild(muted("최적화 결과가 아직 없습니다."));
      else {
        add(ob, muted(`${o.method || ""} · ${stamp(o.ts)} · 현금 ${pct(o.cash_weight, 1, false)}`), table(["종목", "목표", "현재", "차이", "분할", "충격(bps)", "ETF 대용"],
          o.rows.map((r) => [r.symbol, pct(r.target_weight, 1, false), pct(r.actual_weight, 1, false), pct(r.diff, 1), Array.isArray(r.slices) ? r.slices.length : r.slices ?? "-", fx(r.impact_bps, 1), r.etf_proxy || "-"])));
      }
      (o.notes || []).forEach((n) => ob.appendChild(muted(String(n))));
    }
    if (t && changed(tb, t)) {
      clear(tb);
      const a = t.averages || {};
      add(tb, muted(`최근 ${t.count}건 평균(bps)`), stats([["지연", fx(a.delay_bps)], ["스프레드", fx(a.spread_bps)], ["시장충격", fx(a.impact_bps)], ["타이밍", fx(a.timing_bps)], ["합계", fx(a.total_tca_bps)]]));
      if (t.rows.length) tb.appendChild(table(["시각", "종목", "지연", "스프레드", "충격", "타이밍", "합계"], t.rows.slice(-30).reverse().map((r) => [stamp(r.ts), r.symbol || r.ticker || "-", fx(r.delay_bps), fx(r.spread_bps), fx(r.impact_bps), fx(r.timing_bps), fx(r.total_tca_bps)])));
    }
    if (s && changed(sb, s)) {
      clear(sb);
      const c = Array.isArray(s.candidates) ? s.candidates : Object.entries(s.candidates || {}).map(([symbol, v]) => ({ symbol, ...(v && typeof v === "object" ? v : { value: v }) }));
      if (!c.length) sb.appendChild(muted("포드 후보가 없습니다."));
      else add(sb, muted(`${POD_KO[s.pod] || s.pod || ""} · ${stamp(s.ts)}`), table(["종목", "점수·방향", "이유"], c.slice(0, 40).map((x) =>
        typeof x === "object" ? [x.symbol || x.ticker || "-", [x.score, x.side || x.direction].filter((v) => v !== undefined).join(" · ") || "-", x.reason || x.note || "-"] : [String(x), "-", "-"])));
    }
  }

  /* ---------- 기관 보고서 ---------- */
  function renderList() {
    const box = clear(els.repList), list = reports.filter((r) => !kind || r.kind === kind);
    if (!list.length) { box.appendChild(muted("리포트가 아직 없습니다.")); return; }
    const ul = el("ul", "tlist rep-list");
    list.forEach((r) => {
      const a = el("a", "dl", r.ext === "xlsx" ? "엑셀 받기" : "내려받기"); a.setAttribute("href", "/api/report?download=1&name=" + encodeURIComponent(r.name)); a.setAttribute("rel", "noopener"); a.setAttribute("download", "");
      ul.appendChild(add(el("li"), badge(KIND_KO[r.kind] || r.kind), button("link", r.name, () => showReport(r)), el("span", "muted num", `${Math.max(1, Math.round(r.size / 1024))}KB`), a));
    });
    box.appendChild(ul);
  }
  async function showReport(r) {
    $("repTitle").textContent = r.name;
    const view = clear(els.repView), actions = clear($("repActions"));
    if (r.ext === "xlsx") { view.appendChild(muted("엑셀 파일은 '엑셀 받기'로 받습니다.")); return; }
    actions.appendChild(button("btn", "인쇄", () => window.print()));
    if (r.ext === "html") {
      const a = el("a", "dl", "새 창에서 열기"); a.setAttribute("href", "/api/report_preview?name=" + encodeURIComponent(r.name)); a.setAttribute("target", "_blank"); a.setAttribute("rel", "noopener");
      actions.appendChild(a);
      view.appendChild(previewFrame(r.name));
    } else {
      const pre = el("pre", "tpreview", "불러오는 중…"); view.appendChild(pre);
      try { const resp = await fetch("/api/report?name=" + encodeURIComponent(r.name), { credentials: "same-origin", cache: "no-store" }); pre.textContent = resp.ok ? (await resp.text()).slice(0, 40000) : "불러오지 못했습니다."; }
      catch (e) { pre.textContent = "불러오지 못했습니다."; }
    }
    view.scrollIntoView({ block: "nearest" });
  }
  async function reportList() {
    const d = await api.get("/api/reports");
    if (!d || !changed(els.repList, [d, kind])) return;
    reports = d.reports || []; renderList();
  }
  $("repFilter").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
    kind = b.dataset.kind;
    $("repFilter").querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    renderList();
  }));

  /* ---------- 성과 ---------- */
  async function perf() {
    const d = await api.get(`/api/performance?view=${store.view}`), body = $("perfBox");
    if (!d || !changed(body, d)) return;
    if (perfChart) { perfChart.remove(); perfChart = null; }
    clear(body);
    const na = (v, f) => (v === null || v === undefined ? "-" : f(v));
    const title = (t) => body.appendChild(el("div", "news-day", t));
    const line = (t) => body.appendChild(el("p", "news-line", t));
    body.appendChild(stats([["총자산", usd(d.equity)], ["누적 수익률", pct(d.total_return, 2)], ["최대낙폭", pct(d.mdd, 2, false)], ["실현손익", usd(d.realized)],
      ["매수 / 매도", `${d.buys} / ${d.sells}`], ["승률", na(d.win_rate, (v) => pct(v, 0, false))], ["평균 이익", na(d.avg_win, usd)],
      ["평균 손실", na(d.avg_loss, usd)], ["손익비(PF)", na(d.profit_factor, String)], ["거부된 주문", String(d.rejected)],
      ["거래당 기대손익", na(d.expectancy, usd)], ["최장 연속 손실", `${d.worst_streak}번`]]));
    if (d.scorecard) {
      const s = d.scorecard;
      title("성적표: 에이전트 · 규칙만 · QQQ");
      if (s.days) {
        const p = (v) => (v === null || v === undefined ? "-" : pct(v, 2));
        body.appendChild(table(["구분", "누적 수익률", "최대낙폭", "샤프"], [["에이전트", s.agents], ["규칙만 (에이전트 없음)", s.rules], ["QQQ 보유", s.qqq]]
          .map(([k, x]) => [k, p(x.total), x.mdd === null ? "-" : pct(x.mdd, 2, false), x.sharpe === null ? "-" : String(x.sharpe)])));
      }
      line(s.verdict);
    }
    if (d.experiments && d.experiments.runs) line(`과거 검증 ${d.experiments.runs}회 · 시험한 조합 ${d.experiments.tried}개 · 통과 ${d.experiments.passed}개 (우연으로도 약 ${d.experiments.expected_by_luck}개)`);
    title("오늘의 손실 방지");
    line(d.guard.blocked ? `손실 ${d.guard.streak}번 연속: 오늘 신규 매수 중단`
      : `연속 손실 ${d.guard.streak}번 (3번이면 오늘 매수 중단)${d.guard.no_rebuy.length ? ` · 재매수 금지 ${d.guard.no_rebuy.join(", ")}` : ""}${d.guard.relative_strength ? " · QQQ보다 약한 종목 차단 중" : ""}`);
    if (d.by_mode.length) { title("규칙별 성과"); body.appendChild(table(["구분", "청산", "승률", "실현손익"], d.by_mode.map((m) => [m.mode, m.closed, pct(m.win_rate, 0, false), usd(m.realized)]))); }
    if (d.backtest) {
      title(`진입 규칙 과거 검증 (${d.backtest.from} ~ ${d.backtest.to})`);
      const r = (v) => na(v, (x) => `${x > 0 ? "+" : ""}${x.toFixed(2)}R`);
      body.appendChild(table(["구분", "조건", "앞 기간", "뒤 기간", "거래 수"], d.backtest.rows.map((x) => [x.mode, x.rule, r(x.before), r(x.after), x.n])));
      line("R = 손절까지의 거리를 1로 본 거래당 평균 손익. 음수는 과거에 손실이었다는 뜻입니다. 지금 목록의 종목만 본 결과라 실제보다 좋게 나올 수 있고, 앞으로의 수익을 보장하지 않습니다.");
    }
    if (d.intraday && d.intraday.report.length) { title("분봉·지수 (지금)"); d.intraday.report.forEach(line); }
    if (d.intraday && d.intraday.rows.length) {
      title(`분봉 진입 방식 검증 (${d.intraday.from} ~ ${d.intraday.to}, ${d.intraday.days}거래일)`);
      const two = (v) => v.map((x) => (x === null || x === undefined ? "-" : `${x > 0 ? "+" : ""}${x.toFixed(2)}%`)).join(" / ");
      body.appendChild(table(["방식", "조건", "비용 전 앞/뒤", "비용 후 앞/뒤", "거래 수"], d.intraday.rows.map((x) => [x.rule, x.filter, two(x.gross), two(x.net), x.n])));
      line(d.intraday.passed.length ? `통과: ${d.intraday.passed.join(", ")}` : "비용을 뺀 뒤 두 기간 모두 이익인 방식은 없습니다.");
    }
    if (d.engines && d.engines.research) { title("전 종목 공식 연구 판정"); d.engines.research.forEach(line); }
    if (d.engines && d.engines.reports.length) { title("연구 엔진 (지금)"); d.engines.reports.forEach(line); }
    if (d.engines && d.engines.long.length) {
      title(`전략 비교 (${d.engines.from} ~ ${d.engines.to})`);
      body.appendChild(table(["방식", "연 수익률", "최대낙폭", "샤프"], d.engines.long.map((x) => [x.name, na(x.cagr, (v) => pct(v, 0)), na(x.mdd, (v) => pct(v, 0, false)), na(x.sharpe, String)])));
      line(`${d.engines.passed.length ? `통과: ${d.engines.passed.join(", ")}` : "균등보유보다 두 기간 모두 나은 방식은 없습니다."} 지금 목록의 종목으로 과거를 본 것이라 수익률이 크게 부풀어 있습니다.`);
    }
    title("자산 곡선");
    if (d.curve.length < 2 || !window.LightweightCharts) body.appendChild(muted("자산 곡선은 하루 보고서가 이틀 이상 쌓이면 그려집니다."));
    else {
      const host = el("div", "perf-chart"); body.appendChild(host);
      perfChart = window.LightweightCharts.createChart(host, { ...window.QTAChartCore.baseOptions((n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim()), ...window.QTAChartCore.touchOptions(true) });
      const token = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
      perfChart.addAreaSeries({ lineColor: token("--acc"), topColor: token("--acc-soft"), bottomColor: "rgba(0,0,0,0)" }).setData(d.curve);
      perfChart.timeScale().fitContent();
    }
  }

  const LOADERS = { alpha: () => { alpha(); v12(); }, dsl, opt, reports: reportList, perf };
  function load() { loadedAt = Date.now(); LOADERS[seg](); }
  setInterval(() => { if (isActive() && !document.hidden && Date.now() - loadedAt > 30000) load(); }, 5000);
  return { show: load, setSeg, refresh: () => { $("perfBox").qtaSig = null; if (isActive()) load(); } };
}
