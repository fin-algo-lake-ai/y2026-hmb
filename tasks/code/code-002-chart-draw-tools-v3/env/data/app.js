/* Market Flow dashboard.
   One TradingView Lightweight Charts chart, four panes on a shared time scale:
   1 price (perp candles), 2 spot X, 3 futures X, 4 demand.
   Panning left past the loaded data fetches older windows from the backend;
   user settings persist in localStorage. */
"use strict";

const COLORS = {
  spot: "#3987e5",
  futures: "#d95926",
  demand: "#9085e9",
  demandEst: "#c98500",
  up: "#0ca30c",
  down: "#d03b3b",
  grid: "#2c2c2a",
  text: "#c3c2b7",
  muted: "#898781",
};

const ALLOWED = {
  range: ["1h", "6h", "24h", "7d", "30d"],
  interval: ["1m", "5m", "15m"],
  anchor: ["daily", "continuous"],
  display: ["line", "hist"],
  demandUnit: ["btc", "usdt"],
};

// same windows the backend validates against (backend RANGE_MS)
const RANGE_MS = { "1h": 3.6e6, "6h": 21.6e6, "24h": 86.4e6, "7d": 604.8e6, "30d": 2592e6 };
const INTERVAL_MS = { "1m": 6e4, "5m": 3e5, "15m": 9e5 };

// scroll-back loading (module constants, not operator configuration)
const SCROLL_LOAD_MARGIN = 50;      // logical bars from the left edge
const SCROLL_LOAD_COUNTBACK = 2000; // bars fetched per scroll-back step
const SETTINGS_KEY = "dash.settings.v1";
const METRICS_FETCH_MS = 5000;      // dashboard poll cadence for /api/v1/metrics
// default pane proportions as stretch factors (price 2x the others)
const DEFAULT_PANE_FACTORS = [2, 1, 1, 1];

const QUADRANT_LABELS = {
  new_longs: "Новые лонги",
  new_shorts: "Новые шорты",
  shorts_closing: "Закрытие шортов",
  longs_closing: "Закрытие лонгов",
  neutral: "Нейтрально",
};
const SIGNAL_LABELS = { bearish: "Медвежья дивергенция", bullish: "Бычья дивергенция" };

const state = {
  range: "24h",
  interval: "1m",
  anchor: "daily",
  display: "line",       // line | hist
  demandUnit: "btc",         // btc | usdt
  cfgDefaultAnchor: null,
  hist: null,            // trailing window (cards, banner, gap counts)
  live: {},
  ws: null,
  lastHistoryAt: null,
  renderError: null,
  errorMessages: null,
  bars: { spot: new Map(), futures: new Map(), demand: new Map() }, // merged data store
  chart: null,
  series: null,          // { candle, spotX, futX, demand }
  seriesMarkers: null,   // LWC v5: markers API from createSeriesMarkers(candle)
  loadingOlder: false,
  historyExhausted: false,
  viewTimer: null,
  view: null,
  paneFactors: null,   // restored stretch factors, applied once chart exists
  loadToken: 0, // bumped by resetData; inflight fetches check it before merging
  metrics: null,
  divergenceMarkers: [],
  mchart: null,
  mseries: null,       // {name: Map<t, value>} filled by fetchMetricSeries
  mseriesRef: null,    // LWC series objects of the metrics chart
  mpaneFactors: null,  // restored stretch factors of the metrics chart
  syncingRange: false, // time-scale sync guard between the two charts
};

const $ = (id) => document.getElementById(id);

/* ------------------------------------------------------------------ */
/* settings persistence (localStorage)                                 */
/* ------------------------------------------------------------------ */
function saveSettings() {
  try {
    const view = state.chart ? state.chart.timeScale().getVisibleLogicalRange() : null;
    let panes = null;
    if (state.chart) {
      panes = state.chart.panes().map((p) => {
        try { return p.getStretchFactor(); } catch (_) { return null; }
      });
    }
    let mpanes = null;
    if (state.mchart) {
      mpanes = state.mchart.panes().map((p) => {
        try { return p.getStretchFactor(); } catch (_) { return null; }
      });
    }
    localStorage.setItem(SETTINGS_KEY, JSON.stringify({
      v: 1,
      range: state.range, interval: state.interval, anchor: state.anchor,
      display: state.display, demandUnit: state.demandUnit,
      view: view ? { from: view.from, to: view.to } : null,
      panes,
      mpanes,
    }));
  } catch (_) { /* storage unavailable — settings just won't persist */ }
}

function restoreSettings() {
  let saved = null;
  try {
    saved = JSON.parse(localStorage.getItem(SETTINGS_KEY) || "null");
  } catch (_) { return false; }
  if (!saved || saved.v !== 1) return false;
  // every field is validated against the declared allowed values; anything
  // missing or invalid falls back to the explicit defaults in `state`
  let anchorApplied = false;
  for (const key of Object.keys(ALLOWED)) {
    if (ALLOWED[key].includes(saved[key])) {
      state[key] = saved[key];
      if (key === "anchor") anchorApplied = true;
    }
  }
  state.view = (saved.view && Number.isFinite(saved.view.from) && Number.isFinite(saved.view.to))
    ? saved.view : null;
  state.paneFactors = (Array.isArray(saved.panes) && saved.panes.length === 4
    && saved.panes.every((f) => Number.isFinite(f) && f > 0)) ? saved.panes : null;
  state.mpaneFactors = (Array.isArray(saved.mpanes) && saved.mpanes.length === 7
    && saved.mpanes.every((f) => Number.isFinite(f) && f > 0)) ? saved.mpanes : null;
  return anchorApplied;
}

function syncControls() {
  for (const key of Object.keys(ALLOWED)) {
    const group = $("ctl-" + key.replace("demandUnit", "demandunit"));
    if (!group) continue;
    group.querySelectorAll("button").forEach((b) => {
      b.classList.toggle("active", b.dataset.v === state[key]);
    });
  }
}

/* ------------------------------------------------------------------ */
/* data fetching                                                       */
/* ------------------------------------------------------------------ */
async function loadConfig() {
  // chart colors come from operator config (.env), never hardcode them here
  try {
    const resp = await fetch("/api/v1/config");
    const cfg = await resp.json();
    if (cfg.spot_x_color) COLORS.spot = cfg.spot_x_color;
    if (cfg.futures_x_color) COLORS.futures = cfg.futures_x_color;
    if (cfg.demand_color) COLORS.demand = cfg.demand_color;
    if (cfg.x_default_anchor && ALLOWED.anchor.includes(cfg.x_default_anchor)) {
      state.cfgDefaultAnchor = cfg.x_default_anchor;
    }
  } catch (e) {
    console.warn("config load failed:", e);
  }
}

function mergeMarket(mkt, data) {
  const map = state.bars[mkt];
  for (let i = 0; i < data.t.length; i++) {
    const t = data.t[i];
    if (t === null) continue;
    map.set(t, {
      open: data.open ? data.open[i] : null, high: data.high ? data.high[i] : null,
      low: data.low ? data.low[i] : null, close: data.close ? data.close[i] : null,
      delta_quote: data.delta_quote ? data.delta_quote[i] : null,
      x_quote: data.x_quote ? data.x_quote[i] : null,
    });
  }
}

function mergeDemand(data) {
  const stepMs = INTERVAL_MS[state.interval];
  const map = state.bars.demand;
  for (let i = 0; i < data.t.length; i++) {
    const t = data.t[i];
    // live Demand polls arrive every ~10s with arbitrary seconds; all series on
    // the chart share one time scale, so Demand must sit on the SAME bar grid
    // as the candles (floor to step) — otherwise every snapshot adds its
    // own slot and the time axis goes non-linear
    const slot = Math.floor(t / stepMs) * stepMs;
    const prev = map.get(slot);
    // keep the snapshot closest to the step end (freshest value)
    if (!prev || t >= prev.rawT) {
      map.set(slot, {
        rawT: t,
        base: data.demand_base[i],
        quote: data.demand_quote_est ? data.demand_quote_est[i] : null,
      });
    }
  }
}

async function fetchHistoryUrl(url) {
  const resp = await fetch(url);
  const data = await resp.json();
  if (data.error) { showBanner(`API error: ${data.error}`, true); return null; }
  return data;
}

