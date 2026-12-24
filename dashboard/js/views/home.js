/* 홈(시장) 화면: 장 상태 · 지수 카드 · 일정 · 실시간 순위 · 선택 종목 패널 · 하단 지수 띠. 조회 전용(주문 없음). */
import { $, el, add, clear, button, changed, muted } from "../ui.js";

const WARN_KO = { VI_STATIC: "정적 VI", VI_DYNAMIC: "동적 VI", INVESTMENT_WARNING: "투자경고", INVESTMENT_RISK: "투자위험", OVERHEATED: "단기과열", LIQUIDATION_TRADING: "정리매매", STOCK_WARRANTS: "신주인수권" };
const FLOW_KO = { individual: "개인", foreigner: "외국인", institution: "기관", otherCorporation: "기타법인" };
const US_CHART = /^[A-Z][A-Z0-9.\-]{0,5}$/;      // 상세 차트·뉴스는 미국 종목만

const n = (v) => (v === null || v === undefined || v === "" || !isFinite(Number(v)) ? null : Number(v));
const comma = (v, d = 0) => (n(v) === null ? "-" : n(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }));
const won = (v) => (n(v) === null ? "-" : comma(v) + "원");
function bigWon(v) {
  const x = n(v);
  if (x === null) return "-";
  const a = Math.abs(x), s = x < 0 ? "-" : "";
  if (a >= 1e12) return s + comma(a / 1e12, 1) + "조원";
  if (a >= 1e8) return s + comma(a / 1e8) + "억원";
  return s + comma(a / 1e4) + "만원";
}
const rate = (v) => (n(v) === null ? "-" : (n(v) > 0 ? "+" : "") + (n(v) * 100).toFixed(2) + "%");
const tone = (v) => (n(v) > 0 ? "up" : n(v) < 0 ? "down" : "flat");
const hm = (s) => (s ? String(s).slice(11, 16) : "");

