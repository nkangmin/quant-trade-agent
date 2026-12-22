"use strict";
/* 차트 계산·설정 모음(화면을 만지지 않는다). js/chart.js 가 window.QTAChartCore 로 가져다 쓴다.
   모듈이 아닌 이유: osascript 로 계산을 바로 검사할 수 있게 하기 위해서다. */
(function (root) {
  const MA = [[5, "#ff9f0a"], [20, "#ffd60a"], [60, "#8e8e93"], [120, "#d670a8"]];
  const EMA = [[9, "#30d158"], [21, "#ff375f"]];
  const INTRADAY = ["m1", "m5", "m15", "m30", "h1"];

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

  /* 잠금이면 손가락·휠을 차트가 먹지 않아 페이지 스크롤이 그대로 된다. 풀면 이동·두 손가락 확대가 된다. */
  function touchOptions(locked) {
    return {
      handleScroll: locked ? false : { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: true },
      handleScale: locked ? false : { mouseWheel: true, pinch: true, axisPressedMouseMove: true },
    };
  }
  function baseOptions(css) {
    return {
      autoSize: true,
      layout: { background: { type: "solid", color: "transparent" }, textColor: css("--chart-text"), fontSize: 11, attributionLogo: false },
      grid: { vertLines: { color: css("--chart-grid") }, horzLines: { color: css("--chart-grid") } },
      rightPriceScale: { borderColor: css("--chart-grid"), minimumWidth: 60 },
      timeScale: { borderColor: css("--chart-grid"), timeVisible: true, secondsVisible: false },
      crosshair: { mode: 0 },
    };
  }

  root.QTAChartCore = { MA, EMA, INTRADAY, sma, ema, bollinger, vwap, rsi, macd, stochastic, touchOptions, baseOptions };
})(typeof window !== "undefined" ? window : this);