async function fetchTrailing() {
  const token = state.loadToken;
  const url = `/api/v1/history?range=${state.range}&interval=${state.interval}&anchor=${state.anchor}`;
  fetchMetricSeries({ legacy: true }, token); // parallel, non-blocking
  const data = await fetchHistoryUrl(url);
  if (!data || token !== state.loadToken) return;
  state.hist = data;
  state.lastHistoryAt = new Date();
  if (data.spot) mergeMarket("spot", data.spot);
  if (data.futures) mergeMarket("futures", data.futures);
  if (data.demand) mergeDemand(data.demand);
  applyData();
  updateCardsFromHistory();
  updateBanner();
  $("last-update").textContent = `history: ${state.lastHistoryAt.toLocaleTimeString()} · live updates every 1s`;
}

async function fetchWindow(params) {
  const qs = new URLSearchParams({
    interval: state.interval, anchor: state.anchor,
    countback: String(params.countback),
  });
  if (params.start_ms !== undefined) qs.set("start_ms", String(params.start_ms));
  if (params.end_ms !== undefined) qs.set("end_ms", String(params.end_ms));
  return await fetchHistoryUrl(`/api/v1/history?${qs}`);
}

async function loadOlder() {
  if (state.loadingOlder || state.historyExhausted) return;
  const fut = state.bars.futures;
  if (!fut.size) return;
  const oldest = Math.min(...fut.keys());
  const token = state.loadToken;
  state.loadingOlder = true;
  try {
    const data = await fetchWindow({ end_ms: oldest, countback: SCROLL_LOAD_COUNTBACK });
    fetchMetricSeries({ end_ms: oldest, countback: SCROLL_LOAD_COUNTBACK }, token);
    if (!data || token !== state.loadToken) return;
    const before = fut.size;
    if (data.futures) mergeMarket("futures", data.futures);
    if (data.spot) mergeMarket("spot", data.spot);
    if (data.demand) mergeDemand(data.demand);
    if (fut.size === before) {
      state.historyExhausted = true; // backend has nothing older
      return;
    }
    applyData();
  } catch (e) {
    showBanner(`Failed to load older history: ${e.message}`, true);
  } finally {
    state.loadingOlder = false;
  }
}

function resetData() {
  state.loadToken++; // invalidate inflight fetches from the previous settings
  state.bars = { spot: new Map(), futures: new Map(), demand: new Map() };
  state.mseries = null;
  state.hist = null;
  state.historyExhausted = false;
}

