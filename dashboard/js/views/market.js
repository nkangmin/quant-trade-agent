/* 마켓·차트: 하위 탭(차트 / 뉴스·공시 / 선물 / 매매일지). 차트 자체는 ../chart.js */
import { $, el, add, clear, button, usd, table, muted, skeleton, changed, cmeTable, CLASS_KO, num, fx } from "../ui.js";
import { store } from "../store.js";
import { createChart } from "../chart.js";

/* scripts/futures_risk.py CONTRACTS 와 같은 순서·대용 ETF (tests/test_web_frontend_v6.py 가 대조한다) */
const FUTURES = [["ES", "SPY", "equity_index"], ["MES", "SPY", "equity_index"], ["NQ", "QQQ", "equity_index"], ["MNQ", "QQQ", "equity_index"], ["YM", "DIA", "equity_index"], ["MYM", "DIA", "equity_index"],
  ["RTY", "IWM", "equity_index"], ["M2K", "IWM", "equity_index"], ["GC", "GLD", "metals"], ["MGC", "GLD", "metals"], ["CL", "USO", "energy"], ["MCL", "USO", "energy"], ["ZB", "TLT", "rates"], ["ZN", "IEF", "rates"]];

export
function createMarket({ api, isActive }) {
  let pane = "chart", newsTab = "sym", journalDate = null, loadedAt = 0;
  const chart = createChart({ api, isActive: () => isActive() && pane === "chart", onSelect: () => { if (pane === "news") load(); } });
  const body = $("paneBody");

  function setPane(p) {
    pane = p;
    $("marketSeg").querySelectorAll("button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.pane === p)));
    $("chartPane").hidden = p !== "chart";
    $("micro").hidden = p !== "chart";
    body.hidden = p === "chart";
    body.qtaSig = null; clear(body);
    if (p === "chart") chart.show(); else { body.appendChild(skeleton()); load(); }
  }
  $("marketSeg").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => setPane(b.dataset.pane)));

  const kst = (ts, opt) => new Intl.DateTimeFormat("ko-KR", { timeZone: "Asia/Seoul", hourCycle: "h23", ...opt }).format(new Date(ts * 1000));
  const when = (ts) => (ts ? `${kst(ts, { month: "2-digit", day: "2-digit", weekday: "short" })} ${kst(ts, { hour: "2-digit", minute: "2-digit", second: "2-digit" })}` : "시각 미상");

  async function news() {
    const sym = chart.selected();
    const n = await api.get(`/api/news${sym ? `?symbol=${encodeURIComponent(sym)}` : ""}`);
    if (pane !== "news" || sym !== chart.selected() || !n || !changed(body, [n, newsTab])) return;
    clear(body);
    const head = (t) => body.appendChild(muted(t));
    const list = (items) => {
      let day = null;
      items.slice().sort((a, b) => b.ts - a.ts).forEach((i) => {
        const d = i.ts ? kst(i.ts, { year: "numeric", month: "long", day: "numeric", weekday: "long" }) : "시각을 알 수 없는 글";
        if (d !== day) { day = d; body.appendChild(el("div", "news-day", d)); }
        body.appendChild(add(el("div", "news-row"), el("time", "num", when(i.ts)), el("span", "news-src", i.src + (i.mood === "Bullish" ? " · 강세" : i.mood === "Bearish" ? " · 약세" : "")), el("span", null, i.title)));
      });
    };
    const seg = el("div", "seg");
    [["sym", sym ? `${sym} 종목` : "선택 종목"], ["event", "SEC 8-K·연준"], ["trend", "커뮤니티 화제"], ["market", `전체 ${(n.market || []).length}`]].forEach(([k, label]) => {
      const b = button(null, label, () => { newsTab = k; load(); });
      b.setAttribute("aria-pressed", String(newsTab === k)); seg.appendChild(b);
    });
    body.appendChild(seg);
    if (newsTab === "event") {
      const rows = n.events || [];
      head("공식 일정·공시 기록 (SEC 8-K, 연준 등). 외부 자료이며 매수 근거가 아닙니다.");
      if (!rows.length) head("수집된 이벤트가 없습니다.");
      else body.appendChild(table(["날짜", "출처", "종류", "종목", "제목"], rows.map((e) => [e.date, e.source, e.type, e.symbol || "시장 전체", e.title])));
    } else if (newsTab === "trend") {
      head("Reddit(ApeWisdom 집계)·StockTwits 에서 많이 언급되는 종목. 화제라는 것이 매수 근거는 아닙니다.");
      head(`집계 시각 ${when(n.trends_ts)} (한국시간)`);
      if (!(n.trends || []).length) head("수집 중입니다.");
      else body.appendChild(table(["순위", "종목", "언급(24시간)", "하루 전", "출처"], n.trends.map((t, i) => [i + 1, t.symbol, t.mentions || "-", t.prev || "-", (t.sources || []).join(", ")])));
    } else if (newsTab === "market") {
      head(`마지막 수집 ${when(n.market_ts)} · 한국시간 · 외부 글이며 검증되지 않았습니다${(n.market_errors || []).length ? " · 수집 실패: " + n.market_errors.join(", ") : ""}`);
      list(n.market || []);
    } else if (sym) {
      head(`마지막 수집 ${when(n.ts)} (한국시간)`);
      body.appendChild(el("div", "news-day", `${sym} 뉴스 · 공시`));
      if (n.news.length) list(n.news); else head(n.ts ? "새 소식이 없습니다." : "수집 중입니다. 몇 초 뒤 나타납니다.");
      body.appendChild(el("div", "news-day", `${sym} 커뮤니티 (검증되지 않은 개인 의견)`));
      if (n.community.length) list(n.community); else head(n.ts ? "글이 없습니다." : "수집 중입니다.");
      if (n.errors.length) head(`수집 실패: ${n.errors.join(", ")}`);
    } else head("종목을 먼저 고르세요.");
  }

  async function futures() {
    const [d, p] = await Promise.all([api.get(`/api/futures?view=${store.view}`), api.get("/api/pods")]);
    if (pane !== "fut" || !d || !changed(body, [d, p && p.cme_exposure])) return;
    clear(body);
    const mp = d.margin_used_pct === null || d.margin_used_pct === undefined ? "-" : `${(d.margin_used_pct * 100).toFixed(1)}%`;
    add(body, el("div", "news-day", "선물 모의 장부"), muted(d.note || ""), table(["항목", "값"], [["자산(미실현 포함)", usd(d.equity)], ["미실현 손익", usd(d.unrealized)],
      ["보유 종목", String(d.positions)], ["증거금 사용률", `${mp} (60% 초과 신규 금지 · 80% 초과 전량 정리)`],
      ["손절 시 예상 손실(갭 1.5배)", usd(d.open_stop_loss_usd)], ["전량 정리 필요", d.flatten_needed ? "예" : "아니오"]]));
    const rows = d.rows || [];
    if (!rows.length) body.appendChild(muted("보유 중인 선물이 없습니다."));
    else body.appendChild(table(["종목", "방향", "계약", "진입", "현재", "손절", "목표", "만기", "손익($)"],
      rows.map((r) => [r.symbol, r.side === "BUY" ? "매수" : "매도", r.qty, r.entry, r.last, r.stop, r.target, r.expiry, r.pnl])));
    const held = {}; rows.forEach((r) => { held[r.symbol] = (held[r.symbol] || 0) + 1; });
    add(body, el("div", "news-day", "CME 14계약과 ETF 대용 (대용은 제안일 뿐 자동 주문하지 않음)"),
      table(["계약", "자산군", "ETF 대용", "보유", "ETF 차트"], FUTURES.map(([s, etf, cls]) => [s, CLASS_KO[cls], etf, held[s] ? "보유" : "-", button("ghost", etf, () => { setPane("chart"); chart.open(etf); })])),
      el("div", "news-day", "CME 선물 노출"), cmeTable(p && p.cme_exposure));
  }

  async function journal() {
    const view = store.view;
    const j = await api.get(`/api/journal${journalDate ? `?date=${journalDate}` : ""}`);
    if (pane !== "journal" || !j || !changed(body, [j, view])) return;
    clear(body);
    const pick = el("select");
    (j.dates.includes(j.date) ? j.dates : [...j.dates, j.date]).slice().reverse().forEach((d) => { const o = el("option", null, `${d} 거래일`); o.value = d; pick.appendChild(o); });
    pick.value = j.date; pick.setAttribute("aria-label", "거래일 선택");
    pick.addEventListener("change", () => { journalDate = pick.value; load(); });
    const link = el("a", "dl", "⬇ 엑셀 내려받기");
    link.setAttribute("href", `/api/journal.xlsx?date=${encodeURIComponent(j.date)}&view=${view}`); link.setAttribute("download", "");
    body.appendChild(add(el("div", "btn-row"), pick, link));
    if (!j.rows.length) { body.appendChild(muted("이 거래일에 기록된 매매가 없습니다.")); return; }
    body.appendChild(table(["시각(한국)", "종목", "구분", "상태", "수량", "가격", "금액", "실현손익", "수수료", "근거"],
      j.rows.slice().reverse().map((r) => [r.time_kst, r.ticker, r.side === "SELL" ? "매도" : "매수", r.status, r.qty,
        r.price != null ? usd(Number(r.price)) : "-", r.amount ? usd(Number(r.amount)) : "-", r.realized_pnl != null ? usd(Number(r.realized_pnl)) : "-", r.fee != null ? usd(Number(r.fee), 3) : "-", r.reason || ""])));
  }

  function load() {
    loadedAt = Date.now();
    if (pane === "news") news(); else if (pane === "fut") futures(); else if (pane === "journal") journal();
  }
  return {
    chart, setPane,
    show: () => { if (pane === "chart") chart.show(); else load(); },
    refresh: () => { body.qtaSig = null; if (isActive()) load(); },
    tick: () => { chart.tick(); if (isActive() && pane !== "chart" && !document.hidden && Date.now() - loadedAt > 10000) load(); },
  };
}
