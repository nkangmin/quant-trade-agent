"use strict";
/* 종목 번호 탭 · 캔들 차트(지표 포함) · 호가창 · 체결 · 차트분석 패널. 서버 문장은 textContent 로만 그린다. 주문 버튼은 만들지 않는다. */
(function () {
  const S = { api: null, manual: false, tickers: [], sel: null, tf: "d", fitted: null, chart: null, sub: null, series: {}, lines: [], hlines: [], data: null,
    book: null, lastChartAt: 0, focusAt: 0, newsAt: 0, names: {}, pane: "ta", drawing: false, bookBusy: false, chartBusy: false,
    opts: { type: "candle", ma: true, bb: false, vwap: false, vol: true, lv: true, log: false, osc: "none" } };

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.setAttribute("class", cls);
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); return n; }
  const $ = (id) => document.getElementById(id);
  const fx = (v, d = 2) => (v === null || v === undefined || Number.isNaN(Number(v)) ? "-" : Number(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }));
  const cssVar = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const dirc = (v) => (v > 0 ? "up" : v < 0 ? "down" : "flat");
  const store = {
    get(k, d) { try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : d; } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* 저장 불가는 무시 */ } },
  };

  const TF_KO = { m1: "1분봉", m5: "5분봉", m15: "15분봉", m30: "30분봉", h1: "60분봉", d: "일봉", w: "주봉", mo: "월봉" };
  const INTRADAY = ["m1", "m5", "m15", "m30", "h1"];
  const MA = [[5, "#ff9f0a"], [20, "#ffd60a"], [60, "#64d2ff"], [120, "#bf5af2"]];
  const STAGE_KO = { STAGE2_UP: "상승추세(2단계)", ABOVE_50: "50일선 위", BELOW_50: "50일선 아래", STAGE4_DOWN: "하락추세(4단계)" };
  const STRUCT_KO = { UPTREND: "고점·저점 상승", DOWNTREND: "고점·저점 하락", RANGE: "박스권" };
  const EDGE_KO = { VERIFIED: "과거 검증 통과", WEAK: "과거 검증 약함", UNPROVEN: "표본 부족(미검증)" };

  /* ---------- 지표 계산 ---------- */
  const line = (candles, values) => values.map((v, i) => (v === null ? null : { time: candles[i].time, value: v })).filter(Boolean);
  function sma(a, n) {
    let sum = 0;
    return a.map((v, i) => { sum += v; if (i >= n) sum -= a[i - n]; return i >= n - 1 ? sum / n : null; });
  }
  function ema(a, n) {
    const k = 2 / (n + 1); let e = null;
    return a.map((v) => { e = e === null ? v : v * k + e * (1 - k); return e; });
  }
  function bollinger(close, n = 20, k = 2) {
    const mid = sma(close, n);
    const dev = mid.map((m, i) => { if (m === null) return null; let s = 0; for (let j = i - n + 1; j <= i; j++) s += (close[j] - m) ** 2; return Math.sqrt(s / n) * k; });
    return { up: mid.map((m, i) => (m === null ? null : m + dev[i])), mid, lo: mid.map((m, i) => (m === null ? null : m - dev[i])) };
  }
  function vwap(candles, vol) {
    let day = null, pv = 0, v = 0;
    return candles.map((c, i) => {
      const d = typeof c.time === "number" ? Math.floor(c.time / 86400) : c.time;
      if (d !== day) { day = d; pv = 0; v = 0; }                 // 하루마다 새로 누적
      pv += ((c.high + c.low + c.close) / 3) * vol[i]; v += vol[i];
      return v > 0 ? pv / v : null;
    });
  }
  function rsi(close, n = 14) {
    let up = 0, dn = 0;
    return close.map((c, i) => {
      if (!i) return null;
      const d = c - close[i - 1], g = Math.max(d, 0), l = Math.max(-d, 0);
      if (i <= n) { up += g / n; dn += l / n; if (i < n) return null; } else { up = (up * (n - 1) + g) / n; dn = (dn * (n - 1) + l) / n; }
      return dn === 0 ? 100 : 100 - 100 / (1 + up / dn);
    });
  }
  function macd(close) {
    const f = ema(close, 12), s = ema(close, 26), m = close.map((_, i) => f[i] - s[i]), sig = ema(m, 9);
    return { macd: m, signal: sig, hist: m.map((v, i) => v - sig[i]) };
  }
  function stochastic(candles, n = 14) {
    const k = candles.map((c, i) => {
      if (i < n - 1) return null;
      const w = candles.slice(i - n + 1, i + 1), hi = Math.max(...w.map((x) => x.high)), lo = Math.min(...w.map((x) => x.low));
      return hi === lo ? 50 : ((c.close - lo) / (hi - lo)) * 100;
    });
    const smooth = (a) => a.map((v, i) => (v === null || i < 2 || a[i - 2] === null ? null : (a[i] + a[i - 1] + a[i - 2]) / 3));
    const slowK = smooth(k);
    return { k: slowK, d: smooth(slowK) };
  }

  /* ---------- 종목 탭 ---------- */
  const TAG_KO = { held: "보유 중", closed: "투자했던 종목(현재 미보유)" };
  function renderTickers() {
    const nav = clear($("tickerTabs"));
    S.tickers.forEach((t, i) => {
      const b = el("button", "tk " + t.tag);
      b.type = "button";
      b.setAttribute("role", "tab");
      b.setAttribute("aria-selected", String(t.symbol === S.sel));
      b.appendChild(el("span", "n", String(i + 1)));
      b.appendChild(el("span", "sy", t.symbol));
      if (t.style) b.appendChild(el("span", "style-tag " + (t.style === "스윙" ? "swing" : t.style === "장기투자" ? "long" : "day"), t.style));
      if (t.pnl_pct !== undefined) b.appendChild(el("span", "pc num " + dirc(t.pnl_pct), (t.pnl_pct > 0 ? "+" : "") + (t.pnl_pct * 100).toFixed(1) + "%"));
      else if (t.tag === "closed") b.appendChild(el("span", "pc", "청산"));
      b.title = TAG_KO[t.tag] || "";
      b.addEventListener("click", () => { S.manual = false; });
      b.addEventListener("click", () => select(t.symbol));
      nav.appendChild(b);
    });
    if (!S.tickers.length) nav.appendChild(el("span", "tk-empty", "아직 투자한 종목이 없습니다. 체결되면 여기에 종목 탭이 생깁니다."));
  }
  function setTickers(list) {
    S.tickers = list || [];
    const listed = S.tickers.find((t) => t.symbol === S.sel);
    if (S.tickers.length && (!S.sel || (!listed && !S.manual))) { select(S.tickers[0].symbol, true); return; }
    if (!S.tickers.length && S.sel && !S.manual) { S.sel = null; S.data = null; S.book = null; renderHead(); renderBook(); drawChart(); renderTa(); }
    renderTickers();
  }

  /* ---------- 차트 ---------- */
  function baseOptions() {
    return {
      autoSize: true,
      layout: { background: { type: "solid", color: "transparent" }, textColor: "#8d96a8", fontFamily: getComputedStyle(document.body).fontFamily, fontSize: 11, attributionLogo: false },
      grid: { vertLines: { color: "rgba(255,255,255,.04)" }, horzLines: { color: "rgba(255,255,255,.05)" } },
      rightPriceScale: { borderColor: "rgba(255,255,255,.08)", minimumWidth: 64 },
      timeScale: { borderColor: "rgba(255,255,255,.08)", timeVisible: true, secondsVisible: false },
      crosshair: { mode: 0 },
    };
  }
  function ensureChart() {
    if (S.chart || typeof LightweightCharts === "undefined") return !!S.chart;
    S.chart = LightweightCharts.createChart($("chart"), baseOptions());
    const hidden = { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false };
    S.series.candle = S.chart.addCandlestickSeries({});
    S.series.line = S.chart.addLineSeries({ color: "#0a84ff", lineWidth: 2 });
    S.series.area = S.chart.addAreaSeries({ lineColor: "#0a84ff", topColor: "rgba(10,132,255,.35)", bottomColor: "rgba(10,132,255,0)" });
    S.series.vol = S.chart.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "vol", lastValueVisible: false, priceLineVisible: false });
    S.chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    S.series.ma = MA.map(([, color]) => S.chart.addLineSeries({ color, lineWidth: 1, ...hidden }));
    S.series.bb = [0, 1, 2].map((i) => S.chart.addLineSeries({ color: i === 1 ? "rgba(142,142,147,.6)" : "rgba(94,92,230,.8)", lineWidth: 1, ...hidden }));
    S.series.vwap = S.chart.addLineSeries({ color: "#ff375f", lineWidth: 1, lineStyle: 1, ...hidden });
    S.chart.subscribeCrosshairMove((p) => renderLegend(p && p.time !== undefined ? p.time : null));
    S.chart.subscribeClick((p) => {
      if (!S.drawing || !p.point || !S.sel) return;
      const price = mainSeries().coordinateToPrice(p.point.y);
      if (price === null) return;
      const all = store.get("swarm_hlines", {});
      all[S.sel] = [...(all[S.sel] || []), Math.round(price * 100) / 100].slice(-20);
      store.set("swarm_hlines", all);
      setDrawing(false); drawUserLines();
    });
    S.chart.timeScale().subscribeVisibleLogicalRangeChange((r) => { if (r && S.sub) S.sub.chart.timeScale().setVisibleLogicalRange(r); });
    applyColors();
    return true;
  }
  const mainSeries = () => S.series[S.opts.type];
  function applyColors() {
    if (!S.chart) return;
    const up = cssVar("--up"), dn = cssVar("--down");
    S.series.candle.applyOptions({ upColor: up, downColor: dn, borderUpColor: up, borderDownColor: dn, wickUpColor: up, wickDownColor: dn });
    if (S.data) drawChart();
  }

  function ensureSub() {
    const host = $("subchart");
    if (S.sub && S.sub.kind === S.opts.osc) return;
    if (S.sub) { S.sub.chart.remove(); S.sub = null; }
    host.hidden = S.opts.osc === "none";
    if (S.opts.osc === "none" || typeof LightweightCharts === "undefined") return;
    const chart = LightweightCharts.createChart(host, { ...baseOptions(), handleScroll: false, handleScale: false });
    chart.timeScale().applyOptions({ visible: false });
    const opt = { lineWidth: 1, priceLineVisible: false };
    const s = S.opts.osc === "macd"
      ? [chart.addHistogramSeries({ priceLineVisible: false, lastValueVisible: false }), chart.addLineSeries({ ...opt, color: "#0a84ff" }), chart.addLineSeries({ ...opt, color: "#ff9f0a" })]
      : [chart.addLineSeries({ ...opt, color: "#0a84ff" }), chart.addLineSeries({ ...opt, color: "#ff9f0a" })];
    if (S.opts.osc !== "macd") (S.opts.osc === "rsi" ? [70, 30] : [80, 20]).forEach((p) => s[0].createPriceLine({ price: p, color: "rgba(142,142,147,.5)", lineWidth: 1, lineStyle: 2, axisLabelVisible: false }));
    S.sub = { chart, s, kind: S.opts.osc };
  }
  // 보조 차트는 값이 없는 앞부분도 빈 점으로 채워야 위 차트와 봉 위치가 맞는다
  const aligned = (candles, values) => values.map((v, i) => (v === null ? { time: candles[i].time } : { time: candles[i].time, value: v }));
  function drawSub() {
    ensureSub();
    if (!S.sub || !S.data) return;
    const c = S.data.candles, close = c.map((x) => x.close);
    if (S.sub.kind === "rsi") { S.sub.s[0].setData(aligned(c, rsi(close))); S.sub.s[1].setData([]); }
    else if (S.sub.kind === "macd") {
      const m = macd(close), up = cssVar("--up"), dn = cssVar("--down");
      S.sub.s[0].setData(c.map((x, i) => ({ time: x.time, value: m.hist[i], color: (m.hist[i] >= 0 ? up : dn) + "99" })));
      S.sub.s[1].setData(aligned(c, m.macd)); S.sub.s[2].setData(aligned(c, m.signal));
    } else { const st = stochastic(c); S.sub.s[0].setData(aligned(c, st.k)); S.sub.s[1].setData(aligned(c, st.d)); }
    const r = S.chart.timeScale().getVisibleLogicalRange();
    if (r) S.sub.chart.timeScale().setVisibleLogicalRange(r);
  }

  function drawUserLines() {
    if (!S.chart) return;
    S.hlines.forEach(([series, l]) => series.removePriceLine(l)); S.hlines = [];
    const series = mainSeries();
    (store.get("swarm_hlines", {})[S.sel] || []).forEach((price) => S.hlines.push([series, series.createPriceLine({ price, color: "#ffffff", lineWidth: 1, lineStyle: 3, axisLabelVisible: true, title: "내 선" })]));
  }
  function setDrawing(on) {
    S.drawing = on;
    $("drawBtn").setAttribute("aria-pressed", String(on));
    $("chart").classList.toggle("drawing", on);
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
    const up = cssVar("--up"), dn = cssVar("--down");
    S.series.vol.setData(S.opts.vol ? candles.map((c, i) => ({ time: c.time, value: vol[i], color: (c.close >= c.open ? up : dn) + "55" })) : []);
    S.series.ma.forEach((s, i) => s.setData(S.opts.ma ? line(candles, sma(close, MA[i][0])) : []));
    const bb = S.opts.bb ? bollinger(close) : null;
    S.series.bb.forEach((s, i) => s.setData(bb ? line(candles, [bb.up, bb.mid, bb.lo][i]) : []));
    S.series.vwap.setData(S.opts.vwap && INTRADAY.includes(S.tf) ? line(candles, vwap(candles, vol)) : []);
    S.chart.priceScale("right").applyOptions({ mode: S.opts.log ? 1 : 0, scaleMargins: { top: 0.06, bottom: S.opts.vol ? 0.22 : 0.06 } });
    if (!candles.length) {
      drawSub(); drawUserLines(); renderLegend(null);
      const ph = el("div", "ph", S.sel ? "이 종목의 차트 데이터를 아직 받는 중입니다.\n계속 비어 있으면 위의 '데이터 새로고침' 버튼을 누르세요." : "아직 투자한 종목이 없습니다.\n오른쪽 위 '종목 조회' 칸에 종목코드를 넣으면 차트를 볼 수 있습니다.");
      ph.style.whiteSpace = "pre-line"; host.appendChild(ph);
      return;
    }
    const series = mainSeries();
    if (S.opts.lv) {
      const col = { avg: "#ffffff", stop: "#ff9f0a", target: "#30d158", support: "#5e9cff", resistance: "#bf5af2" };
      d.lines.forEach((l) => S.lines.push([series, series.createPriceLine({ price: l.price, color: col[l.kind] || "#888", lineWidth: 1, lineStyle: l.kind === "support" || l.kind === "resistance" ? 2 : 0, axisLabelVisible: true, title: l.label })]));
    }
    Object.values({ c: S.series.candle, l: S.series.line, a: S.series.area }).forEach((s) => s.setMarkers([]));
    series.setMarkers((d.markers || []).filter((m) => m.time).map((m) => ({ time: m.time, position: m.side === "SELL" ? "aboveBar" : "belowBar", shape: m.side === "SELL" ? "arrowDown" : "arrowUp", color: m.side === "SELL" ? dn : up, text: (m.side === "SELL" ? "매도 " : "매수 ") + fx(m.price) })));
    drawUserLines();
    const key = `${d.symbol}|${d.tf}|${d.source}`;
    if (S.fitted !== key) { S.fitted = key; fit(); }   // 갱신 때마다 확대·이동이 풀리지 않게, 종목·봉 단위가 바뀔 때만 맞춘다
    drawSub(); renderLegend(null);
  }
  function fit() {
    if (!S.chart || !S.data) return;
    const n = S.data.candles.length;
    if (n > 200) S.chart.timeScale().setVisibleLogicalRange({ from: n - 160, to: n + 4 });
    else S.chart.timeScale().fitContent();
  }

  function renderLegend(time) {
    const box = clear($("legend")), d = S.data;
    if (!d || !d.candles.length) return;
    let i = time === null ? d.candles.length - 1 : d.candles.findIndex((c) => JSON.stringify(c.time) === JSON.stringify(time) || (typeof time === "object" && c.time === `${time.year}-${String(time.month).padStart(2, "0")}-${String(time.day).padStart(2, "0")}`));
    if (i < 0) i = d.candles.length - 1;
    const c = d.candles[i], prev = i ? d.candles[i - 1].close : c.open, ch = prev ? c.close / prev - 1 : 0;
    const when = typeof c.time === "number" ? new Date(c.time * 1000).toISOString().slice(5, 16).replace("T", " ") : c.time;
    [when, `시 ${fx(c.open)}`, `고 ${fx(c.high)}`, `저 ${fx(c.low)}`, `종 ${fx(c.close)}`].forEach((t) => box.appendChild(el("span", "num", t)));
    box.appendChild(el("span", "num " + dirc(ch), `${ch > 0 ? "+" : ""}${(ch * 100).toFixed(2)}%`));
    box.appendChild(el("span", "num", `거래량 ${fx((d.volume[i] || {}).value, 0)}`));
    if (S.opts.ma) { const close = d.candles.map((x) => x.close); MA.forEach(([n]) => { const v = sma(close, n)[i]; if (v !== null) box.appendChild(el("span", "num ma" + n, `MA${n} ${fx(v)}`)); }); }
  }

  async function loadChart() {
    if (!S.sel || S.chartBusy) return;
    S.chartBusy = true;
    const sym = S.sel, tf = S.tf;
    try {
      const d = await S.api.get(`/api/chart?symbol=${encodeURIComponent(sym)}&tf=${tf}&view=${S.api.view()}`);
      if (!d || sym !== S.sel || tf !== S.tf) return;
      S.lastChartAt = Date.now();
      const sig = JSON.stringify([d.symbol, d.tf, d.asof, d.candles.length, d.candles[d.candles.length - 1], d.lines, d.markers, d.quote]);
      if (sig === S.sig) return;                 // 바뀐 것이 없으면 다시 그리지 않는다
      S.sig = sig; S.data = d;
      drawChart(); renderHead(); renderTa(); renderBook();
    } finally { S.chartBusy = false; if (sym !== S.sel || tf !== S.tf) loadChart(); }
  }
  function renderHead() {
    const d = S.data;
    $("symName").textContent = S.sel || "-";
    $("symFull").textContent = S.names[S.sel] || "";
    const px = $("symPx"); clear(px);
    const q = (S.book && S.book.quote) || (d && d.quote);
    if (q || (d && d.candles.length)) {
      const c = d ? d.candles : [], last = q ? q.last : c[c.length - 1].close;
      const prev = q && q.prev_close ? q.prev_close : c.length > 1 ? c[c.length - 2].close : last, ch = last / prev - 1;
      px.appendChild(document.createTextNode(fx(last)));
      px.appendChild(el("span", "num " + dirc(ch), `  ${ch > 0 ? "▲" : ch < 0 ? "▼" : ""} ${(Math.abs(ch) * 100).toFixed(2)}%`));
    }
    $("chartSrc").textContent = d && d.candles.length ? `${d.source || ""} · ${TF_KO[S.tf]} · 수집 ${(d.asof || "").slice(0, 19).replace("T", " ")}${INTRADAY.includes(S.tf) ? " · 시각은 한국시간" : ""}` : "";
  }

  /* ---------- 호가창 · 체결 ---------- */
  function renderBook() {
    const bookEl = $("book");
    const keep = {};   // 갱신 때 스크롤 위치 유지
    bookEl.querySelectorAll("[data-sc]").forEach((n) => { keep[n.dataset.sc] = { top: n.scrollTop, end: n.scrollHeight - n.scrollTop - n.clientHeight < 4 }; });
    const root = clear(bookEl), b = S.book;
    const h = el("h3"); h.appendChild(el("span", null, "호가")); h.appendChild(el("span", "num", b && b.spread != null ? `스프레드 ${fx(b.spread)}` : "")); root.appendChild(h);
    if (!b || (!b.asks.length && !b.bids.length)) {
      root.appendChild(el("p", "none", (b && b.note) || "호가를 받는 중입니다.")); return;
    }
    const max = Math.max(1, ...b.asks.map((x) => x.volume), ...b.bids.map((x) => x.volume));
    const row = (x, cls) => {
      const r = el("div", "bk " + cls);
      const bar = el("i", "lv"); bar.style.width = Math.max(2, (x.volume / max) * 100) + "%"; r.appendChild(bar);
      r.appendChild(el("span", "p num", fx(x.price))); r.appendChild(el("span", "v num", fx(x.volume, 0)));
      return r;
    };
    const asks = el("div", "asks"); asks.tabIndex = 0; asks.dataset.sc = "asks"; asks.setAttribute("role", "region"); asks.setAttribute("aria-label", "매도 호가 잔량 (스크롤 가능)"); b.asks.slice(0, 10).reverse().forEach((x) => asks.appendChild(row(x, "ask")));
    if (b.estimated && b.note) root.appendChild(el("p", "none", `${b.note}${b.ts ? " · 기준 " + String(b.ts).slice(0, 19).replace("T", " ") + " KST" : ""}`));
    root.appendChild(asks);
    const mid = el("div", "mid num"); mid.appendChild(el("span", null, "현재가"));
    const q = b.quote || (S.data && S.data.quote);
    mid.appendChild(el("span", null, q ? fx(q.last) : "-")); root.appendChild(mid);
    const bids = el("div", "bids"); bids.tabIndex = 0; bids.dataset.sc = "bids"; bids.setAttribute("role", "region"); bids.setAttribute("aria-label", "매수 호가 잔량 (스크롤 가능)"); b.bids.slice(0, 10).forEach((x) => bids.appendChild(row(x, "bid"))); root.appendChild(bids);
    const sa = b.asks.reduce((s, x) => s + x.volume, 0), sb = b.bids.reduce((s, x) => s + x.volume, 0);
    if (sa + sb > 0) root.appendChild(el("p", "imb num", `매수 잔량 ${(sb / (sa + sb) * 100).toFixed(0)}% · 매도 잔량 ${(sa / (sa + sb) * 100).toFixed(0)}%`));
    const th = el("h3", "tape-h"); th.appendChild(el("span", null, "체결")); th.appendChild(el("span", null, "한국시간")); root.appendChild(th);
    const tape = el("div", "tape"); tape.tabIndex = 0; tape.dataset.sc = "tape"; tape.setAttribute("role", "region"); tape.setAttribute("aria-label", "체결 내역 (스크롤 가능)");
    (b.trades || []).forEach((t, i, all) => {
      const older = all[i + 1], r = el("div", "tr num");
      r.appendChild(el("span", null, String(t.ts).slice(11, 19)));
      r.appendChild(el("span", older ? dirc(t.price - older.price) : "flat", fx(t.price)));
      r.appendChild(el("span", "v", fx(t.volume, 0)));
      tape.appendChild(r);
    });
    if (!tape.firstChild) tape.appendChild(el("p", "none", "체결 내역이 없습니다."));
    root.appendChild(tape);
    const restore = (n, atEndDefault) => { const k = keep[n.dataset.sc]; n.scrollTop = k ? (k.end && atEndDefault ? n.scrollHeight : k.top) : (atEndDefault ? n.scrollHeight : 0); };
    restore(asks, true); restore(bids, false); restore(tape, false);
  }
  async function loadBook() {
    if (!S.sel || S.bookBusy) return;
    S.bookBusy = true;
    const sym = S.sel;
    try {
      const b = await S.api.get(`/api/book?symbol=${encodeURIComponent(sym)}`);
      if (!b || sym !== S.sel) return;
      const sig = JSON.stringify(b);
      if (sig === S.bookSig) return;
      const top = ($("book").querySelector(".tape") || {}).scrollTop || 0;
      S.bookSig = sig; S.book = b; renderBook(); renderHead();
      const tape = $("book").querySelector(".tape"); if (tape) tape.scrollTop = top;
    } finally { S.bookBusy = false; }
  }

  /* ---------- 차트분석 패널 ---------- */
  function renderTa() {
    if (S.pane !== "ta") return;
    const body = clear($("paneBody")), ta = S.data && S.data.ta;
    if (!ta || ta.error) { body.appendChild(el("p", "empty-hint", ta && ta.error ? `분석 불가: ${ta.error}` : "이 종목의 차트분석이 아직 없습니다. market_feed.py 가 일봉을 받아 오면 자동으로 만들어집니다.")); return; }
    const g = el("div", "ta-grid ta");
    const c1 = el("div", "score");
    c1.appendChild(el("p", "eyebrow", "종합 점수 (-100 ~ 100)"));
    c1.appendChild(el("p", "big num " + dirc(ta.score), (ta.score > 0 ? "+" : "") + ta.score));
    const bar = el("div", "bar2"); const mark = el("i"); mark.style.left = `calc(${(ta.score + 100) / 2}% - 1px)`; bar.appendChild(mark); c1.appendChild(bar);
    c1.appendChild(el("p", "eyebrow", `${STAGE_KO[ta.trend.stage] || ta.trend.stage}`));
    c1.appendChild(el("p", "eyebrow", `${STRUCT_KO[ta.structure.state] || ""}${ta.structure.bos === "BOS_UP" ? " · 직전 고점 돌파" : ta.structure.bos === "BOS_DOWN" ? " · 직전 저점 이탈" : ""}`));
    g.appendChild(c1);
    const c2 = el("div");
    c2.appendChild(el("h4", null, "지표"));
    const kv = (k, v) => { const r = el("div", "kv"); r.appendChild(el("span", null, k)); r.appendChild(el("span", "num", v)); c2.appendChild(r); };
    kv("RSI(14)", fx(ta.momentum.rsi, 1)); kv("ADX 추세강도", fx(ta.trend.adx, 1)); kv("거래량(20일 평균 대비)", ta.volume.rvol == null ? "-" : fx(ta.volume.rvol, 2) + "배");
    kv("ATR(변동폭)", `${fx(ta.volatility.atr)} (${fx(ta.volatility.atr_pct, 1)}%)`);
    if (ta.rs) kv("QQQ 대비 20일", (ta.rs.vs20 > 0 ? "+" : "") + fx(ta.rs.vs20, 1) + "%p");
    if (ta.intraday) kv("5분봉 편향", { UP: "상승", DOWN: "하락", FLAT: "중립" }[ta.intraday.bias] + ` · VWAP ${fx(ta.intraday.vwap)}`);
    if (ta.volatility.squeeze) kv("볼린저 폭", "수축(큰 움직임 임박 가능)");
    c2.appendChild(el("h4", null, "패턴")).style.marginTop = "8px";
    const pw = el("div"); (ta.patterns.length ? ta.patterns : [{ name: "뚜렷한 패턴 없음", dir: 0 }]).forEach((p) => pw.appendChild(el("span", "badge " + (p.dir > 0 ? "bull" : p.dir < 0 ? "bear" : ""), p.name))); c2.appendChild(pw);
    g.appendChild(c2);
    const c3 = el("div");
    c3.appendChild(el("h4", null, "진입 후보 (규칙 기반, 과거 성적 포함)"));
    if (!ta.setups.length) c3.appendChild(el("p", "empty-hint", "지금 조건을 만족하는 진입 셋업이 없습니다. 기다리는 것도 포지션입니다."));
    ta.setups.slice(0, 3).forEach((s) => {
      const b = el("div", "setup"), h = el("div", "hd"); h.appendChild(el("span", null, s.ko)); h.appendChild(el("span", "num", `신뢰도 ${s.confidence}`)); b.appendChild(h);
      const r = el("div", "px4 num"); [`진입 ${fx(s.entry)}`, `손절 ${fx(s.stop)} (-${fx(s.stop_pct, 1)}%)`, `목표 ${fx(s.target)}`, `손익비 ${fx(s.rr, 1)}`].forEach((t) => r.appendChild(el("span", null, t))); b.appendChild(r);
      const e = s.edge, cls = e.verdict === "VERIFIED" ? "v" : e.verdict === "WEAK" ? "w" : "u";
      b.appendChild(el("p", "verdict " + cls, `${EDGE_KO[e.verdict]}${e.n ? ` · ${e.n}회, 승률 ${(e.win * 100).toFixed(0)}%, 평균 ${e.avg_r > 0 ? "+" : ""}${e.avg_r}R` : ""}${s.note ? " · " + s.note : ""}`));
      c3.appendChild(b);
    });
    g.appendChild(c3);
    body.appendChild(g);
  }

  /* ---------- 하단 패널 전환 ---------- */
  function setPane(p) {
    S.pane = p;
    [["ta", "paneTa"], ["news", "paneNews"], ["orders", "paneOrders"], ["journal", "paneJournal"], ["perf", "panePerf"], ["fut", "paneFut"], ["sys", "paneSys"]].forEach(([k, id]) => $(id).setAttribute("aria-selected", String(k === p)));
    clear($("paneBody"));
    if (p === "ta") renderTa(); else if (S.onPane) { S.newsAt = Date.now(); S.onPane(p); }
  }

  /* ---------- 선택 ---------- */
  function select(sym, silent) {
    S.sel = sym; S.data = null; S.book = null; S.sig = null; S.bookSig = null;
    renderTickers(); renderHead(); renderBook(); drawChart(); renderTa();
    loadChart(); loadBook(); sendFocus();
    if (!silent && S.pane === "news" && S.onPane) S.onPane("news");
  }
  function sendFocus() { S.focusAt = Date.now(); S.api.post("/api/focus", { symbol: S.sel, view: S.api.view() }); }

  function bindTools() {
    const saved = store.get("swarm_chart", null);
    if (saved) Object.assign(S.opts, saved);
    const redraw = () => { store.set("swarm_chart", S.opts); S.fittedKeep = true; drawChart(); };
    [["optMa", "ma"], ["optBb", "bb"], ["optVwap", "vwap"], ["optVol", "vol"], ["optLv", "lv"], ["optLog", "log"]].forEach(([id, k]) => {
      $(id).checked = !!S.opts[k];
      $(id).addEventListener("change", (e) => { S.opts[k] = e.target.checked; redraw(); });
    });
    [["chartType", "type"], ["oscSel", "osc"]].forEach(([id, k]) => {
      $(id).value = S.opts[k];
      $(id).addEventListener("change", (e) => { S.opts[k] = e.target.value; redraw(); });
    });
    $("drawBtn").addEventListener("click", () => setDrawing(!S.drawing));
    $("clearLines").addEventListener("click", () => { const all = store.get("swarm_hlines", {}); delete all[S.sel]; store.set("swarm_hlines", all); drawUserLines(); });
    $("fitBtn").addEventListener("click", fit);
    $("fullBtn").addEventListener("click", () => { const card = $("chartCard"); card.classList.toggle("full"); $("fullBtn").textContent = card.classList.contains("full") ? "닫기" : "크게"; });
    const tfButtons = $("tfGroup").querySelectorAll("button[data-tf]");
    tfButtons.forEach((btn) => btn.addEventListener("click", () => {
      S.tf = btn.dataset.tf; S.sig = null;
      tfButtons.forEach((x) => x.setAttribute("aria-pressed", String(x === btn)));
      loadChart();
    }));
  }

  function init(api, opts) {
    S.api = api; S.names = opts.names || {}; S.onPane = opts.onPane;
    if (S.bound) return;
    S.bound = true;
    bindTools();
    $("symSearch").addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      const sym = e.target.value.trim().toUpperCase();
      if (!/^[A-Z][A-Z0-9.\-]{0,5}$/.test(sym)) return;
      S.manual = true; e.target.value = ""; e.target.blur(); select(sym);
    });
    [["paneTa", "ta"], ["paneNews", "news"], ["paneOrders", "orders"], ["paneJournal", "journal"], ["panePerf", "perf"], ["paneFut", "fut"], ["paneSys", "sys"]].forEach(([id, p]) => $(id).addEventListener("click", () => setPane(p)));
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { setDrawing(false); $("chartCard").classList.remove("full"); $("fullBtn").textContent = "크게"; }
      if (e.target && /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) || e.metaKey || e.ctrlKey || e.altKey) return;
      const n = parseInt(e.key, 10);
      if (n >= 1 && n <= 9 && S.tickers[n - 1]) select(S.tickers[n - 1].symbol);
    });
    renderBook();
  }
  function tick() {                       // 1초마다
    if (!S.sel || document.hidden) return;
    loadBook();
    if (Date.now() - S.focusAt > 60000) sendFocus();
    if (Date.now() - S.lastChartAt > 2500) loadChart();
    if (["news", "journal", "perf", "fut", "sys"].includes(S.pane) && S.onPane && Date.now() - S.newsAt > 10000) { S.newsAt = Date.now(); S.onPane(S.pane); }
  }

  function follow(sym) {                    // 과거 재생: 그 종목의 5분 차트로 한 번 맞춘다 (이후엔 자유롭게 바꿀 수 있다)
    if (!sym || S.followed === sym) return;
    S.followed = sym; S.manual = true; S.tf = "m5";
    $("tfGroup").querySelectorAll("button[data-tf]").forEach((x) => x.setAttribute("aria-pressed", String(x.dataset.tf === "m5")));
    select(sym, true);
  }

  window.Trading = { init, follow, setTickers, select, tick, applyColors, setNames: (n) => { S.names = n; renderHead(); }, selected: () => S.sel, pane: () => S.pane, setPane };
})();
