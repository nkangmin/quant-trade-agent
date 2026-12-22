/* 종목 칩 · 캔들 차트 · 지표 · 스크롤 잠금 · 호가/체결 · 미시구조 · 차트분석. 주문 버튼은 만들지 않는다. */
import { $, el, add, clear, button, fx, dir, kv, muted } from "./ui.js";
import { prefs } from "./store.js";

const TF_KO = { m1: "1분봉", m5: "5분봉", m15: "15분봉", m30: "30분봉", h1: "60분봉", d: "일봉", w: "주봉", mo: "월봉" };
const STAGE_KO = { STAGE2_UP: "상승추세(2단계)", ABOVE_50: "50일선 위", BELOW_50: "50일선 아래", STAGE4_DOWN: "하락추세(4단계)" };
const STRUCT_KO = { UPTREND: "고점·저점 상승", DOWNTREND: "고점·저점 하락", RANGE: "박스권" };
const EDGE_KO = { VERIFIED: "과거 검증 통과", WEAK: "과거 검증 약함", UNPROVEN: "표본 부족(미검증)" };
const TAG_KO = { held: "보유 중", closed: "투자했던 종목(현재 미보유)" };
const LIVE_KO = { live: "실시간", delayed: "지연 시세", offline: "지난 데이터", replay: "과거 재현" };
const SYMBOL = /^[A-Z][A-Z0-9.\-]{0,5}$/;