export
function createHome({ api, openSymbol, isActive }) {
  const state = { country: "all", kind: "tamount", duration: "realtime", tab: "chart", sym: null, data: null, stock: null, sector: null };
  let ticks = 0, bound = false, loading = false, chart = null, series = null, chartSig = "";
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const favs = () => { try { return JSON.parse(localStorage.getItem("qta_fav") || "[]"); } catch (e) { return []; } };
  function toggleFav(sym) {
    const set = new Set(favs());
    set.has(sym) ? set.delete(sym) : set.add(sym);
    localStorage.setItem("qta_fav", JSON.stringify([...set]));
    paintList(true);
  }

  /* ---------- 장 상태 ---------- */
  function session(cal, now) {
    if (!cal) return null;
    const names = { dayMarket: "데이마켓", preMarket: "프리마켓", regularMarket: "정규장", afterMarket: "애프터마켓" };
    const days = [cal.previousBusinessDay, cal.today, cal.nextBusinessDay].filter(Boolean);
    for (const day of days) {
      const box = day.integrated || day;
      for (const key of Object.keys(names)) {
        const s = box[key];
        if (s && now >= Date.parse(s.startTime) && now < Date.parse(s.endTime)) return { open: true, text: `${names[key]} 열림 · ${hm(s.endTime)} 마감` };
      }
    }
    for (const day of [cal.today, cal.nextBusinessDay].filter(Boolean)) {
      const s = (day.integrated || day).regularMarket;
      if (s && Date.parse(s.startTime) > now) return { open: false, text: `장 시작 전 · ${String(day.date).slice(5).replace("-", "/")} ${hm(s.startTime)} 정규장` };
    }
    return { open: false, text: "장 마감" };
  }
  function paintStatus(d) {
    const box = clear($("mktStatus")), now = Date.now();
    [["KR", "국내"], ["US", "해외"]].forEach(([c, label]) => {
      const s = session((d.calendar || {})[c], now);
      add(box, add(el("span", "mk"), el("i", "mdot" + (s && s.open ? " on" : "")), el("b", null, label), el("span", null, s ? s.text : "-")));
    });
    const stale = d.asof ? now / 1000 - d.asof > 60 : true;
    const errs = Object.values(d.errors || {}).map((e) => e.message);
    $("homeNote").textContent = stale ? "시세 수집기가 갱신되지 않고 있습니다(scripts/toss_home.py)" : errs.length ? `일부 자료 수신 실패: ${errs.join(", ")}` : "";
  }

  /* ---------- 지수 카드 ---------- */
  function spark(c, w, h) {
    const NS = "http://www.w3.org/2000/svg", svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", `0 0 ${w} ${h}`); svg.setAttribute("preserveAspectRatio", "none"); svg.setAttribute("class", "spark " + tone(c.change));
    const v = (c.series || []).filter((x) => n(x) !== null);
    if (v.length < 2) return svg;
    const all = n(c.prev) === null ? v : [...v, c.prev];
    const lo = Math.min(...all), span = Math.max(...all) - lo || 1, y = (x) => (h - 2 - ((x - lo) / span) * (h - 4)).toFixed(1);
    if (n(c.prev) !== null) {
      const base = document.createElementNS(NS, "line");
      Object.entries({ x1: 0, x2: w, y1: y(c.prev), y2: y(c.prev), class: "base" }).forEach(([k, val]) => base.setAttribute(k, val));
      svg.appendChild(base);
    }
    const line = document.createElementNS(NS, "polyline");
    line.setAttribute("points", v.map((x, i) => `${((i / (v.length - 1)) * w).toFixed(1)},${y(x)}`).join(" "));
    svg.appendChild(line);
    return svg;
  }
  const value = (c) => (n(c.last) === null ? "-" : comma(c.last, c.unit === "%" ? 3 : 2) + (c.unit || ""));
  const delta = (c) => (n(c.change) === null ? "-" : `${c.change > 0 ? "+" : ""}${comma(c.change, c.unit === "%" ? 3 : 2)} (${rate(c.rate)})`);
  function paintCards(d) {
    const box = $("idxCards");
    if (!changed(box, d.cards)) return;
    clear(box);
    (d.cards || []).forEach((c, i) => {
      const card = add(el("article", "icard" + (i === 0 ? " big" : "")), el("h3", null, c.label),
        el("b", "ival num", value(c)), el("span", "idelta num " + tone(c.change), delta(c)), spark(c, i === 0 ? 300 : 120, i === 0 ? 90 : 36));
      if (i === 0 && n(c.high) !== null) add(card, el("p", "irange num", `${c.days > 200 ? "52주" : (c.days || 0) + "일"} 최고 ${comma(c.high, 2)} · 최저 ${comma(c.low, 2)}`));
      add(card, el("small", "src", c.source));
      box.appendChild(card);
    });
    const bar = clear($("tickerBar"));
    (d.cards || []).forEach((c) => add(bar, add(el("span", "tk"), el("span", "tk-n", c.label), el("b", "num", value(c)), el("span", "num " + tone(c.change), rate(c.rate)))));
  }
  function paintSchedule(d) {
    const box = $("schedList");
    if (!changed(box, d.schedule)) return;
    clear(box);
    if (!(d.schedule || []).length) box.appendChild(el("li", "muted", "예정된 일정 자료가 없습니다"));
    (d.schedule || []).forEach((x) => add(box, add(el("li"), el("span", "sdate num", String(x.date).slice(5).replace("-", "/")), el("span", null, x.text))));
  }

  /* ---------- 표 ---------- */
  function logo(row) {
    const kr = /^\d/.test(row.symbol);
    const x = n(row.leverage), lev = x !== null && Math.abs(x) > 1 || x < 0;      // 레버리지·인버스는 배수를 적는다
    return add(el("span", lev ? "logo lev" : "logo h" + ([...row.symbol].reduce((s, c) => s + c.charCodeAt(0), 0) % 6)),
      el("span", null, lev ? `${x < 0 ? "인버스 " : ""}${Math.abs(x)}x` : (kr ? row.name : row.symbol).slice(0, kr ? 1 : 2)), el("i", "flag " + (kr ? "kr" : "us")));
  }
  function select(sym) {
    if (state.sym === sym) return;
    state.sym = sym; state.stock = null; chartSig = "";
    if (series) { series.candle.setData([]); series.vol.setData([]); }
    paintList(true); paintPanel(); loadStock(); loadNews(sym);
  }
  function stockCell(row) {
    const b = button("sname", null, () => select(row.symbol));
    add(b, logo(row), el("span", "sname-t", row.name));
    (row.warnings || []).forEach((w) => b.appendChild(el("em", "warn-tag", WARN_KO[w] || w)));
    return b;
  }
  function rankTable(rows, amountHead, cells) {
    const t = el("table", "rank"), head = el("tr"), body = el("tbody");
    ["순위", "종목", "현재가", "등락률", amountHead, "시가총액"].forEach((x, i) => head.appendChild(el("th", i > 1 ? "r" : null, x)));
    add(t, add(el("thead"), head), body);
    const fav = new Set(favs());
    rows.forEach((row) => {
      const tr = el("tr", row.symbol === state.sym ? "sel" : null);
      const heart = button("heart" + (fav.has(row.symbol) ? " on" : ""), fav.has(row.symbol) ? "♥" : "♡", (e) => { if (e && e.stopPropagation) e.stopPropagation(); toggleFav(row.symbol); });
      heart.setAttribute("aria-label", `${row.name} 관심 표시`);
      const c = cells(row);
      add(tr, add(el("td", "rk"), heart, el("span", "num", String(row.rank))), add(el("td", "nm"), stockCell(row)),
        el("td", "r num", c.price), add(el("td", "r"), el("span", "chg num " + tone(c.rate), rate(c.rate))), el("td", "r num amt", c.amount), el("td", "r num cap", c.cap));
      tr.addEventListener("click", () => select(row.symbol));
      body.appendChild(tr);
    });
    return add(el("div", "tw"), t);
  }
  function paintChartTab(box, d) {
    const r = d.ranking || {}, byVolume = state.kind === "volume" || state.kind === "tvolume";
    if (!(r.rows || []).length) { box.appendChild(muted("순위 자료를 아직 받지 못했습니다")); return; }
    box.appendChild(rankTable(r.rows, byVolume ? "거래량" : "거래대금", (x) => ({ price: won(x.price_krw), rate: x.rate, amount: byVolume ? comma(x.volume) + "주" : bigWon(x.amount_krw), cap: bigWon(x.cap_krw) })));
  }
  function sectorRows(d) {
    const countries = state.country === "all" ? ["KR", "US"] : [state.country.toUpperCase()];
    return countries.flatMap((c) => ((d.sectors || {})[`${c}|TOP_GAINERS`] || []).slice(0, 10).map((s) => ({ ...s, c })));
  }
  function paintSectorTab(box, d) {
    const rows = sectorRows(d);
    if (!rows.length) { box.appendChild(muted("산업 자료를 아직 받지 못했습니다")); return; }
    const list = el("div", "sectors");
    rows.forEach((s) => {
      const key = `${s.c}|${s.sectorId}`;
      const b = button("sector" + (state.sector === key ? " sel" : ""), null, () => { state.sector = state.sector === key ? null : key; paintList(true); });
      b.setAttribute("aria-expanded", String(state.sector === key));
      add(b, el("span", "flag " + s.c.toLowerCase()), el("b", null, s.name), el("span", "chg num " + tone(s.changeRate), rate(s.changeRate)), el("span", "num muted", bigWon(s.tradingAmount)));
      list.appendChild(b);
      if (state.sector === key) {
        const inner = el("div", "sector-stocks");
        ((d.sector_stocks || {})[key] || []).forEach((x) => {
          const row = { ...x, warnings: [] };
          add(inner, add(el("div", "srow"), stockCell(row), el("span", "num muted", bigWon(x.tradingAmount)), el("span", "num muted", "시총 " + bigWon(x.marketCapitalization))));
        });
        if (!inner.firstChild) inner.appendChild(muted("이 산업의 종목은 상위 10개 산업만 받습니다"));
        list.appendChild(inner);
      }
    });
    box.appendChild(list);
  }
  function paintFlowTab(box, d) {
    const inv = d.investor || {};
    ["KOSPI", "KOSDAQ"].forEach((m) => {
      const rows = (inv[m] || []).slice(0, 5);
      if (!rows.length) return;
      const t = el("table", "rank"), head = el("tr"), body = el("tbody");
      add(head, el("th", null, `${m === "KOSPI" ? "코스피" : "코스닥"} 순매수`));
      Object.values(FLOW_KO).forEach((x) => head.appendChild(el("th", "r", x)));
      rows.forEach((r) => {
        const tr = add(el("tr"), el("td", "num", String(r.date || "-")));
        Object.keys(FLOW_KO).forEach((k) => tr.appendChild(el("td", "r num " + tone(r[k]), bigWon(r[k]))));
        body.appendChild(tr);
      });
      add(box, add(el("div", "tw"), add(t, add(el("thead"), head), body)));
    });
    const pairs = [["foreigner", "외국인"], ["institution", "기관"]];
    const grid = el("div", "flowgrid");
    pairs.forEach(([who, label]) => [["netBuyRankings", "순매수", "netBuyAmount"], ["netSellRankings", "순매도", "netSellAmount"]].forEach(([k, ko, field]) => {
      const rows = (((d.investor_rank || {})[who] || {})[k] || []).slice(0, 10);
      if (!rows.length) return;
      const col = add(el("div", "flowcol"), el("h3", null, `${label} ${ko} 상위`));
      rows.forEach((x) => add(col, add(el("div", "srow"), stockCell({ ...x, warnings: [] }), el("span", "num " + (ko === "순매수" ? "up" : "down"), bigWon(x[field] !== undefined ? x[field] : x.netAmount)))));
      grid.appendChild(col);
    }));
    box.appendChild(grid);
    if (!box.querySelector("table") && !grid.firstChild) box.appendChild(muted("매매 동향 자료를 아직 받지 못했습니다"));
  }
  function paintList(force) {
    const d = state.data;
    if (!d) return;
    const box = $("homeList");
    const part = state.tab === "chart" ? d.ranking : state.tab === "sector" ? [d.sectors, d.sector_stocks] : [d.investor, d.investor_rank];
    if (!changed(box, [state.tab, state.country, state.kind, state.sector, state.sym, part]) && !force) return;
    clear(box);
    (state.tab === "chart" ? paintChartTab : state.tab === "sector" ? paintSectorTab : paintFlowTab)(box, d);
    $("listSrc").textContent = state.tab === "chart"
      ? `출처: 토스 Open API 순위 ${hm((d.ranking || {}).rankedAt)} 기준 · 원화 환산은 토스 환율 · 시가총액 = 현재가 × 발행주식수${(d.ranking || {}).duration !== state.duration ? " · 급상승·급하락은 1일 기준" : ""}`
      : "출처: 토스 Open API";
  }

  /* ---------- 선택 종목 ---------- */
  function paintChart(candles) {
    const host = $("spChart"), LC = window.LightweightCharts;
    const sig = JSON.stringify([state.sym, candles.length, candles[candles.length - 1]]);
    if (!LC || !window.QTAChartCore || sig === chartSig) return;
    if (!chart) {
      const C = window.QTAChartCore;
      chart = LC.createChart(host, { ...C.baseOptions(css), ...C.touchOptions(true) });
      series = { candle: chart.addCandlestickSeries({ priceLineVisible: true }), vol: chart.addHistogramSeries({ priceScaleId: "vol", priceFormat: { type: "volume" }, priceLineVisible: false, lastValueVisible: false }) };
      chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
      chart.priceScale("right").applyOptions({ scaleMargins: { top: 0.06, bottom: 0.24 } });
    }
    chartSig = sig;
    const up = css("--up"), dn = css("--down");
    series.candle.applyOptions({ upColor: up, downColor: dn, borderUpColor: up, borderDownColor: dn, wickUpColor: up, wickDownColor: dn });
    const whole = candles.length && candles.every((c) => Number.isInteger(c[4]));
    series.candle.applyOptions({ priceFormat: { type: "price", precision: whole ? 0 : 2, minMove: whole ? 1 : 0.01 } });
    series.candle.setData(candles.map((c) => ({ time: c[0], open: c[1], high: c[2], low: c[3], close: c[4] })));
    series.vol.setData(candles.map((c) => ({ time: c[0], value: c[5], color: c[4] >= c[1] ? css("--upbg") : css("--downbg") })));
    chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, candles.length - 70), to: candles.length + 2 });
  }
  function paintPanel() {
    const d = state.data, s = state.stock;
    if (!d) return;
    const head = clear($("spHead")), info = $("spInfo");
    const row = ((d.ranking || {}).rows || []).find((x) => x.symbol === state.sym);
    const meta = (s && s.info) || {};
    if (!state.sym) { head.appendChild(muted("표에서 종목을 누르면 여기에 보입니다")); clear(info); return; }
    const name = meta.name || (row && row.name) || state.sym;
    const fxRate = s && s.currency === "KRW" ? 1 : s && s.fx;
    const krw = s && n(s.last) !== null && fxRate ? s.last * fxRate : row ? row.price_krw : null;
    add(head, add(el("div", "sp-title"), logo({ symbol: state.sym, name, leverage: meta.leverage }), add(el("div"), el("h2", null, name), el("small", "muted", [state.sym, meta.market, meta.leverage > 1 ? `${meta.leverage}배` : ""].filter(Boolean).join(" · ")))),
      add(el("div", "sp-price"), el("b", "num", won(krw)), row ? el("span", "chg num " + tone(row.rate), rate(row.rate)) : null,
        s && s.currency === "USD" && n(s.last) !== null ? el("small", "muted num", "$" + comma(s.last, 2)) : null));
    $("spDetail").hidden = !US_CHART.test(state.sym);
    clear(info);
    if (!s) { info.appendChild(muted("불러오는 중…")); return; }
    paintChart(s.candles || []);
    if (!(s.candles || []).length) info.appendChild(muted("일봉을 받는 중입니다"));
    const tags = (s.warnings || []).map((w) => WARN_KO[w] || w);
    if (tags.length) info.appendChild(el("p", "warn-tag", "유의: " + tags.join(", ")));
    const book = s.book || {};
    if ((book.asks || []).length || (book.bids || []).length) {
      const box = el("div", "book-mini");
      const line = (x, cls) => add(el("div", "bline " + cls), el("span", "num", comma(x.price, s.currency === "USD" ? 2 : 0)), el("span", "num", comma(x.volume)));
      (book.asks || []).slice(0, 5).reverse().forEach((x) => box.appendChild(line(x, "ask")));
      (book.bids || []).slice(0, 5).forEach((x) => box.appendChild(line(x, "bid")));
      add(info, el("h3", null, "호가"), box);
    }
    if ((s.trades || []).length) {
      const box = el("div", "trades-mini");
      s.trades.slice(0, 8).forEach((x) => add(box, add(el("div", "bline"), el("span", "muted num", String(x.timestamp || "").slice(11, 19)), el("span", "num", comma(x.price, s.currency === "USD" ? 2 : 0)), el("span", "num", comma(x.volume)))));
      add(info, el("h3", null, "체결"), box);
    }
    if (s.limits && s.limits.upperLimitPrice) info.appendChild(el("p", "muted num", `상한가 ${comma(s.limits.upperLimitPrice)} · 하한가 ${comma(s.limits.lowerLimitPrice)}`));
    const flow = (s.investor || [])[0];
    if (flow) {
      const net = Object.keys(FLOW_KO).map((k) => {
        const x = flow[k] || {};
        const b = n(x.buyVolume), a = n(x.sellVolume);
        return b === null || a === null ? null : `${FLOW_KO[k]} ${b - a > 0 ? "+" : ""}${comma(b - a)}주`;
      }).filter(Boolean);
      if (net.length) info.appendChild(el("p", "muted num", `${flow.date || ""} 순매수 · ${net.join(" · ")}`));
    }
  }
  async function loadNews(sym) {
    const box = clear($("spNews"));
    if (!US_CHART.test(sym)) { box.appendChild(el("li", "muted", "- (국내 종목 뉴스는 수집원이 없습니다)")); return; }
    const j = await api.get(`/api/news?symbol=${encodeURIComponent(sym)}`);
    if (state.sym !== sym) return;
    const items = ((j && j.news) || []).slice(0, 5);
    clear(box);
    if (!items.length) box.appendChild(el("li", "muted", "수집된 뉴스가 없습니다(보유·관심 종목만 수집)"));
    items.forEach((x) => add(box, add(el("li"), el("span", null, x.title || "-"), el("small", "muted", x.src || ""))));
  }
  async function loadStock() {
    const sym = state.sym;
    if (!sym) return;
    const j = await api.get(`/api/market_stock?symbol=${encodeURIComponent(sym)}`);
    if (j && j.symbol === state.sym) { state.stock = j; paintPanel(); }
  }
  async function load() {
    if (loading) return;
    loading = true;
    const q = `country=${state.country}&kind=${state.kind}&duration=${state.duration}`;
    const d = await api.get(`/api/market_home?${q}`);
    loading = false;
    if (q !== `country=${state.country}&kind=${state.kind}&duration=${state.duration}`) return load();
    if (!d) { $("homeNote").textContent = "시장 자료를 받지 못했습니다"; return; }
    state.data = d;
    paintStatus(d); paintCards(d); paintSchedule(d); paintList();
    const first = ((d.ranking || {}).rows || [])[0];
    if (!state.sym && first) select(first.symbol); else paintPanel();
  }

  function chips(id, key) {
    const buttons = [...$(id).querySelectorAll("button")];
    buttons.forEach((b) => b.addEventListener("click", () => {
      state[key] = b.getAttribute("data-v");
      buttons.forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      load(); paintList(true);
    }));
  }
  function bind() {
    bound = true;
    chips("fCountry", "country"); chips("fKind", "kind");
    $("fDuration").addEventListener("change", () => { state.duration = $("fDuration").value; load(); });
    const tabs = ["htChart", "htSector", "htFlow"].map($);
    tabs.forEach((b) => b.addEventListener("click", () => {
      state.tab = b.getAttribute("data-h");
      tabs.forEach((x) => x.setAttribute("aria-selected", String(x === b)));
      $("fKind").hidden = $("fDuration").hidden = state.tab !== "chart";
      $("fCountry").hidden = state.tab === "flow";
      paintList(true);
    }));
    $("spDetail").addEventListener("click", () => openSymbol(state.sym));
  }

  function show() {
    if (!bound) bind();
    load(); loadStock();
  }
  function tick() {
    if (!bound || !isActive() || document.hidden) return;
    ticks += 1;
    if (ticks % 5 === 0) load();
    if (ticks % 3 === 0) loadStock();
  }
  function applyColors() {
    chartSig = "";
    if (chart && window.QTAChartCore) chart.applyOptions(window.QTAChartCore.baseOptions(css));
    paintPanel();
  }
  return { show, tick, applyColors };
}