function connectLive() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/api/v1/live`);
  ws.onmessage = (ev) => {
    try {
      state.live = JSON.parse(ev.data);
      updateLiveCards();
      updateBanner();
    } catch (_) { /* ignore malformed frame */ }
  };
  ws.onclose = () => {
    setTimeout(connectLive, 3000);
  };
  state.ws = ws;
}

/* ------------------------------------------------------------------ */
/* chart (TradingView Lightweight Charts v5)                           */
/* ------------------------------------------------------------------ */
function msToTime(ms) { return Math.floor(ms / 1000); }

function fmtLocalTime(tsSeconds) {
  const d = new Date(tsSeconds * 1000);
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}

function createChart() {
  if (state.chart) return;
  const chart = LightweightCharts.createChart($("chart"), {
    autoSize: true,
    layout: {
      background: { type: "solid", color: "rgba(0,0,0,0)" },
      textColor: COLORS.text,
      fontSize: 11,
      attributionLogo: false, // attribution link is kept in the page footer
    },
    grid: {
      vertLines: { color: COLORS.grid },
      horzLines: { color: COLORS.grid },
    },
    crosshair: { mode: 0 },
    rightPriceScale: { borderColor: COLORS.grid },
    timeScale: {
      borderColor: COLORS.grid,
      timeVisible: true,
      secondsVisible: false,
      rightOffset: 3,
      tickMarkFormatter: (time) => {
        const d = new Date(time * 1000);
        const day = String(d.getDate()).padStart(2, "0");
        const mon = String(d.getMonth() + 1).padStart(2, "0");
        return `${day}.${mon} ${fmtLocalTime(time)}`;
      },
    },
    localization: {
      locale: "en-US",
      timeFormatter: (time) => {
        const d = new Date(time * 1000);
        const day = String(d.getDate()).padStart(2, "0");
        const mon = String(d.getMonth() + 1).padStart(2, "0");
        return `${day}.${mon} ${fmtLocalTime(time)}`;
      },
    },
  });
  state.chart = chart;
  buildSeries();
  applyPaneHeights();

  chart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
    if (!range) return;
    if (range.from < SCROLL_LOAD_MARGIN) loadOlder();
    clearTimeout(state.viewTimer);
    state.viewTimer = setTimeout(saveSettings, 500);
  });
  // pane separator drags end with a pointer release on the chart
  $("chart").addEventListener("pointerup", () => {
    clearTimeout(state.viewTimer);
    state.viewTimer = setTimeout(saveSettings, 200);
  });
  window.addEventListener("beforeunload", saveSettings);
}

function buildSeries() {
  const chart = state.chart;
  if (state.series) {
    for (const s of Object.values(state.series)) chart.removeSeries(s);
  }
  state.seriesMarkers = null;
  const flowSeriesType = state.display === "hist"
    ? LightweightCharts.HistogramSeries : LightweightCharts.LineSeries;
  const flowOptions = state.display === "hist"
    ? { priceLineVisible: false, lastValueVisible: false }
    : { lineWidth: 2, priceLineVisible: false, lastValueVisible: false };

  state.series = {
    // pane 0: price + session SMA overlay
    candle: chart.addSeries(LightweightCharts.CandlestickSeries, {
      upColor: COLORS.up, downColor: COLORS.down,
      borderUpColor: COLORS.up, borderDownColor: COLORS.down,
      wickUpColor: COLORS.up, wickDownColor: COLORS.down,
      priceLineVisible: false,
    }, 0),
    sma: chart.addSeries(LightweightCharts.LineSeries, {
      color: COLORS.muted, lineWidth: 1,
      priceLineVisible: false, lastValueVisible: false,
      crosshairMarkerVisible: false,
    }, 0),
    // pane 1: spot X (line) / delta histogram
    spotX: chart.addSeries(flowSeriesType, {
      ...flowOptions, color: COLORS.spot,
    }, 1),
    // pane 2: futures X
    futX: chart.addSeries(flowSeriesType, {
      ...flowOptions, color: COLORS.futures,
    }, 2),
    // pane 3: demand
    demand: chart.addSeries(LightweightCharts.LineSeries, {
      lineWidth: 2, color: state.demandUnit === "usdt" ? COLORS.demandEst : COLORS.demand,
      priceLineVisible: false, lastValueVisible: true,
    }, 3),
  };
  // v5 API: markers live on a helper object attached to the candle series
  try {
    state.seriesMarkers = LightweightCharts.createSeriesMarkers(state.series.candle, []);
  } catch (_) { /* markers unavailable — chart still works without them */ }
  reattachDrawings();
}

function applyPaneHeights() {
  const panes = state.chart.panes();
  // relative factors survive page reloads and window resizes better than px
  const factors = state.paneFactors || DEFAULT_PANE_FACTORS;
  panes.forEach((p, i) => {
    if (factors[i] && factors[i] > 0) {
      try { p.setStretchFactor(factors[i]); } catch (_) { /* pane API mismatch */ }
    }
  });
  state.paneFactors = null; // applied once; later changes persist via saveSettings
}

function applyData() {
  try {
    applyDataInner();
  } catch (err) {
    state.renderError = "Chart render error: " + err.message;
    console.error(err);
    updateBanner();
  }
  updateLegend();
}

function applyDataInner() {
  if (!state.series) return;
  const s = state.series;

  const candles = [], spotX = [], futX = [];
  const futTimes = [...state.bars.futures.keys()].sort((a, b) => a - b);
  const spotMap = state.bars.spot;
  // walk the union timeline of both markets so gaps in one market stay as
  // whitespace and the X of the other keeps its real value
  const allTimes = new Set([...futTimes, ...spotMap.keys()]);
  const times = [...allTimes].sort((a, b) => a - b);
  for (const t of times) {
    const time = msToTime(t);
    const f = state.bars.futures.get(t);
    if (f && f.open !== null && f.close !== null) {
      candles.push({ time, open: f.open, high: f.high, low: f.low, close: f.close });
    } else {
      candles.push({ time }); // whitespace keeps the shared time scale dense
    }
    const sp = spotMap.get(t);
    const spVal = sp ? sp.x_quote : null;
    if (state.display === "hist") {
      const delta = sp ? sp.delta_quote : null;
      if (delta === null || delta === undefined) spotX.push({ time });
      else spotX.push({ time, value: delta, color: delta >= 0 ? COLORS.spot : COLORS.down });
    } else {
      if (spVal === null || spVal === undefined) spotX.push({ time });
      else spotX.push({ time, value: spVal });
    }
    const fu = f;
    const fuVal = fu ? fu.x_quote : null;
    if (state.display === "hist") {
      const delta = fu ? fu.delta_quote : null;
      if (delta === null || delta === undefined) futX.push({ time });
      else futX.push({ time, value: delta, color: delta >= 0 ? COLORS.futures : COLORS.down });
    } else {
      if (fuVal === null || fuVal === undefined) futX.push({ time });
      else futX.push({ time, value: fuVal });
    }
  }
  s.candle.setData(candles);
  if (state.seriesMarkers) state.seriesMarkers.setMarkers(state.divergenceMarkers || []);
  s.spotX.setData(spotX);
  s.futX.setData(futX);

  const dem = [...state.bars.demand.keys()].sort((a, b) => a - b)
    .map((t) => {
      const v = state.bars.demand.get(t);
      const val = state.demandUnit === "usdt" ? v.quote : v.base;
      return val === null || val === undefined ? { time: msToTime(t) } : { time: msToTime(t), value: val };
    });
  s.demand.setData(dem);
}

function restoreView() {
  if (!state.view || !state.chart) return;
  try {
    state.chart.timeScale().setVisibleLogicalRange(state.view);
  } catch (_) { /* stale view over fewer bars — default range is fine */ }
  state.view = null;
}

function mergedTimeGrid() {
  // LWC's logical index spans the union of ALL series' time points; after
  // Demand slot-snapping that union lives on the bar grid
  const all = new Set([
    ...state.bars.futures.keys(),
    ...state.bars.spot.keys(),
    ...state.bars.demand.keys(),
  ]);
  return [...all].sort((a, b) => a - b);
}

function jumpTo(ms) {
  const countback = Math.round(RANGE_MS[state.range] / INTERVAL_MS[state.interval]);
  const token = state.loadToken;
  fetchMetricSeries({ start_ms: ms, countback }, token);
  fetchWindow({ start_ms: ms, countback }).then((data) => {
    if (!data || token !== state.loadToken) return;
    if (data.futures) mergeMarket("futures", data.futures);
    if (data.spot) mergeMarket("spot", data.spot);
    if (data.demand) mergeDemand(data.demand);
    applyData();
    // scroll by data index: count grid points before the requested moment
    // (logical indices are data positions, not milliseconds)
    const times = mergedTimeGrid();
    let idx = 0;
    while (idx < times.length && times[idx] < ms) idx++;
    try {
      state.chart.timeScale().setVisibleLogicalRange({
        from: idx - 2, to: idx + Math.min(countback, 300),
      });
    } catch (_) { /* not enough data yet */ }
  }).catch((e) => showBanner(`Failed to jump: ${e.message}`, true));
}

/* ------------------------------------------------------------------ */
/* metrics chart (right column): per-step metric series                */
/* ------------------------------------------------------------------ */
const MLINE_OPTIONS = { lineWidth: 1, priceLineVisible: false, lastValueVisible: false };
const MCOLORS = {
  takerSpot: COLORS.spot, takerFutures: COLORS.futures,
  deltaSpread: COLORS.demand, turnover: COLORS.demandEst,
  commission: "#fab219",
  lsGlobal: COLORS.spot, lsTop: COLORS.futures, lsTaker: COLORS.up,
  dealer: COLORS.demand, liqSell: COLORS.down, liqBuy: COLORS.up,
};

function emptyMseries() {
  return {
    takerSpot: new Map(), takerFutures: new Map(),
    deltaSpread: new Map(), turnover: new Map(), dealer: new Map(), sma: new Map(),
    commission: new Map(),
    lsGlobal: new Map(), lsTop: new Map(), lsTaker: new Map(),
    liq: new Map(),
  };
}

function chartOptions() {
  return {
    autoSize: true,
    layout: {
      background: { type: "solid", color: "rgba(0,0,0,0)" },
      textColor: COLORS.text, fontSize: 10,
      attributionLogo: false,
    },
    grid: {
      vertLines: { color: COLORS.grid },
      horzLines: { color: COLORS.grid },
    },
    rightPriceScale: { borderColor: COLORS.grid },
    timeScale: {
      borderColor: COLORS.grid, timeVisible: true, secondsVisible: false, rightOffset: 3,
      tickMarkFormatter: (time) => {
        const d = new Date(time * 1000);
        return `${String(d.getDate()).padStart(2, "0")}.${String(d.getMonth() + 1).padStart(2, "0")} ${fmtLocalTime(time)}`;
      },
    },
    localization: {
      locale: "en-US",
      timeFormatter: (time) => {
        const d = new Date(time * 1000);
        return `${String(d.getDate()).padStart(2, "0")}.${String(d.getMonth() + 1).padStart(2, "0")} ${fmtLocalTime(time)}`;
      },
    },
  };
}

function createMetricsChart() {
  if (state.mchart) return;
  const chart = LightweightCharts.createChart($("mchart"), chartOptions());
  state.mchart = chart;
  const add = (def, opts, pane) =>
    chart.addSeries(LightweightCharts[def], { ...MLINE_OPTIONS, ...opts }, pane);

  state.mseriesRef = {
    // pane 0: taker buy share %
    takerSpot: add("LineSeries", { color: MCOLORS.takerSpot }, 0),
    takerFutures: add("LineSeries", { color: MCOLORS.takerFutures }, 0),
    // pane 1: delta spread futures - spot
    deltaSpread: add("LineSeries", { color: MCOLORS.deltaSpread }, 1),
    // pane 2: turnover % of Demand
    turnover: add("LineSeries", { color: MCOLORS.turnover }, 2),
    // pane 3: commission %
    commission: add("LineSeries", { color: MCOLORS.commission }, 3),
    // pane 4: exchange long/short ratios
    lsGlobal: add("LineSeries", { color: MCOLORS.lsGlobal }, 4),
    lsTop: add("LineSeries", { color: MCOLORS.lsTop }, 4),
    lsTaker: add("LineSeries", { color: MCOLORS.lsTaker }, 4),
    // pane 5: dealer share
    dealer: add("LineSeries", { color: MCOLORS.dealer }, 5),
    // pane 6: liquidations (sell below zero, buy above)
    liqSell: chart.addSeries(LightweightCharts.HistogramSeries, {
      color: MCOLORS.liqSell, priceLineVisible: false, lastValueVisible: false,
    }, 6),
    liqBuy: chart.addSeries(LightweightCharts.HistogramSeries, {
      color: MCOLORS.liqBuy, priceLineVisible: false, lastValueVisible: false,
    }, 6),
  };
  applyMetricsPaneHeights();
  renderMetricsLegend();

  chart.timeScale().subscribeVisibleLogicalRangeChange((r) => syncTimeRange(r, state.chart));
  state.chart.timeScale().subscribeVisibleLogicalRangeChange((r) => syncTimeRange(r, chart));
  // pane separator drags persist like on the main chart
  $("mchart").addEventListener("pointerup", () => {
    clearTimeout(state.viewTimer);
    state.viewTimer = setTimeout(saveSettings, 200);
  });
}

function syncTimeRange(_range, target) {
  if (state.syncingRange || !target) return;
  // sync by TIME, not logical index: the metrics chart's grid includes
  // commission/LS/liquidation points the main chart doesn't have, so identical
  // logical ranges would cover different time spans
  state.syncingRange = true;
  try {
    const src = target === state.chart ? state.mchart : state.chart;
    const r = src.timeScale().getVisibleRange();
    if (r) target.timeScale().setVisibleRange({ from: r.from, to: r.to });
  } catch (_) { /* charts not ready */ }
  state.syncingRange = false;
}

function applyMetricsPaneHeights() {
  const panes = state.mchart.panes();
  const factors = state.mpaneFactors || [1.2, 1, 1, 1, 1, 1, 1];
  panes.forEach((p, i) => {
    if (factors[i] && factors[i] > 0) {
      try { p.setStretchFactor(factors[i]); } catch (_) { /* pane API mismatch */ }
    }
  });
  state.mpaneFactors = null;
}

function renderMetricsLegend() {
  $("mchart-legend").innerHTML = [
    ["Спот L/S", MCOLORS.takerSpot], ["Фьюч L/S", MCOLORS.takerFutures],
    ["Δ-спред", MCOLORS.deltaSpread], ["Оборот", MCOLORS.turnover],
    ["Commission", MCOLORS.commission],
    ["LS аккаунты", MCOLORS.lsGlobal], ["LS топ", MCOLORS.lsTop], ["LS тейкеры", MCOLORS.lsTaker],
    ["Дилеры", MCOLORS.dealer], ["Ликв. лонги ↓", MCOLORS.liqSell], ["Ликв. шорты ↑", MCOLORS.liqBuy],
  ].map(([name, color]) =>
    `<span><span class="lg-dot" style="background:${color}"></span>${name}</span>`
  ).join("");
}

function mergeStepSeries(map, ts, vals) {
  for (let i = 0; i < ts.length; i++) {
    const v = vals[i];
    // a null from one window must not erase a value merged from another
    if (!map.has(ts[i]) || v !== null && v !== undefined) map.set(ts[i], v);
  }
}

function mergeMetricSeries(data) {
  if (!state.mseries) state.mseries = emptyMseries();
  const m = state.mseries;
  mergeStepSeries(m.takerSpot, data.t, data.taker_spot);
  mergeStepSeries(m.takerFutures, data.t, data.taker_futures);
  mergeStepSeries(m.deltaSpread, data.t, data.delta_spread);
  mergeStepSeries(m.turnover, data.t, data.turnover);
  mergeStepSeries(m.dealer, data.t, data.dealer);
  mergeStepSeries(m.sma, data.t, data.sma);
  for (const [t_ms, rate] of data.commission || []) {
    if (!m.commission.has(t_ms)) m.commission.set(t_ms, rate * 100); // -> percent
  }
  const lsMap = { global_account: m.lsGlobal, top_position: m.lsTop, taker: m.lsTaker };
  if (data.ls) {
    for (const kind of Object.keys(lsMap)) {
      for (const [t_ms, ratio] of data.ls[kind] || []) {
        if (!lsMap[kind].has(t_ms)) lsMap[kind].set(t_ms, ratio);
      }
    }
  }
  for (const [t_ms, sell, buy] of data.liq || []) {
    m.liq.set(t_ms, { sell, buy });
  }
}

function mapToLineData(map) {
  const out = [];
  for (const t of [...map.keys()].sort((a, b) => a - b)) {
    const v = map.get(t);
    const time = Math.floor(t / 1000);
    out.push(v === null || v === undefined ? { time } : { time, value: v });
  }
  return out;
}

function applyMetricData() {
  if (!state.mseriesRef || !state.mseries) return;
  const r = state.mseriesRef, m = state.mseries;
  r.takerSpot.setData(mapToLineData(m.takerSpot));
  r.takerFutures.setData(mapToLineData(m.takerFutures));
  r.deltaSpread.setData(mapToLineData(m.deltaSpread));
  r.turnover.setData(mapToLineData(m.turnover));
  r.commission.setData(mapToLineData(m.commission));
  r.lsGlobal.setData(mapToLineData(m.lsGlobal));
  r.lsTop.setData(mapToLineData(m.lsTop));
  r.lsTaker.setData(mapToLineData(m.lsTaker));
  r.dealer.setData(mapToLineData(m.dealer));
  const liqSell = [], liqBuy = [];
  for (const t of [...m.liq.keys()].sort((a, b) => a - b)) {
    const v = m.liq.get(t);
    const time = Math.floor(t / 1000);
    if (v.sell > 0) liqSell.push({ time, value: -v.sell });
    if (v.buy > 0) liqBuy.push({ time, value: v.buy });
  }
  r.liqSell.setData(liqSell);
  r.liqBuy.setData(liqBuy);
  // SMA overlay lives on the main chart's price pane
  if (state.series && state.series.sma) {
    state.series.sma.setData(mapToLineData(m.sma));
  }
}

async function fetchMetricSeries(params, token) {
  if (!state.mchart) return;
  try {
    const qs = new URLSearchParams({ interval: state.interval });
    if (params.legacy) {
      qs.set("range", state.range);
    } else {
      qs.set("countback", String(params.countback));
      if (params.start_ms !== undefined) qs.set("start_ms", String(params.start_ms));
      else qs.set("end_ms", String(params.end_ms));
    }
    const resp = await fetch(`/api/v1/metrics/series?${qs}`);
    const data = await resp.json();
    if (data.error || token !== state.loadToken) return;
    mergeMetricSeries(data);
    applyMetricData();
  } catch (_) { /* transient — next fetch retries */ }
}

/* ------------------------------------------------------------------ */
/* legend + auto-scale                                                 */
/* ------------------------------------------------------------------ */
function lastOf(map, pick) {
  let best = null, bestT = -Infinity;
  for (const [t, v] of map) {
    if (t >= bestT) {
      const val = pick(v);
      if (val !== null && val !== undefined) { best = val; bestT = t; }
    }
  }
  return best;
}

function fmtCompact(v) {
  if (v === null || v === undefined) return "–";
  const abs = Math.abs(v);
  const digits = abs >= 1000 ? 0 : abs >= 1 ? 2 : 4;
  return v.toLocaleString("en-US", { maximumFractionDigits: digits });
}

function buildLegend() {
  $("chart-legend").innerHTML = [
    ["candle", "Price (Perp)", COLORS.up],
    ["spot", "Spot X", COLORS.spot],
    ["futures", "Futures X", COLORS.futures],
    ["dem", "Demand", state.demandUnit === "usdt" ? COLORS.demandEst : COLORS.demand],
  ].map(([id, name, color]) =>
    `<div class="lg-row"><span class="lg-dot" style="background:${color}"></span>` +
    `<span class="lg-name">${name}</span> <span class="lg-val" id="lg-${id}">–</span></div>`
  ).join("");
}

function updateLegend() {
  if (!$("chart-legend").hasChildNodes()) return;
  const price = lastOf(state.bars.futures, (b) => b.close);
  $("lg-candle").textContent = price === null ? "–" : fmtCompact(price);
  $("lg-spot").textContent = fmtCompact(lastOf(state.bars.spot, (b) =>
    state.display === "hist" ? b.delta_quote : b.x_quote));
  $("lg-futures").textContent = fmtCompact(lastOf(state.bars.futures, (b) =>
    state.display === "hist" ? b.delta_quote : b.x_quote));
  const unit = state.demandUnit === "usdt" ? " USDT" : " BTC";
  $("lg-dem").textContent = fmtCompact(lastOf(state.bars.demand, (v) =>
    state.demandUnit === "usdt" ? v.quote : v.base)) + unit;
}

function autoScaleAll() {
  if (!state.series) return;
  // price scales only: the time position must stay where the user left it
  for (const s of Object.values(state.series)) {
    try { s.priceScale().applyOptions({ autoScale: true }); } catch (_) { /* pane gone */ }
  }
}

/* ------------------------------------------------------------------ */
/* cards, chips, banner                                               */
/* ------------------------------------------------------------------ */
function fmtSigned(v, digits = 0) {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  const s = v >= 0 ? "+" : "";
  return s + v.toLocaleString("en-US", { maximumFractionDigits: digits });
}

function setDelta(el, v, digits = 0) {
  el.textContent = fmtSigned(v, digits);
  el.classList.toggle("value-up", v > 0);
  el.classList.toggle("value-down", v < 0);
}

function seriesValueAt(map, targetMs) {
  // last non-null X value with t <= targetMs (maps merge out of order,
  // so always sort the keys before scanning)
  let best = null;
  const keys = [...map.keys()].sort((a, b) => a - b);
  for (const t of keys) {
    if (t > targetMs) break;
    const bar = map.get(t);
    if (bar.x_quote !== null && bar.x_quote !== undefined) best = bar.x_quote;
  }
  return best;
}

function updateCardsFromHistory() {
  const h = state.hist;
  if (!h) return;
  const nowMs = h.end_ms;
  const back15 = nowMs - 15 * 60 * 1000;
  if (h.spot) {
    const cur = seriesValueAt(state.bars.spot, nowMs);
    const prev = seriesValueAt(state.bars.spot, back15);
    if (cur !== null && prev !== null) setDelta($("spot-x15"), cur - prev, 0);
  }
  if (h.futures) {
    const cur = seriesValueAt(state.bars.futures, nowMs);
    const prev = seriesValueAt(state.bars.futures, back15);
    if (cur !== null && prev !== null) setDelta($("fut-x15"), cur - prev, 0);
  }
  const dem = h.demand || { t: [], demand_base: [] };
  if (dem.t.length) {
    const cur = dem.demand_base[dem.demand_base.length - 1];
    $("demand-value").textContent = Number(cur).toLocaleString("en-US", { maximumFractionDigits: 0 });
    // 15m reference: nearest snapshot to now-15m
    let prev = null;
    for (let i = 0; i < dem.t.length; i++) {
      if (dem.t[i] >= back15) { prev = dem.demand_base[i]; break; }
    }
    if (prev) {
      const pct = ((cur - prev) / prev) * 100;
      setDelta($("demand-change"), pct, 2);
      $("demand-change").textContent += "%";
    }
    const est = dem.demand_quote_est[dem.demand_quote_est.length - 1];
    if (est) $("demand-est").textContent = "≈ " + (est / 1e6).toFixed(2) + "M USDT";
  }
}

function updateLiveCards() {
  const live = state.live;
  const m = live.markets || {};
  if (m.futures && m.futures.price !== null && m.futures.price !== undefined) {
    $("price-value").textContent = m.futures.price.toLocaleString("en-US", { maximumFractionDigits: 2 });
  }
  if (live.demand && live.demand.demand_base) {
    $("demand-value").textContent = live.demand.demand_base.toLocaleString("en-US", { maximumFractionDigits: 0 });
    if (live.demand.demand_quote_est) {
      $("demand-est").textContent = "≈ " + (live.demand.demand_quote_est / 1e6).toFixed(2) + "M USDT";
    }
  }
  setChip("chip-spot", m.spot);
  setChip("chip-futures", m.futures);
  setChipDemand(live.demand);
  updateErrorCounter();
  // live price on the legend (falls back to bar close between frames)
  if (m.futures && m.futures.price !== null && m.futures.price !== undefined) {
    const el = $("lg-candle");
    if (el) el.textContent = fmtCompact(m.futures.price);
  }
}

/* Errors since service start: counter chip + red banner (sticky). */
function updateErrorCounter() {
  const live = state.live;
  let total = 0;
  if (live.markets) {
    for (const k of Object.keys(live.markets)) {
      total += live.markets[k].errors_total || 0;
    }
  }
  if (live.demand && live.demand.errors_total) total += live.demand.errors_total;
  const chip = $("chip-errors");
  chip.textContent = "ERR " + total;
  chip.className = "chip" + (total > 0 ? " err" : "");
  if (total <= 0) return;

  const parts = [];
  const le = live.last_errors || {};
  for (const k of Object.keys(le)) parts.push(`${k}: ${le[k]}`);
  state.errorMessages = parts.length ? parts : state.errorMessages;
  showBanner(`⚠ ${total} error(s) since start${state.errorMessages ? " — " + state.errorMessages.join(" · ") : ""}`, true);
}

function setChip(id, mkt) {
  const el = $(id);
  if (!mkt) { el.className = "chip"; return; }
  if (mkt.stale) { el.className = "chip warn"; }
  else if (mkt.websocket_status === "connected") { el.className = "chip ok"; }
  else if (mkt.websocket_status === "reconnecting") { el.className = "chip warn"; }
  else { el.className = "chip bad"; }
}

function setChipDemand(dem) {
  const el = $("chip-dem");
  if (!dem) { el.className = "chip"; return; }
  if (dem.status === "running") el.className = "chip ok";
  else if (dem.status === "error") el.className = "chip bad";
  else el.className = "chip warn";
}

function showBanner(text, isError) {
  const b = $("warning-banner");
  b.textContent = text;
  b.classList.toggle("error", Boolean(isError));
  b.classList.remove("hidden");
}

function updateBanner() {
  // errors keep priority: the red error banner must not be overwritten
  const msgs = [];
  if (state.renderError) {
    showBanner(state.renderError, true);
    return;
  }
  if (typeof LightweightCharts === "undefined") {
    showBanner("Lightweight Charts failed to load — check internet access to cdn.jsdelivr.net and reload", true);
    return;
  }
  const h = state.hist;
  if (h) {
    const spotGaps = h.spot ? h.spot.quality.gaps.length : 0;
    const futGaps = h.futures ? h.futures.quality.gaps.length : 0;
    if (spotGaps + futGaps > 0) {
      msgs.push(`Data gaps in range: spot ${spotGaps}, futures ${futGaps} (shown as breaks, not interpolated)`);
    }
    const partial = (h.spot ? h.spot.quality.partial_bars : 0) + (h.futures ? h.futures.quality.partial_bars : 0);
    if (partial > 0) msgs.push(`${partial} partial bar(s) in range`);
  }
  const m = state.live.markets || {};
  for (const k of ["spot", "futures"]) {
    if (m[k] && m[k].stale) msgs.push(`${k} stream stale`);
  }
  if (msgs.length) showBanner(msgs.join(" · "));
  else $("warning-banner").classList.add("hidden");
}

/* ------------------------------------------------------------------ */
/* metrics panel: /api/v1/metrics, three columns                       */
/* ------------------------------------------------------------------ */
function fmtNum(v, digits = 0) {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  return v.toLocaleString("en-US", { maximumFractionDigits: digits });
}

function fmtSignedNum(v, digits = 0) {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  return (v >= 0 ? "+" : "") + fmtNum(v, digits);
}

function fmtPct(v, digits = 1) {
  return v === null || v === undefined ? "–" : v.toFixed(digits) + "%";
}

function fmtCountdown(ms) {
  if (!ms) return "–";
  const s = Math.max(0, Math.round((ms - Date.now()) / 1000));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h > 0 ? `${h}ч ${m}м` : `${m}м`;
}

function fmtClock(ts) {
  if (!ts) return "–";
  return new Date(ts).toLocaleTimeString("ru-RU", { hour12: false });
}

function row(label, valueHtml, valueClass) {
  const cls = valueClass ? ` metric-val ${valueClass}` : " metric-val";
  return `<div class="metric-row"><span class="metric-label">${label}</span>` +
    `<span class="${cls}">${valueHtml}</span></div>`;
}

function block(title, inner, note) {
  return `<div class="metric-block"><div class="metric-title">${title}</div>${inner}` +
    (note ? `<div class="metric-note">${note}</div>` : "") + `</div>`;
}

function takerShareHtml(tr) {
  if (!tr || tr.ratio === null || tr.ratio === undefined) return "–";
  const buyShare = tr.ratio / (1 + tr.ratio) * 100;
  const cls = buyShare >= 50 ? "up" : "down";
  return `<span class="${cls}">${fmtPct(buyShare)}</span> <span class="metric-sub">(${fmtNum(tr.ratio, 2)})</span>`;
}

function renderTakerRatioBlock(mx) {
  const tr = mx.taker_ratio || {};
  const rows = [];
  for (const market of ["spot", "futures"]) {
    for (const w of ["5m", "15m", "1h"]) {
      const v = tr[market] ? tr[market][w] : null;
      const name = market === "spot" ? "Спот" : "Фьючерс";
      rows.push(row(`${name} ${w}`, takerShareHtml(tr[market] ? tr[market][w] : null)));
    }
  }
  return block("Лонги/Шорты (тейкеры)", rows.join(""),
    "доля агрессивных покупок в объёме за окно");
}

function renderVelocityBlock(mx) {
  const cv = mx.x_velocity || {};
  const rows = [];
  for (const market of ["spot", "futures"]) {
    for (const w of ["5m", "15m"]) {
      const v = cv[market] ? cv[market][w] : null;
      const dpm = v ? fmtSignedNum(v.delta_per_min, 0) : "–";
      const cls = v && v.delta_per_min > 0 ? "up" : v && v.delta_per_min < 0 ? "down" : "";
      rows.push(row(`${market === "spot" ? "Спот" : "Фьючерс"} ${w}`, dpm, cls));
    }
  }
  return block("Скорость X (USDT/мин)", rows.join(""));
}

function renderDealerBlock(mx) {
  const rp = mx.dealer || {};
  const rows = [];
  for (const w of ["5m", "15m", "1h"]) {
    const v = rp[w];
    const val = v && v.dealer_share_pct !== null && v.dealer_share_pct !== undefined
      ? fmtPct(v.dealer_share_pct) : "–";
    rows.push(row(w, val));
  }
  return block("Доля дилеров", rows.join(""),
    "объём без сделок дилеров / общий объём фьючерса");
}

function renderSmaBlock(mx) {
  const v = mx.sma || {};
  const dev = v.deviation_pct;
  const cls = dev === null || dev === undefined ? "" : dev >= 0 ? "up" : "down";
  return block("SMA (с начала суток)",
    row("SMA", fmtNum(v.sma, 1)) +
    row("Цена", fmtNum(v.price, 1)) +
    row("Отклонение", fmtPct(dev, 2), cls));
}

function renderDeltaDivBlock(mx) {
  const dd = mx.delta_divergence || {};
  const rows = [];
  for (const w of ["15m", "1h"]) {
    const v = dd[w];
    if (!v) { rows.push(row(w, "–")); continue; }
    const cls = v.spread_quote > 0 ? "up" : v.spread_quote < 0 ? "down" : "";
    rows.push(row(w, fmtSignedNum(v.spread_quote, 0), cls));
  }
  return block("Δ Дельта: фьючерс − спот", rows.join(""),
    "перевес агрессии фьючерса над спотом, USDT");
}

function renderPositioningBlock(mx) {
  const p = mx.positioning || {};
  const q = p.quadrant || "neutral";
  const cls = q === "new_longs" || q === "shorts_closing" ? "up" :
    q === "new_shorts" || q === "longs_closing" ? "down" : "";
  return block("Позиционирование (Δ×ΔDemand, 15м)",
    row("Состояние", QUADRANT_LABELS[q] || q, cls) +
    row("Δ дельта", fmtSignedNum(p.delta_quote, 0)) +
    row("Δ Demand (BTC)", fmtSignedNum(p.demand_change_base, 0)));
}

function renderTurnoverBlock(mx) {
  const t = mx.turnover || {};
  const rows = [];
  for (const w of ["5m", "15m", "1h"]) {
    rows.push(row(w, fmtPct(t[w], 2)));
  }
  return block("Оборот (% от Demand)", rows.join(""));
}

function renderCommissionBlock(mx) {
  const f = mx.commission;
  if (!f) return block("Commission", row("Статус", "нет данных"));
  const rate = f.current_rate === null || f.current_rate === undefined
    ? "–" : (f.current_rate * 100).toFixed(4) + "%";
  const cls = f.current_rate === null || f.current_rate === undefined ? ""
    : f.current_rate >= 0 ? "up" : "down";
  return block("Commission (фьючерс)",
    row("Текущая ставка", rate, cls) +
    row("До выплаты", fmtCountdown(f.next_commission_time_ms)) +
    row("Прошлая ставка", f.last_rate === null || f.last_rate === undefined
      ? "–" : (f.last_rate * 100).toFixed(4) + "%"));
}

function renderLsBlock(mx) {
  const ls = mx.ls_ratios;
  if (!ls) return block("Long/Short", row("Статус", "нет данных"));
  const names = {
    global_account: "Глоб. (аккаунты)",
    top_position: "Топ-трейдеры (позиции)",
    taker: "Тейкеры",
  };
  const rows = [];
  for (const kind of Object.keys(names)) {
    const v = ls[kind] ? ls[kind].latest : null;
    const ratio = v ? fmtNum(v.ratio, 2) : "–";
    const l = v && v.long_pct !== null && v.long_pct !== undefined ? fmtPct(v.long_pct) : "–";
    const cls = v && v.long_pct !== null ? (v.long_pct >= 50 ? "up" : "down") : "";
    rows.push(row(names[kind], `${ratio} <span class="metric-sub">L ${l}</span>`, cls));
  }
  return block("Long/Short", rows.join(""), "срезы 5м");
}

function renderDivergenceBlock(mx) {
  const signals = mx.divergence_signals ? mx.divergence_signals.futures : [];
  let inner;
  if (!signals.length) {
    inner = row("Активных сигналов", "0");
  } else {
    inner = signals.map((s) => {
      const cls = s.kind === "bullish" ? "up" : "down";
      return row(SIGNAL_LABELS[s.kind] || s.kind,
        `${fmtClock(s.bar_time_ms)} <span class="metric-sub">@ ${fmtNum(s.price, 0)}</span>`, cls);
    }).join("");
  }
  return block("Дивергенция цена/X", inner,
    "экстремум цены без подтверждения X, окно 60м");
}

function renderWhaleBlock(mx) {
  const wh = mx.whale || {};
  const rows = [];
  for (const market of ["spot", "futures"]) {
    const w = wh[market] || {};
    const prints = w.prints || [];
    if (!prints.length) {
      rows.push(row(market === "spot" ? "Спот" : "Фьючерс",
        `<span class="metric-sub">порог ${fmtNum(w.threshold_quote)} или нет принтов</span>`));
      continue;
    }
    const latest = prints.slice(-3).reverse();
    for (const p of latest) {
      const cls = p.side === "buy" ? "up" : "down";
      rows.push(row(`${market === "spot" ? "Спот" : "Фьючерс"} ${fmtClock(p.t_ms)}`,
        `${fmtSignedNum(p.side === "buy" ? p.quote : -p.quote, 0)}`, cls));
    }
  }
  return block("Крупные сделки", `<div class="metric-feed">${rows.join("")}</div>`,
    "порог настраивается оператором");
}

function renderLiquidationsBlock(mx) {
  const lq = mx.liquidations || {};
  const windows = lq.windows || {};
  const rows = [];
  for (const w of ["5m", "15m", "1h"]) {
    const v = windows[w] || {};
    const sell = v.sell_quote, buy = v.buy_quote;
    const total = (sell || 0) + (buy || 0);
    const val = total > 0
      ? `<span class="down">${fmtNum(sell || 0)}</span> / <span class="up">${fmtNum(buy || 0)}</span>`
      : "–";
    rows.push(row(w, val));
  }
  const feed = (lq.recent || []).slice(-8).reverse().map((e) => {
    const cls = e.side === "SELL" ? "down" : "up";
    const kind = e.side === "SELL" ? "лонг" : "шорт";
    return row(`${fmtClock(e.t_ms)} ${kind}`,
      `${fmtNum(e.quote, 0)} @ ${fmtNum(e.price, 0)}`, cls);
  }).join("");
  const statusNote = `статус: ${lq.status || "–"}`;
  return block("Ликвидации (шорт / лонг ликвид.)", rows.join("") +
    (feed ? `<div class="metric-feed">${feed}</div>` : ""), statusNote);
}

function renderMetrics(mx) {
  if (!mx) return;
  $("mx-col-flow").innerHTML =
    renderTakerRatioBlock(mx) + renderVelocityBlock(mx) + renderDealerBlock(mx) + renderSmaBlock(mx);
  $("mx-col-pos").innerHTML =
    renderDeltaDivBlock(mx) + renderPositioningBlock(mx) + renderTurnoverBlock(mx) +
    renderCommissionBlock(mx) + renderLsBlock(mx);
  $("mx-col-events").innerHTML =
    renderDivergenceBlock(mx) + renderWhaleBlock(mx) + renderLiquidationsBlock(mx);
  setChipLIQ(mx.liquidations);
  applyDivergenceMarkers(mx);
}

async function fetchMetrics() {
  try {
    const resp = await fetch("/api/v1/metrics");
    const data = await resp.json();
    if (data.error) return;
    state.metrics = data;
    renderMetrics(data);
  } catch (_) { /* transient — next tick retries */ }
}

function applyDivergenceMarkers(mx) {
  const signals = mx.divergence_signals ? mx.divergence_signals.futures : [];
  const markers = signals.map((s) => ({
    time: Math.floor(s.bar_time_ms / 1000),
    position: s.kind === "bearish" ? "aboveBar" : "belowBar",
    color: s.kind === "bearish" ? COLORS.down : COLORS.up,
    shape: s.kind === "bearish" ? "arrowDown" : "arrowUp",
    text: s.kind === "bearish" ? "X bear" : "X bull",
  }));
  // whale prints as circle markers on the price pane
  const wh = (mx.whale || {}).futures || {};
  for (const p of wh.prints || []) {
    markers.push({
      time: Math.floor(p.t_ms / 1000),
      position: p.side === "buy" ? "belowBar" : "aboveBar",
      color: p.side === "buy" ? COLORS.up : COLORS.down,
      shape: "circle",
      text: `K ${Math.round(p.quote / 1000)}k`,
    });
  }
  markers.sort((a, b) => a.time - b.time);
  state.divergenceMarkers = markers;
  // applied (and re-applied after every setData) via state.seriesMarkers
  if (state.seriesMarkers) {
    try { state.seriesMarkers.setMarkers(state.divergenceMarkers); } catch (_) { /* none */ }
  }
}

function setChipLIQ(lq) {
  const el = $("chip-liq");
  const status = lq ? lq.status : "disabled";
  if (!lq || status === "disabled") { el.className = "chip"; return; }
  if (status === "connected") el.className = "chip ok";
  else if (status === "reconnecting") el.className = "chip warn";
  else if (status === "error" || status === "disconnected") el.className = "chip bad";
  else el.className = "chip warn";
}

/* ------------------------------------------------------------------ */
/* drawing tools: vertical lines, horizontal lines, measurement        */
/* ------------------------------------------------------------------ */
const DRAWINGS_KEY = "dash.drawings.v1";
const DRAW_COLOR = "#c3c2b7";
const DRAW_HIT_PX = 7;
const DRAW_DEBUG = new URLSearchParams(location.search).has("debug");

function drawLog(...args) {
  if (DRAW_DEBUG) console.log("[draw]", ...args);
}

const state_draw = {
  tool: null,        // null | "v" | "h" | "m"
  vlines: [],        // [{t: seconds}]
  hlines: [],        // [{price, ref}]  ref = LWC price line handle
  measure: null,     // {t1, p1, t2, p2} | null
  draft: null,       // measurement being dragged
  primitives: [],    // attached primitives, for requestUpdate repaints
};

function loadDrawings() {
  try {
    const saved = JSON.parse(localStorage.getItem(DRAWINGS_KEY) || "null");
    if (saved && saved.v === 1) {
      state_draw.vlines = (saved.vlines || []).filter(
        (v) => v && Number.isFinite(v.t) && v.t > 0
      );
      state_draw.hlines = (saved.hlines || [])
        .filter((h) => h && Number.isFinite(h.price))
        .map((h) => ({ price: h.price, ref: null }));
    }
  } catch (_) { /* no persisted drawings */ }
}

function saveDrawings() {
  try {
    localStorage.setItem(DRAWINGS_KEY, JSON.stringify({
      v: 1,
      vlines: state_draw.vlines,
      hlines: state_draw.hlines.map((h) => ({ price: h.price })),
    }));
  } catch (_) { /* storage unavailable */ }
}

function triggerRepaint() {
  // the primitive's own requestUpdate (from attached()) is the only reliable
  // way to invalidate LWC's view cache — applyOptions({}) is a no-op there
  for (const p of state_draw.primitives) {
    try { p._requestUpdate?.(); } catch (_) { /* detached */ }
  }
}

/* One primitive per pane: draws persisted vertical lines, the measurement
   rectangle (vertical extent on every pane) and, on the price pane, the
   measurement labels. */
function makeDrawPrimitive(isPricePane) {
  const paneView = {
    renderer: () => ({
      draw: (target) => {
        target.useBitmapCoordinateSpace((scope) => {
            const ctx = scope.context;
            const H = scope.height * scope.verticalPixelRatio;
            const ts = state.chart ? state.chart.timeScale() : null;
            if (!ts) return;
            const xOf = (tSec) => ts.timeToCoordinate(tSec);
            ctx.save();
            ctx.lineWidth = scope.horizontalPixelRatio;
            ctx.strokeStyle = DRAW_COLOR;
            ctx.setLineDash([4 * scope.horizontalPixelRatio, 4 * scope.horizontalPixelRatio]);

            const xs = [];
            for (const v of state_draw.vlines) {
              const x = xOf(v.t);
              if (x === null) continue;
              xs.push(x * scope.horizontalPixelRatio);
            }
            let x1 = null, x2 = null;
            if (state_draw.measure) {
              const a = xOf(state_draw.measure.t1);
              const b = xOf(state_draw.measure.t2);
              if (a !== null && b !== null) { x1 = a * scope.horizontalPixelRatio; x2 = b * scope.horizontalPixelRatio; }
            }
            if (state_draw.draft) {
              const a = xOf(state_draw.draft.t1);
              const b = xOf(state_draw.draft.t2);
              if (a !== null && b !== null) { x1 = a * scope.horizontalPixelRatio; x2 = b * scope.horizontalPixelRatio; }
            }

            for (const px of xs) {
              ctx.beginPath(); ctx.moveTo(px, 0); ctx.lineTo(px, H); ctx.stroke();
            }
            if (x1 !== null && x2 !== null) {
              const left = Math.min(x1, x2), width = Math.abs(x2 - x1);
              ctx.fillStyle = "rgba(57, 135, 229, 0.10)";
              ctx.fillRect(left, 0, width, H);
              ctx.strokeStyle = "rgba(57, 135, 229, 0.55)";
              ctx.beginPath();
              ctx.moveTo(x1, 0); ctx.lineTo(x1, H);
              ctx.moveTo(x2, 0); ctx.lineTo(x2, H);
              ctx.stroke();
              if (isPricePane && (state_draw.measure || state_draw.draft)) {
                const m = state_draw.measure || state_draw.draft;
                const s = state.series ? state.series.candle : null;
                if (s) {
                  const y1 = s.priceToCoordinate(m.p1);
                  const y2 = s.priceToCoordinate(m.p2);
                  if (y1 !== null && y2 !== null) {
                    const ya = y1 * scope.verticalPixelRatio;
                    const yb = y2 * scope.verticalPixelRatio;
                    const top = Math.min(ya, yb), hgt = Math.abs(yb - ya);
                    ctx.fillStyle = "rgba(57, 135, 229, 0.18)";
                    ctx.fillRect(left, top, width, hgt);
                    ctx.strokeStyle = "rgba(57, 135, 229, 0.8)";
                    ctx.strokeRect(left, top, width, hgt);
                  }
                }
              }
            }
            ctx.restore();
          });
      },
    }),
  };
  const paneViewsList = [paneView]; // stable identity lets LWC cache views
  const primitive = {
    // LWC calls these as METHODS on the primitive (paneViews?.() etc.)
    paneViews: () => paneViewsList,
    updateAllViews: () => {},
    attached({ requestUpdate }) { primitive._requestUpdate = requestUpdate; },
    detached() { primitive._requestUpdate = null; },
  };
  return primitive;
}

function measureTipHtml(m) {
  const dPrice = m.p2 - m.p1;
  const pct = m.p1 !== 0 ? dPrice / m.p1 * 100 : 0;
  const dMs = (m.t2 - m.t1) * 1000;
  const mins = Math.round(dMs / 60000);
  const dur = mins >= 120 ? `${(mins / 60).toFixed(1)}ч` : `${mins}м`;
  const cls = dPrice >= 0 ? "value-up" : "value-down";
  return `<span class="${cls}">${dur} · ${fmtSignedNum(dPrice, 1)} (${fmtSignedNum(pct, 2)}%)</span>`;
}

function showTip(e, html) {
  const rect = $("chart").getBoundingClientRect();
  let tip = $("measure-tip");
  if (!tip) {
    tip = document.createElement("div");
    tip.id = "measure-tip";
    $("chart").appendChild(tip);
  }
  tip.style.left = `${Math.min(e.clientX - rect.left + 12, rect.width - 180)}px`;
  tip.style.top = `${Math.max(e.clientY - rect.top - 30, 4)}px`;
  tip.innerHTML = html;
}

function showMeasureTip(e, m) {
  showTip(e, measureTipHtml(m));
}

function flashTip(e, html, ms = 1500) {
  showTip(e, html);
  clearTimeout(flashTip._t);
  flashTip._t = setTimeout(() => { hideMeasureTip(); }, ms);
}

function hideMeasureTip() {
  const tip = $("measure-tip");
  if (tip) tip.remove();
}

function chartPoint(e) {
  const rect = $("chart").getBoundingClientRect();
  return { x: e.clientX - rect.left, y: e.clientY - rect.top };
}

function timeAtX(x) {
  try { return state.chart.timeScale().coordinateToTime(x); } catch (_) { return undefined; }
}

/* h-lines and the measurement live on the candle series (pane 0). Series
   coordinate APIs take pane-relative y; chart-relative y (the click space)
   equals pane-0 y only inside pane 0 — panes stack top-down. Outside the
   price pane return null instead of an extrapolated wrong price. */
function pricePaneY(y) {
  try {
    const h = state.chart.panes()[0].getHeight();
    return y >= 0 && y <= h ? y : null;
  } catch (_) { return null; }
}

function priceAtY(y) {
  const py = pricePaneY(y);
  if (py === null) return null;
  try { return state.series.candle.coordinateToPrice(py); } catch (_) { return null; }
}

function setDrawTool(tool) {
  state_draw.tool = state_draw.tool === tool ? null : tool;
  for (const id of ["draw-v", "draw-h", "draw-m"]) {
    $(id).classList.toggle("active", state_draw.tool === id.slice(5));
  }
  $("chart").style.cursor = state_draw.tool ? "crosshair" : "";
  // while a tool is active LWC must not treat mouse drags as pan/zoom
  const interacting = state_draw.tool !== null;
  try {
    state.chart.applyOptions({
      handleScroll: !interacting,
      handleScale: !interacting,
    });
  } catch (_) { /* chart gone */ }
  drawLog("tool:", state_draw.tool);
}

function reattachDrawings() {
  if (!state.series) return;
  state_draw.primitives = [];
  // vertical lines + measurement live on primitives attached per pane
  // (old series were removed in buildSeries, so their primitives are gone)
  for (const [name, isPricePane] of [
    ["candle", true], ["spotX", false], ["futX", false], ["demand", false],
  ]) {
    try {
      const prim = makeDrawPrimitive(isPricePane);
      state.series[name].attachPrimitive(prim);
      state_draw.primitives.push(prim);
    } catch (_) { /* api absent */ }
  }
  // horizontal lines are native price lines
  const candle = state.series.candle;
  for (const h of state_draw.hlines) {
    try {
      h.ref = candle.createPriceLine({
        price: h.price, color: DRAW_COLOR, lineWidth: 1,
        lineStyle: 2 /* dashed */, axisLabelVisible: true, title: "",
      });
    } catch (_) { /* series gone */ }
  }
}

function removeHlineNear(y) {
  const s = state.series ? state.series.candle : null;
  if (!s) return false;
  if (pricePaneY(y) === null) return false; // h-lines live in the price pane only
  for (let i = 0; i < state_draw.hlines.length; i++) {
    const py = s.priceToCoordinate(state_draw.hlines[i].price);
    if (py !== null && Math.abs(py - y) <= DRAW_HIT_PX) {
      try { s.removePriceLine(state_draw.hlines[i].ref); } catch (_) { /* gone */ }
      state_draw.hlines.splice(i, 1);
      saveDrawings();
      triggerRepaint();
      return true;
    }
  }
  return false;
}

function removeVlineNear(x) {
  const ts = state.chart.timeScale();
  for (let i = 0; i < state_draw.vlines.length; i++) {
    const px = ts.timeToCoordinate(state_draw.vlines[i].t);
    if (px !== null && Math.abs(px - x) <= DRAW_HIT_PX) {
      state_draw.vlines.splice(i, 1);
      saveDrawings();
      triggerRepaint();
      return true;
    }
  }
  return false;
}

function clearDrawings() {
  const s = state.series ? state.series.candle : null;
  for (const h of state_draw.hlines) {
    try { s.removePriceLine(h.ref); } catch (_) { /* gone */ }
  }
  state_draw.hlines = [];
  state_draw.vlines = [];
  state_draw.measure = null;
  hideMeasureTip();
  saveDrawings();
  triggerRepaint();
}

function bindDrawTools() {
  $("draw-v").addEventListener("click", () => setDrawTool("v"));
  $("draw-h").addEventListener("click", () => setDrawTool("h"));
  $("draw-m").addEventListener("click", () => setDrawTool("m"));
  $("draw-clear").addEventListener("click", clearDrawings);
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      state_draw.tool = null;
      state_draw.measure = null;
      state_draw.draft = null;
      hideMeasureTip();
      setDrawTool(null);
      triggerRepaint();
    }
  });

  const chartEl = $("chart");
  chartEl.addEventListener("click", (e) => {
    const { x, y } = chartPoint(e);
    if (state_draw.tool === "v") {
      const t = timeAtX(x);
      drawLog("v-click: x=", x, "-> t=", t);
      if (t !== undefined && t !== null) {
        state_draw.vlines.push({ t });
        saveDrawings();
        triggerRepaint();
      } else {
        flashTip(e, "<span class=\"metric-sub\">здесь нет данных — кликните по области графика</span>");
      }
      return;
    }
    if (state_draw.tool === "h") {
      const price = priceAtY(y);
      drawLog("h-click: y=", y, "-> price=", price);
      if (price !== null) {
        const h = { price, ref: null };
        try {
          h.ref = state.series.candle.createPriceLine({
            price, color: DRAW_COLOR, lineWidth: 1, lineStyle: 2,
            axisLabelVisible: true, title: "",
          });
          state_draw.hlines.push(h);
          saveDrawings();
        } catch (_) { /* series gone */ }
      } else {
        flashTip(e, "<span class=\"metric-sub\">горизонтальная линия ставится кликом по ценовой (верхней) панели</span>");
      }
      return;
    }
    // dismiss a finished measurement — but only with NO tool active: after
    // a measurement mouseup the browser still fires `click`, and dismissing
    // here would erase the fresh measurement instantly
    if (state_draw.measure && state_draw.tool === null) {
      state_draw.measure = null;
      hideMeasureTip();
      triggerRepaint();
    }
  });

  chartEl.addEventListener("contextmenu", (e) => {
    const { x, y } = chartPoint(e);
    if (removeHlineNear(y) || removeVlineNear(x)) e.preventDefault();
  });

  chartEl.addEventListener("mousedown", (e) => {
    if (state_draw.tool !== "m" || e.button !== 0) return;
    const { x, y } = chartPoint(e);
    const t = timeAtX(x), p = priceAtY(y);
    if (t === undefined || t === null || p === null) {
      flashTip(e, "<span class=\"metric-sub\">замер: потяните по ценовой (верхней) панели в области данных</span>");
      return;
    }
    state_draw.draft = { t1: t, p1: p, t2: t, p2: p };
    state_draw.measure = null; // a new drag replaces the previous measurement
    hideMeasureTip();
    e.preventDefault();
  });

  chartEl.addEventListener("mousemove", (e) => {
    if (!state_draw.draft) return;
    const { x, y } = chartPoint(e);
    const t = timeAtX(x), p = priceAtY(y);
    drawLog("m-move: x=", x, "t=", t, "price=", p);
    if (t === undefined || t === null || p === null) return;
    state_draw.draft.t2 = t;
    state_draw.draft.p2 = p;
    triggerRepaint();
    showMeasureTip(e, state_draw.draft);
  });

  window.addEventListener("mouseup", (e) => {
    if (!state_draw.draft) return;
    const { x, y } = chartPoint(e);
    const t = timeAtX(x), p = priceAtY(y);
    if (t !== undefined && t !== null && p !== null) {
      state_draw.draft.t2 = t;
      state_draw.draft.p2 = p;
    }
    const d = state_draw.draft;
    if (d && (d.t1 !== d.t2 || d.p1 !== d.p2)) {
      state_draw.measure = d;
    } else {
      state_draw.measure = null;
      hideMeasureTip();
    }
    state_draw.draft = null;
    triggerRepaint();
    if (state_draw.measure) showMeasureTip(e, state_draw.measure);
  });
}

/* ------------------------------------------------------------------ */
/* controls                                                           */
/* ------------------------------------------------------------------ */
function onSettingChanged(key, value) {
  state[key] = value;
  saveSettings();
  if (key === "demandUnit") {
    buildSeries();   // color switch
    applyData();
    return;
  }
  if (key === "display") {
    buildSeries();   // line <-> histogram series type swap
    applyData();
    return;
  }
  // range / interval / anchor change: the merged windows are only valid for
  // the settings they were fetched with — reset and reload
  resetData();
  fetchTrailing();
}

function bindControls() {
  const groups = ["ctl-range", "ctl-interval", "ctl-anchor", "ctl-display", "ctl-demandunit"];
  const keyByGroup = {
    "ctl-range": "range", "ctl-interval": "interval", "ctl-anchor": "anchor",
    "ctl-display": "display", "ctl-demandunit": "demandUnit",
  };
  for (const id of groups) {
    $(id).addEventListener("click", (ev) => {
      const btn = ev.target.closest("button");
      if (!btn) return;
      $(id).querySelectorAll("button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      onSettingChanged(keyByGroup[id], btn.dataset.v);
    });
  }
  $("jump-go").addEventListener("click", () => {
    const v = $("jump-input").value;
    if (!v) return;
    const ms = new Date(v).getTime();
    if (!Number.isFinite(ms)) { showBanner("Invalid jump date", true); return; }
    jumpTo(ms);
  });
  $("jump-now").addEventListener("click", () => {
    try { state.chart.timeScale().scrollToRealTime(); } catch (_) { /* empty chart */ }
  });
  $("autoscale-btn").addEventListener("click", autoScaleAll);
}

document.addEventListener("DOMContentLoaded", async () => {
  const anchorFromStorage = restoreSettings();
  loadDrawings(); // drawings must exist before the first buildSeries attaches them
  await loadConfig();
  // no saved anchor -> operator's configured default from .env
  if (!anchorFromStorage && state.cfgDefaultAnchor) {
    state.anchor = state.cfgDefaultAnchor;
  }
  try {
    createChart();
  } catch (e) {
    state.renderError = "Chart init error: " + e.message;
    console.error(e);
  }
  buildLegend();
  createMetricsChart();
  syncControls();
  bindControls();
  bindDrawTools();
  fetchTrailing();
  // restore the saved viewport once the first data lands
  setTimeout(restoreView, 300);
  connectLive();
  setInterval(fetchTrailing, 60000);
  setInterval(fetchMetrics, METRICS_FETCH_MS);
  fetchMetrics();
});