export function createChart({ api, onSelect, isActive }) {
  const C = window.QTAChartCore, LC = () => window.LightweightCharts;
  const S = { manual: false, tickers: [], sel: null, tf: "d", fitted: null, chart: null, sub: null, series: {}, lines: [], hlines: [], data: null,
    book: null, micro: null, lastChartAt: 0, lastBookAt: 0, focusAt: 0, names: {}, drawing: false, bookBusy: false, chartBusy: false, followed: null,
    locked: true,                                        // 처음에는 항상 잠금: 휠·손가락이 페이지를 스크롤한다
    opts: { type: "candle", ma: true, ema: false, bb: false, vwap: false, vol: true, lv: true, log: false, osc: "none" } };
  const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const line = (candles, values) => values.map((v, i) => (v === null ? null : { time: candles[i].time, value: v })).filter(Boolean);
  const aligned = (candles, values) => values.map((v, i) => (v === null ? { time: candles[i].time } : { time: candles[i].time, value: v }));

  function renderTickers() {
    const nav = clear($("tickerTabs"));
    const list = S.tickers.slice();
    if (S.sel && !list.some((t) => t.symbol === S.sel)) list.push({ symbol: S.sel, tag: "viewed" });
    list.forEach((t, i) => {
      const b = button(t.tag, null, () => { S.manual = false; select(t.symbol); });
      b.setAttribute("role", "tab");
      b.setAttribute("aria-selected", String(t.symbol === S.sel));
      add(b, el("span", "n", String(i + 1)), el("span", "sy", t.symbol));
      if (t.style) b.appendChild(el("span", "style-tag", t.style));
      if (t.pnl_pct !== undefined) b.appendChild(el("span", "pc num " + dir(t.pnl_pct), (t.pnl_pct > 0 ? "+" : "") + (t.pnl_pct * 100).toFixed(1) + "%"));
      else if (t.tag === "closed") b.appendChild(el("span", "pc", "청산"));
      b.title = TAG_KO[t.tag] || "";
      nav.appendChild(b);
    });
    if (!list.length) nav.appendChild(el("span", "tk-empty", "아직 투자한 종목이 없습니다. 위에서 종목코드를 검색하세요."));
  }
  function setTickers(list) {
    S.tickers = list || [];
    const listed = S.tickers.find((t) => t.symbol === S.sel);
    if (S.tickers.length && (!S.sel || (!listed && !S.manual))) { select(S.tickers[0].symbol, true); return; }
    if (!S.sel) { select(prefs.get("qta_sym", null) || "QQQ", true); return; }   // 보유 종목이 없어도 실시간 차트·호가를 띄운다
    renderTickers();
  }

  const mainSeries = () => S.series[S.opts.type];
  function ensureChart() {
    if (S.chart || !LC()) return !!S.chart;
    if (!$("chart").clientWidth) return false;                 // 숨은 화면에서는 만들지 않는다
    S.chart = LC().createChart($("chart"), { ...C.baseOptions(css), ...C.touchOptions(S.locked) });
    const hidden = { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false };
    S.series.candle = S.chart.addCandlestickSeries({});
    S.series.line = S.chart.addLineSeries({ lineWidth: 2 });
    S.series.area = S.chart.addAreaSeries({});
    S.series.vol = S.chart.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "vol", lastValueVisible: false, priceLineVisible: false });
    S.chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    S.series.ma = C.MA.map(([, color]) => S.chart.addLineSeries({ color, lineWidth: 1, ...hidden }));
    S.series.ema = C.EMA.map(([, color]) => S.chart.addLineSeries({ color, lineWidth: 1, lineStyle: 2, ...hidden }));
    S.series.bb = [0, 1, 2].map((i) => S.chart.addLineSeries({ color: i === 1 ? "rgba(142,142,147,.6)" : "rgba(214,112,168,.8)", lineWidth: 1, ...hidden }));
    S.series.vwap = S.chart.addLineSeries({ color: "#ff375f", lineWidth: 1, lineStyle: 1, ...hidden });
    S.chart.subscribeCrosshairMove((p) => renderLegend(p && p.time !== undefined ? p.time : null));
    S.chart.subscribeClick((p) => {
      if (!S.drawing || !p.point || !S.sel) return;
      const price = mainSeries().coordinateToPrice(p.point.y);
      if (price === null) return;
      const all = prefs.get("qta_hlines", {});
      all[S.sel] = [...(all[S.sel] || []), Math.round(price * 100) / 100].slice(-20);
      prefs.set("qta_hlines", all);
      setDrawing(false); drawUserLines();
    });
    S.chart.timeScale().subscribeVisibleLogicalRangeChange((r) => { if (r && S.sub) S.sub.chart.timeScale().setVisibleLogicalRange(r); });
    applyColors();
    return true;
  }
  function applyColors() {
    if (!S.chart) return;
    const up = css("--up"), dn = css("--down");
    S.chart.applyOptions(C.baseOptions(css));
    S.series.line.applyOptions({ color: css("--acc") });
    S.series.area.applyOptions({ lineColor: css("--acc"), topColor: css("--acc-soft"), bottomColor: "rgba(0,0,0,0)" });
    S.series.candle.applyOptions({ upColor: up, downColor: dn, borderUpColor: up, borderDownColor: dn, wickUpColor: up, wickDownColor: dn });
    if (S.sub) { S.sub.chart.remove(); S.sub = null; }
    drawChart();
  }
  function setLocked(on) {
    S.locked = on;
    const b = $("lockBtn");
    b.setAttribute("aria-pressed", String(!on));
    b.textContent = on ? "스크롤 잠금" : "차트 조작 중";
    b.title = on ? "눌러서 차트 이동·확대를 켭니다" : "눌러서 페이지 스크롤로 돌아갑니다";
    $("chart").classList.toggle("unlocked", !on);
    if (S.chart) S.chart.applyOptions(C.touchOptions(on));
  }

  function ensureSub() {
    const host = $("subchart");
    if (S.sub && S.sub.kind === S.opts.osc) return;
    if (S.sub) { S.sub.chart.remove(); S.sub = null; }
    host.hidden = S.opts.osc === "none";
    if (S.opts.osc === "none" || !LC()) return;
    const chart = LC().createChart(host, { ...C.baseOptions(css), ...C.touchOptions(true) });
    chart.timeScale().applyOptions({ visible: false });
    const opt = { lineWidth: 1, priceLineVisible: false };
    const s = S.opts.osc === "macd"
      ? [chart.addHistogramSeries({ priceLineVisible: false, lastValueVisible: false }), chart.addLineSeries({ ...opt, color: css("--acc") }), chart.addLineSeries({ ...opt, color: css("--warn") })]
      : [chart.addLineSeries({ ...opt, color: css("--acc") }), chart.addLineSeries({ ...opt, color: css("--warn") })];
    if (S.opts.osc !== "macd") (S.opts.osc === "rsi" ? [70, 30] : [80, 20]).forEach((p) => s[0].createPriceLine({ price: p, color: "rgba(142,142,147,.5)", lineWidth: 1, lineStyle: 2, axisLabelVisible: false }));
    S.sub = { chart, s, kind: S.opts.osc };
  }
  function drawSub() {
    ensureSub();
    if (!S.sub || !S.data) return;
    const c = S.data.candles, close = c.map((x) => x.close);
    if (S.sub.kind === "rsi") { S.sub.s[0].setData(aligned(c, C.rsi(close))); S.sub.s[1].setData([]); }
    else if (S.sub.kind === "macd") {
      const m = C.macd(close), up = css("--up"), dn = css("--down");
      S.sub.s[0].setData(c.map((x, i) => ({ time: x.time, value: m.hist[i], color: m.hist[i] >= 0 ? up : dn })));
      S.sub.s[1].setData(aligned(c, m.macd)); S.sub.s[2].setData(aligned(c, m.signal));
    } else { const st = C.stochastic(c); S.sub.s[0].setData(aligned(c, st.k)); S.sub.s[1].setData(aligned(c, st.d)); }
    const r = S.chart.timeScale().getVisibleLogicalRange();
    if (r) S.sub.chart.timeScale().setVisibleLogicalRange(r);
  }
  function drawUserLines() {
    if (!S.chart) return;
    S.hlines.forEach(([series, l]) => series.removePriceLine(l)); S.hlines = [];
    const series = mainSeries();
    (prefs.get("qta_hlines", {})[S.sel] || []).forEach((price) => S.hlines.push([series, series.createPriceLine({ price, color: css("--chart-mine"), lineWidth: 1, lineStyle: 3, axisLabelVisible: true, title: "내 선" })]));
  }
  function setDrawing(on) {
    S.drawing = on;
    $("drawBtn").setAttribute("aria-pressed", String(on));
    $("chart").classList.toggle("drawing", on);
    if (on && S.locked) setLocked(false);
  }
  function drawChart() {
    if (!ensureChart()) return;
    const d = S.data, host = $("chart");
    const old = host.querySelector(".ph"); if (old) old.remove();
    S.lines.forEach(([series, l]) => series.removePriceLine(l)); S.lines = [];
    const candles = d ? d.candles : [], close = candles.map((c) => c.close), vol = candles.map((_, i) => (d.volume[i] || {}).value || 0);
    S.series.candle.setData(S.opts.type === "candle" ? candles : []);
    const asLine = candles.map((c) => ({ time: c.time, value: c.close }));
    S.series.line.setData(S.opts.type === "line" ? asLine : []);
    S.series.area.setData(S.opts.type === "area" ? asLine : []);
    const up = css("--up"), dn = css("--down");
    S.series.vol.setData(S.opts.vol ? candles.map((c, i) => ({ time: c.time, value: vol[i], color: c.close >= c.open ? css("--upbg") : css("--downbg") })) : []);
    S.series.ma.forEach((s, i) => s.setData(S.opts.ma ? line(candles, C.sma(close, C.MA[i][0])) : []));
    S.series.ema.forEach((s, i) => s.setData(S.opts.ema ? line(candles, C.ema(close, C.EMA[i][0])) : []));
    const bb = S.opts.bb ? C.bollinger(close) : null;
    S.series.bb.forEach((s, i) => s.setData(bb ? line(candles, [bb.up, bb.mid, bb.lo][i]) : []));
    S.series.vwap.setData(S.opts.vwap && C.INTRADAY.includes(S.tf) ? line(candles, C.vwap(candles, vol)) : []);
    S.chart.priceScale("right").applyOptions({ mode: S.opts.log ? 1 : 0, scaleMargins: { top: 0.06, bottom: S.opts.vol ? 0.22 : 0.06 } });
    if (!candles.length) {
      drawSub(); drawUserLines(); renderLegend(null);
      host.appendChild(el("div", "ph", S.sel ? "이 종목의 차트 데이터를 아직 받는 중입니다.\n계속 비어 있으면 '데이터 새로고침' 을 누르세요." : "아직 투자한 종목이 없습니다.\n위 검색창에 종목코드를 넣으세요."));
      return;
    }
    const series = mainSeries();
    if (S.opts.lv) {
      const col = { avg: css("--chart-mine"), stop: css("--warn"), target: css("--ok"), support: css("--dim"), resistance: "#d670a8" };
      (d.lines || []).forEach((l) => S.lines.push([series, series.createPriceLine({ price: l.price, color: col[l.kind] || "#888888", lineWidth: 1, lineStyle: l.kind === "support" || l.kind === "resistance" ? 2 : 0, axisLabelVisible: true, title: l.label })]));
    }
    [S.series.candle, S.series.line, S.series.area].forEach((s) => s.setMarkers([]));
    series.setMarkers((d.markers || []).filter((m) => m.time).map((m) => ({ time: m.time, position: m.side === "SELL" ? "aboveBar" : "belowBar", shape: m.side === "SELL" ? "arrowDown" : "arrowUp", color: m.side === "SELL" ? dn : up, text: (m.side === "SELL" ? "매도 " : "매수 ") + fx(m.price) })));
    drawUserLines();
    const key = `${d.symbol}|${d.tf}|${d.source}`;
    if (S.fitted !== key) { S.fitted = key; fit(); }           // 종목·봉 단위가 바뀔 때만 맞춘다
    drawSub(); renderLegend(null);
  }
  function fit() {
    if (!S.chart || !S.data) return;
    const n = S.data.candles.length;
    if (n > 120) S.chart.timeScale().setVisibleLogicalRange({ from: n - (window.innerWidth < 700 ? 70 : 160), to: n + 4 });
    else S.chart.timeScale().fitContent();
  }
  function renderLegend(time) {
    const box = clear($("legend")), d = S.data;
    if (!d || !d.candles.length) return;
    const same = (c) => c.time === time || (typeof time === "object" && time && c.time === `${time.year}-${String(time.month).padStart(2, "0")}-${String(time.day).padStart(2, "0")}`);
    let i = time === null ? d.candles.length - 1 : d.candles.findIndex(same);
    if (i < 0) i = d.candles.length - 1;
    const c = d.candles[i], prev = i ? d.candles[i - 1].close : c.open, ch = prev ? c.close / prev - 1 : 0;
    const when = typeof c.time === "number" ? new Date(c.time * 1000).toISOString().slice(5, 16).replace("T", " ") : c.time;
    [when, `시 ${fx(c.open)}`, `고 ${fx(c.high)}`, `저 ${fx(c.low)}`, `종 ${fx(c.close)}`].forEach((t) => box.appendChild(el("span", "num", t)));
    box.appendChild(el("span", "num " + dir(ch), `${ch > 0 ? "+" : ""}${(ch * 100).toFixed(2)}%`));
    box.appendChild(el("span", "num", `거래량 ${fx((d.volume[i] || {}).value, 0)}`));
    const close = d.candles.map((x) => x.close);
    if (S.opts.ma) C.MA.forEach(([n]) => { const v = C.sma(close, n)[i]; if (v !== null) box.appendChild(el("span", "num", `MA${n} ${fx(v)}`)); });
    if (S.opts.ema) C.EMA.forEach(([n]) => box.appendChild(el("span", "num", `EMA${n} ${fx(C.ema(close, n)[i])}`)));
  }

  async function loadChart() {
    if (!S.sel || S.chartBusy) return;
    S.chartBusy = true;
    const sym = S.sel, tf = S.tf;
    try {
      const d = await api.get(`/api/chart?symbol=${encodeURIComponent(sym)}&tf=${tf}&view=${api.view()}`);
      if (!d || sym !== S.sel || tf !== S.tf) return;
      S.lastChartAt = Date.now();
      const sig = JSON.stringify([d.symbol, d.tf, d.asof, d.candles.length, d.candles[d.candles.length - 1], d.lines, d.markers, d.quote, d.live]);
      if (sig === S.sig) return;
      S.sig = sig; S.data = d;
      drawChart(); renderHead(); renderTa(); renderBook();
    } finally { S.chartBusy = false; if (sym !== S.sel || tf !== S.tf) loadChart(); }
  }
  function renderHead() {
    const d = S.data;
    if (d && S.tf === "d" && d.candles.length && d.volume) { const k = d.candles[d.candles.length - 1]; S.day = { symbol: S.sel, open: k.open, high: k.high, low: k.low, volume: (d.volume[d.candles.length - 1] || {}).value }; }
    $("symName").textContent = S.sel || "-";
    $("symFull").textContent = S.names[S.sel] || "";
    const px = clear($("symPx"));
    const q = (S.book && S.book.quote) || (d && d.quote);
    if (q || (d && d.candles.length)) {
      const c = d ? d.candles : [], last = q ? q.last : c[c.length - 1].close;
      const prev = q && q.prev_close ? q.prev_close : c.length > 1 ? c[c.length - 2].close : last, ch = prev ? last / prev - 1 : 0;
      px.appendChild(document.createTextNode(fx(last)));
      px.appendChild(el("span", "num " + dir(ch), `  ${ch > 0 ? "▲" : ch < 0 ? "▼" : ""} ${(Math.abs(ch) * 100).toFixed(2)}%`));
    }
    const live = (d && d.live) || {}, state = LIVE_KO[live.state] || "";
    const src = d && d.candles.length ? `${state} · ${d.source || ""} · ${TF_KO[S.tf]} · 수집 ${(d.asof || "").slice(0, 19).replace("T", " ")}${C.INTRADAY.includes(S.tf) ? " · 시각은 한국시간" : ""}` : state;
    $("chartSrc").textContent = live.reason ? `${src} · 실시간 연결 안 됨: ${live.reason}` : src;
  }
  function renderBook() {
    const bookEl = $("book"), tapeEl = $("tapeCard"), keep = {};
    [bookEl, tapeEl].forEach((e) => e.querySelectorAll("[data-sc]").forEach((n) => { keep[n.dataset.sc] = n.scrollTop; }));
    const root = clear(bookEl), side = clear(tapeEl), b = S.book;
    const scroller = (cls, label) => { const n = el("div", cls); n.tabIndex = 0; n.dataset.sc = cls; n.setAttribute("role", "region"); n.setAttribute("aria-label", label); return n; };
    const restore = () => [bookEl, tapeEl].forEach((e) => e.querySelectorAll("[data-sc]").forEach((n) => {
      n.scrollTop = n.dataset.sc in keep ? keep[n.dataset.sc] : n.dataset.sc === "ladder" ? (n.scrollHeight - n.clientHeight) / 2 : 0;
    }));
    root.appendChild(add(el("h3"), el("span", null, "호가"), el("span", "num", b && b.spread != null ? `스프레드 ${fx(b.spread)}` : "")));
    side.appendChild(add(el("h3"), el("span", null, "체결"), el("span", null, "한국시간")));
    if (!b || (!b.asks.length && !b.bids.length)) {
      root.appendChild(el("p", "none", (b && b.note) || "호가를 받는 중입니다."));
      if (!b || !(b.trades || []).length) { side.appendChild(el("p", "none", "체결 내역이 없습니다.")); return; }
    }
    const q = b.quote || (S.data && S.data.quote), prev = q && q.prev_close;
    const max = Math.max(1, ...b.asks.map((x) => x.volume), ...b.bids.map((x) => x.volume));
    const rate = (price) => { const r = prev ? price / prev - 1 : 0; return el("span", "r num " + dir(r), prev ? `${r > 0 ? "+" : ""}${(r * 100).toFixed(2)}%` : ""); };
    const row = (x, cls) => {
      const bar = el("i", "lv"); bar.style.width = Math.max(2, (x.volume / max) * 100) + "%";
      const qty = add(el("span", "q num"), bar, el("span", null, fx(x.volume, 0)));
      const price = add(el("span", "p num"), el("b", null, fx(x.price)), rate(x.price));
      return add(el("div", "bk " + cls), cls === "ask" ? qty : el("span", "q"), price, cls === "bid" ? qty : el("span", "q"));
    };
    if (b.estimated && b.note) root.appendChild(el("p", "none", `${b.note}${b.ts ? " · 기준 " + String(b.ts).slice(0, 19).replace("T", " ") + " KST" : ""}`));
    const ladder = scroller("ladder", "호가 잔량");
    b.asks.slice(0, 10).reverse().forEach((x) => ladder.appendChild(row(x, "ask")));
    b.bids.slice(0, 10).forEach((x) => ladder.appendChild(row(x, "bid")));
    root.appendChild(ladder);
    const sa = b.asks.reduce((s, x) => s + x.volume, 0), sb = b.bids.reduce((s, x) => s + x.volume, 0);
    if (sa + sb > 0) root.appendChild(add(el("div", "totals num"), el("span", "down", fx(sa, 0)), el("span", null, `매수 잔량 ${(sb / (sa + sb) * 100).toFixed(0)}%`), el("span", "up", fx(sb, 0))));
    const day = S.day && S.day.symbol === S.sel ? S.day : null;
    const stats = el("dl", "daystats num");
    [["현재가", q ? fx(q.last) : "-"], ["전일 종가", prev ? fx(prev) : "-"], ["시작", day ? fx(day.open) : "-"], ["최고", day ? fx(day.high) : "-"], ["최저", day ? fx(day.low) : "-"], ["거래량", day ? fx(day.volume, 0) : "-"]]
      .forEach(([k, v]) => add(stats, el("dt", null, k), el("dd", null, v)));
    side.appendChild(stats);
    const tape = scroller("tape", "체결 내역");
    (b.trades || []).forEach((t, i, all) => {
      const older = all[i + 1];
      tape.appendChild(add(el("div", "tr num"), el("span", null, String(t.ts).slice(11, 19)), el("span", older ? dir(t.price - older.price) : "flat", fx(t.price)), el("span", "v", fx(t.volume, 0))));
    });
    if (!tape.firstChild) tape.appendChild(el("p", "none", "체결 내역이 없습니다."));
    side.appendChild(tape);
    restore();
  }
  function renderMicro() {
    const box = clear($("micro")), m = S.micro;
    if (!m) { box.appendChild(muted("미시구조 지표: 자료 없음")); return; }
    const v = (x, f) => (x === null || x === undefined ? "-" : f(x));
    [["스프레드", v(m.spread_bps, (x) => fx(x, 1) + "bps")], ["호가 불균형 L1", v(m.obi_l1, (x) => fx(x))], ["불균형 L5", v(m.obi_l5, (x) => fx(x))], ["불균형 L10", v(m.obi_l10, (x) => fx(x))],
      ["마이크로프라이스", v(m.microprice_edge_bps, (x) => fx(x, 1) + "bps")], ["체결 흐름", v(m.trade_flow_imbalance, (x) => fx(x))], ["VPIN", v(m.vpin, (x) => fx(x))],
      ["매수 깊이", v(m.bid_depth_usd, (x) => "$" + fx(x, 0))], ["매도 깊이", v(m.ask_depth_usd, (x) => "$" + fx(x, 0))], ["유동성 절벽", v(m.liquidity_cliff, (x) => (x ? "있음" : "없음"))]]
      .forEach(([k, t]) => box.appendChild(add(el("div", "stat"), el("span", null, k), el("b", "num", t))));
  }
  async function loadBook() {
    if (!S.sel || S.bookBusy) return;
    S.bookBusy = true;
    const sym = S.sel;
    try {
      const [b, m] = await Promise.all([api.get(`/api/book?symbol=${encodeURIComponent(sym)}`), api.get(`/api/microstructure?symbol=${encodeURIComponent(sym)}`)]);
      if (sym !== S.sel) return;
      S.lastBookAt = Date.now();
      const msig = JSON.stringify(m && m.data);
      if (msig !== S.microSig) { S.microSig = msig; S.micro = m && m.data; renderMicro(); }
      if (!b) return;
      const sig = JSON.stringify(b);
      if (sig === S.bookSig) return;
      S.bookSig = sig; S.book = b; renderBook(); renderHead();
    } finally { S.bookBusy = false; }
  }
  function renderTa() {
    const body = clear($("ta")), ta = S.data && S.data.ta;
    if (!ta || ta.error) { body.appendChild(muted(ta && ta.error ? `분석 불가: ${ta.error}` : "이 종목의 차트분석이 아직 없습니다. 일봉을 받아 오면 자동으로 만들어집니다.")); return; }
    const g = el("div", "ta-grid");
    const bar = el("div", "bar2"), mark = el("i"); mark.style.left = `calc(${(ta.score + 100) / 2}% - 1px)`; bar.appendChild(mark);
    g.appendChild(add(el("div"), el("p", "eyebrow", "종합 점수 (-100 ~ 100)"), el("p", "big num " + dir(ta.score), (ta.score > 0 ? "+" : "") + ta.score), bar,
      el("p", "eyebrow", STAGE_KO[ta.trend.stage] || ta.trend.stage),
      el("p", "eyebrow", `${STRUCT_KO[ta.structure.state] || ""}${ta.structure.bos === "BOS_UP" ? " · 직전 고점 돌파" : ta.structure.bos === "BOS_DOWN" ? " · 직전 저점 이탈" : ""}`)));
    const c2 = add(el("div"), el("h4", null, "지표"), kv("RSI(14)", fx(ta.momentum.rsi, 1)), kv("ADX 추세강도", fx(ta.trend.adx, 1)),
      kv("거래량(20일 평균 대비)", ta.volume.rvol == null ? "-" : fx(ta.volume.rvol) + "배"), kv("ATR(변동폭)", `${fx(ta.volatility.atr)} (${fx(ta.volatility.atr_pct, 1)}%)`));
    if (ta.rs) c2.appendChild(kv("QQQ 대비 20일", (ta.rs.vs20 > 0 ? "+" : "") + fx(ta.rs.vs20, 1) + "%p"));
    if (ta.intraday) c2.appendChild(kv("5분봉 편향", `${{ UP: "상승", DOWN: "하락", FLAT: "중립" }[ta.intraday.bias] || "-"} · VWAP ${fx(ta.intraday.vwap)}`));
    if (ta.volatility.squeeze) c2.appendChild(kv("볼린저 폭", "수축(큰 움직임 임박 가능)"));
    c2.appendChild(el("h4", null, "패턴"));
    (ta.patterns.length ? ta.patterns : [{ name: "뚜렷한 패턴 없음", dir: 0 }]).forEach((p) => c2.appendChild(el("span", "badge " + (p.dir > 0 ? "bull" : p.dir < 0 ? "bear" : ""), p.name)));
    g.appendChild(c2);
    const c3 = add(el("div"), el("h4", null, "진입 후보 (규칙 기반, 과거 성적 포함)"));
    if (!ta.setups.length) c3.appendChild(muted("지금 조건을 만족하는 진입 셋업이 없습니다. 기다리는 것도 포지션입니다."));
    ta.setups.slice(0, 3).forEach((s) => {
      const r = el("div", "px4 num"); [`진입 ${fx(s.entry)}`, `손절 ${fx(s.stop)} (-${fx(s.stop_pct, 1)}%)`, `목표 ${fx(s.target)}`, `손익비 ${fx(s.rr, 1)}`].forEach((t) => r.appendChild(el("span", null, t)));
      const e = s.edge, cls = e.verdict === "VERIFIED" ? "v" : e.verdict === "WEAK" ? "w" : "u";
      c3.appendChild(add(el("div", "setup"), add(el("div", "hd"), el("span", null, s.ko), el("span", "num", `신뢰도 ${s.confidence}`)), r,
        el("p", "verdict " + cls, `${EDGE_KO[e.verdict]}${e.n ? ` · ${e.n}회, 승률 ${(e.win * 100).toFixed(0)}%, 평균 ${e.avg_r > 0 ? "+" : ""}${e.avg_r}R` : ""}${s.note ? " · " + s.note : ""}`)));
    });
    g.appendChild(c3);
    body.appendChild(g);
  }

  function sendFocus() { S.focusAt = Date.now(); api.post("/api/focus", { symbol: S.sel, view: api.view() }); }
  function select(sym, silent) {
    if (!sym || !SYMBOL.test(sym)) return;
    S.sel = sym; S.data = null; S.book = null; S.micro = null; S.sig = null; S.bookSig = null; S.microSig = undefined;
    renderTickers(); renderHead(); renderBook(); renderMicro(); drawChart(); renderTa();
    loadChart(); loadBook(); sendFocus();
    if (!silent && onSelect) onSelect(sym);
  }
  function open(sym) { S.manual = true; select(sym); if (S.sel === sym) prefs.set("qta_sym", sym); }
  function setTf(tf) {
    S.tf = tf; S.sig = null;
    $("tfGroup").querySelectorAll("button[data-tf]").forEach((x) => x.setAttribute("aria-pressed", String(x.dataset.tf === tf)));
  }
  function follow(sym) {                                      // 과거 재생: 그 종목의 5분 차트로 한 번 맞춘다
    if (!sym || S.followed === sym) return;
    S.followed = sym; S.manual = true; setTf("m5"); select(sym, true);
  }
  function setFull(on) { $("chartCard").classList.toggle("full", on); $("fullBtn").textContent = on ? "닫기" : "크게"; }
  function show() { if (ensureChart()) drawChart(); loadChart(); loadBook(); }
  function tick() {                                           // 1초마다, 마켓 화면이 보일 때만
    if (!S.sel || document.hidden || !isActive()) return;
    if (Date.now() - S.lastBookAt > 900) loadBook();
    if (Date.now() - S.focusAt > 60000) sendFocus();
    if (Date.now() - S.lastChartAt > 2500) loadChart();
  }

  function bind() {
    Object.assign(S.opts, prefs.get("qta_chart", {}));
    const redraw = () => { prefs.set("qta_chart", S.opts); drawChart(); };
    [["optMa", "ma"], ["optEma", "ema"], ["optBb", "bb"], ["optVwap", "vwap"], ["optVol", "vol"], ["optLv", "lv"], ["optLog", "log"]].forEach(([id, k]) => {
      $(id).checked = !!S.opts[k];
      $(id).addEventListener("change", (e) => { S.opts[k] = e.target.checked; redraw(); });
    });
    [["chartType", "type"], ["oscSel", "osc"]].forEach(([id, k]) => {
      $(id).value = S.opts[k];
      $(id).addEventListener("change", (e) => { S.opts[k] = e.target.value; redraw(); });
    });
    $("drawBtn").addEventListener("click", () => setDrawing(!S.drawing));
    $("clearLines").addEventListener("click", () => { const all = prefs.get("qta_hlines", {}); delete all[S.sel]; prefs.set("qta_hlines", all); drawUserLines(); });
    $("fitBtn").addEventListener("click", fit);
    $("fullBtn").addEventListener("click", () => setFull(!$("chartCard").classList.contains("full")));
    $("lockBtn").addEventListener("click", () => setLocked(!S.locked));
    $("tfGroup").querySelectorAll("button[data-tf]").forEach((b) => b.addEventListener("click", () => { setTf(b.dataset.tf); loadChart(); }));
    $("symSearch").addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      const sym = e.target.value.trim().toUpperCase();
      if (!SYMBOL.test(sym)) return;
      e.target.value = ""; e.target.blur(); open(sym);
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { setDrawing(false); setFull(false); }
      if (!isActive() || (e.target && /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) || e.metaKey || e.ctrlKey || e.altKey) return;
      const n = parseInt(e.key, 10);
      if (n >= 1 && n <= 9 && S.tickers[n - 1]) open(S.tickers[n - 1].symbol);
    });
    window.matchMedia("(prefers-color-scheme: light)").addEventListener("change", applyColors);
    setLocked(S.locked); renderTickers(); renderBook(); renderMicro(); renderTa();
  }
  bind();
  return { setTickers, open, follow, show, tick, applyColors, selected: () => S.sel, styleOf: (s) => (S.tickers.find((t) => t.symbol === s) || {}).style,
    setNames: (n) => { S.names = n; renderHead(); }, quote: (quotes) => { if (quotes && quotes[S.sel]) { S.lastChartAt = 0; S.lastBookAt = 0; } } };
}
