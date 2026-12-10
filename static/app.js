"use strict";

const PALETTE = ["#38bdf8", "#fb923c", "#34d399", "#a78bfa", "#f472b6", "#facc15"];
const LIGHT_PALETTE = ["#0284c7", "#ea580c", "#059669", "#7c3aed", "#db2777", "#ca8a04"];

const state = {
  unit: localStorage.getItem("ag-unit") || "F",
  theme: localStorage.getItem("ag-theme") || "auto",
  range: localStorage.getItem("ag-range") || "24h",
  sensorFilter: "all",
  live: null,
  history: null,
  hoverTs: null,
  deferredInstall: null,
};

const els = {
  dot: document.querySelector("#status-dot"),
  connection: document.querySelector("#connection"),
  sensors: document.querySelector("#sensors"),
  receivers: document.querySelector("#receivers"),
  receiverSummary: document.querySelector("#receiver-summary"),
  themeToggle: document.querySelector("#theme-toggle"),
  themeIcon: document.querySelector("#theme-icon"),
  themeLabel: document.querySelector("#theme-label"),
  installBtn: document.querySelector("#install-btn"),
  refreshBtn: document.querySelector("#refresh-btn"),
  rangeGroup: document.querySelector("#range-group"),
  sensorFilters: document.querySelector("#sensor-filters"),
  hoverBar: document.querySelector("#hover-bar"),
  tempChart: document.querySelector("#temp-chart"),
  humChart: document.querySelector("#hum-chart"),
  tempLegend: document.querySelector("#temp-legend"),
  humLegend: document.querySelector("#hum-legend"),
  chartSubtitle: document.querySelector("#chart-subtitle"),
  statsGrid: document.querySelector("#stats-grid"),
  historyMeta: document.querySelector("#history-meta"),
  historyBody: document.querySelector("#history-body"),
  csvDownload: document.querySelector("#csv-download"),
  metaThemeColor: document.querySelector("#meta-theme-color"),
};

const fmtShortTime = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
const fmtMonthDay = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });
const fmtDateTime = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const fmtFullTime = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

function isDarkTheme() {
  if (state.theme === "dark") return true;
  if (state.theme === "light") return false;
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}

function seriesColor(index) {
  const arr = isDarkTheme() ? PALETTE : LIGHT_PALETTE;
  return arr[index % arr.length];
}

function toDisplayTemp(c) {
  if (!Number.isFinite(c)) return NaN;
  return state.unit === "F" ? c * 9 / 5 + 32 : c;
}

function formatTemp(c, digits = 1) {
  const v = toDisplayTemp(c);
  return Number.isFinite(v) ? `${v.toFixed(digits)}°${state.unit}` : "—";
}

function formatAltTemp(c) {
  if (!Number.isFinite(c)) return "";
  if (state.unit === "F") return `${c.toFixed(1)} °C`;
  return `${(c * 9 / 5 + 32).toFixed(1)} °F`;
}

function formatDeltaTemp(deltaC) {
  if (!Number.isFinite(deltaC)) return null;
  const v = state.unit === "F" ? deltaC * 9 / 5 : deltaC;
  if (Math.abs(v) < 0.05) return { text: "0.0°", cls: "" };
  const sign = v > 0 ? "+" : "";
  return { text: `${sign}${v.toFixed(1)}°`, cls: v > 0 ? "up" : "down" };
}

function relativeTime(isoOrSec) {
  if (isoOrSec == null) return "never";
  const ms = typeof isoOrSec === "number" ? (isoOrSec < 1e11 ? isoOrSec * 1000 : isoOrSec) : Date.parse(isoOrSec);
  if (!Number.isFinite(ms)) return "unknown";
  const diffSec = Math.max(0, Math.round((Date.now() - ms) / 1000));
  if (diffSec < 15) return "just now";
  if (diffSec < 60) return `${diffSec}s ago`;
  const min = Math.round(diffSec / 60);
  if (min < 60) return `${min}m ago`;
  const hr = Math.round(min / 60);
  if (hr < 48) return `${hr}h ago`;
  return `${Math.round(hr / 24)}d ago`;
}

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null) continue;
    if (k === "className") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k === "style") Object.assign(node.style, v);
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children) {
    if (c != null) node.append(typeof c === "string" ? document.createTextNode(c) : c);
  }
  return node;
}

function sensorOrder() {
  if (state.live?.sensors?.length) return state.live.sensors.map((s) => s.id);
  if (state.history?.sensors) return Object.keys(state.history.sensors);
  return [];
}

function visibleSensorIds() {
  const all = sensorOrder();
  if (state.sensorFilter === "all") return all;
  return all.filter((id) => id === state.sensorFilter);
}

/* Theme & Unit Controls */
function applyTheme() {
  document.documentElement.setAttribute("data-theme", state.theme);
  localStorage.setItem("ag-theme", state.theme);
  const dark = isDarkTheme();
  if (els.metaThemeColor) els.metaThemeColor.setAttribute("content", dark ? "#0b1120" : "#f1f5f9");
  const label = state.theme === "auto" ? "Auto" : state.theme === "dark" ? "Dark" : "Light";
  els.themeLabel.textContent = label;
  const svgIcon =
    state.theme === "dark"
      ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 12.79A9 9 0 1 1 11.21 3a7 7 0 0 0 9.79 9.79z"/></svg>'
      : state.theme === "light"
      ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32 1.41-1.41"/></svg>'
      : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><path d="M12 3v18a9 9 0 0 0 0-18z" fill="currentColor" stroke="none"/></svg>';
  els.themeIcon.innerHTML = svgIcon;
  renderAll();
}

function applyUnit() {
  localStorage.setItem("ag-unit", state.unit);
  document.querySelectorAll("[data-unit]").forEach((btn) => {
    const active = btn.dataset.unit === state.unit;
    btn.setAttribute("aria-pressed", String(active));
    btn.classList.toggle("active", active);
  });
  renderAll();
}

function applyRange(newRange, fetchNow = true) {
  state.range = newRange;
  localStorage.setItem("ag-range", newRange);
  els.rangeGroup.querySelectorAll("[data-range]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.range === newRange);
  });
  updateCsvHref();
  if (fetchNow) loadHistory();
}

function updateCsvHref() {
  const params = new URLSearchParams({ range: state.range });
  if (state.sensorFilter !== "all") params.set("sensor", state.sensorFilter);
  els.csvDownload.href = `/api/history.csv?${params.toString()}`;
}

/* Render Live Sensor Cards */
function renderSensors() {
  const sensors = state.live?.sensors || [];
  if (!sensors.length) {
    els.sensors.replaceChildren(el("div", { className: "card skeleton", text: "No sensors configured" }));
    return;
  }
  const order = sensorOrder();
  const cards = sensors.map((sensor) => {
    const idx = order.indexOf(sensor.id);
    const color = seriesColor(idx >= 0 ? idx : 0);
    const hasTemp = Number.isFinite(sensor.temperature);
    const hasHum = Number.isFinite(sensor.humidity);
    const hasBat = Number.isFinite(sensor.battery);
    const hSensor = state.history?.sensors?.[sensor.id];
    const stats = hSensor?.stats || {};
    const tDelta = formatDeltaTemp(stats.temp_delta);

    const batPill = el("span", {
      className: `pill ${hasBat && sensor.battery <= 20 ? "warn" : "good"}`,
      text: hasBat ? `${Math.round(sensor.battery)}% bat` : "Bat —",
    });

    const tempSub = el("div", { className: "metric-sub" }, hasTemp ? formatAltTemp(sensor.temperature) : "Waiting for poll");
    if (tDelta) {
      tempSub.append(el("span", { className: `delta ${tDelta.cls}`, text: `${tDelta.text} (${state.range.toUpperCase()})` }));
    }

    const humSub = el("div", { className: "metric-sub" });
    if (Number.isFinite(stats.hum_delta)) {
      const hd = stats.hum_delta;
      const sign = hd > 0 ? "+" : "";
      humSub.append(el("span", { className: "delta", text: `${sign}${hd.toFixed(1)}% (${state.range.toUpperCase()})` }));
    } else {
      humSub.textContent = "Relative humidity";
    }

    const summary = el(
      "div",
      { className: "card-summary" },
      el("div", {}, el("span", { text: `${state.range.toUpperCase()} Low` }), el("strong", { text: formatTemp(stats.temp_min) })),
      el("div", {}, el("span", { text: `${state.range.toUpperCase()} Avg` }), el("strong", { text: formatTemp(stats.temp_avg) })),
      el("div", {}, el("span", { text: `${state.range.toUpperCase()} High` }), el("strong", { text: formatTemp(stats.temp_max) })),
    );

    const age = relativeTime(sensor.updated_at);
    const via = sensor.source ? `via ${sensor.source}` : "";

    return el(
      "article",
      { className: "card sensor-card", style: { "--series-color": color } },
      el(
        "div",
        { className: "sensor-top" },
        el("div", { className: "sensor-name" }, el("span", { className: "series-dot" }), el("h3", { text: sensor.label || sensor.id })),
        batPill,
      ),
      el(
        "div",
        { className: "metrics-row" },
        el(
          "div",
          {},
          el("div", { className: "metric-label", text: "Temperature" }),
          el("div", {
            className: `metric-value ${hasTemp ? "" : "unavailable"}`,
            text: hasTemp ? formatTemp(sensor.temperature) : "Unavailable",
          }),
          tempSub,
        ),
        el(
          "div",
          {},
          el("div", { className: "metric-label", text: "Humidity" }),
          el("div", {
            className: `metric-value secondary-size ${hasHum ? "" : "unavailable"}`,
            text: hasHum ? `${sensor.humidity.toFixed(1)}%` : "Unavailable",
          }),
          humSub,
        ),
      ),
      summary,
      el(
        "div",
        { className: "card-foot" },
        el("span", { text: sensor.updated_at ? `Updated ${age}` : "Waiting for first reading" }),
        el("span", { text: via }),
      ),
    );
  });
  els.sensors.replaceChildren(...cards);
}

/* Sensor Filter Chips */
function renderFilterChips() {
  const order = sensorOrder();
  const labels = new Map((state.live?.sensors || []).map((s) => [s.id, s.label || s.id]));
  const chips = [
    el("button", {
      type: "button",
      className: `chip ${state.sensorFilter === "all" ? "active" : ""}`,
      text: "All",
      onclick: () => {
        state.sensorFilter = "all";
        updateCsvHref();
        renderAll();
      },
    }),
  ];
  order.forEach((sid, i) => {
    const color = seriesColor(i);
    chips.push(
      el(
        "button",
        {
          type: "button",
          className: `chip ${state.sensorFilter === sid ? "active" : ""}`,
          onclick: () => {
            state.sensorFilter = state.sensorFilter === sid ? "all" : sid;
            updateCsvHref();
            renderAll();
          },
        },
        el("span", { className: "series-dot", style: { background: color } }),
        labels.get(sid) || sid,
      ),
    );
  });
  els.sensorFilters.replaceChildren(...chips);
}

/* Interactive HiDPI Canvas Chart */
const chartMeta = new Map();

function drawChart(canvas, metric) {
  const wrap = canvas.parentElement;
  const width = wrap.clientWidth;
  const height = wrap.clientHeight;
  if (width <= 0 || height <= 0) return;

  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
  }
  const ctx = canvas.getContext("2d");
  ctx.save();
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, width, height);

  const styles = getComputedStyle(document.documentElement);
  const gridColor = styles.getPropertyValue("--grid-line").trim();
  const axisColor = styles.getPropertyValue("--axis-text").trim();
  const crosshairColor = styles.getPropertyValue("--crosshair").trim();

  const order = sensorOrder();
  const visible = visibleSensorIds();
  const histSensors = state.history?.sensors || {};

  const seriesList = visible.map((sid) => {
    const idx = order.indexOf(sid);
    const rawPts = histSensors[sid]?.points || [];
    const pts = [];
    for (const p of rawPts) {
      const val = metric === "t" ? toDisplayTemp(p.t) : p.h;
      if (Number.isFinite(val)) pts.push({ ts: p.ts, v: val });
    }
    return { sid, label: histSensors[sid]?.label || sid, color: seriesColor(idx >= 0 ? idx : 0), pts };
  });

  const allPts = seriesList.flatMap((s) => s.pts);
  if (!allPts.length) {
    ctx.fillStyle = axisColor;
    ctx.font = "13px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("Waiting for history readings…", width / 2, height / 2);
    ctx.restore();
    return;
  }

  const pad = { top: 14, right: 14, bottom: 28, left: 48 };
  const plotW = Math.max(10, width - pad.left - pad.right);
  const plotH = Math.max(10, height - pad.top - pad.bottom);

  let minTs = Math.min(...allPts.map((p) => p.ts));
  let maxTs = Math.max(...allPts.map((p) => p.ts));
  if (maxTs <= minTs) {
    minTs -= 300;
    maxTs += 300;
  }

  let minV = Math.min(...allPts.map((p) => p.v));
  let maxV = Math.max(...allPts.map((p) => p.v));
  const minSpan = metric === "t" ? (state.unit === "F" ? 4 : 2) : 6;
  if (maxV - minV < minSpan) {
    const mid = (minV + maxV) / 2;
    minV = mid - minSpan / 2;
    maxV = mid + minSpan / 2;
  } else {
    const margin = (maxV - minV) * 0.12;
    minV -= margin;
    maxV += margin;
  }
  if (metric === "h") {
    minV = Math.max(0, minV);
    maxV = Math.min(100, maxV);
  }

  const xOf = (ts) => pad.left + ((ts - minTs) / (maxTs - minTs)) * plotW;
  const yOf = (v) => pad.top + (1 - (v - minV) / (maxV - minV)) * plotH;

  // Horizontal grid + Y labels
  const yTicks = 4;
  ctx.font = "11px ui-sans-serif, system-ui, sans-serif";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  for (let i = 0; i <= yTicks; i++) {
    const frac = i / yTicks;
    const v = maxV - frac * (maxV - minV);
    const y = pad.top + frac * plotH;
    ctx.strokeStyle = gridColor;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(pad.left, Math.round(y) + 0.5);
    ctx.lineTo(width - pad.right, Math.round(y) + 0.5);
    ctx.stroke();

    ctx.fillStyle = axisColor;
    const label = metric === "t" ? `${v.toFixed(1)}°` : `${Math.round(v)}%`;
    ctx.fillText(label, pad.left - 8, y);
  }

  // X ticks
  const xTicks = width < 480 ? 4 : 6;
  const spanSec = maxTs - minTs;
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  for (let i = 0; i <= xTicks; i++) {
    const frac = i / xTicks;
    const ts = minTs + frac * spanSec;
    const x = pad.left + frac * plotW;
    const d = new Date(ts * 1000);
    const label = spanSec > 36 * 3600 ? fmtMonthDay.format(d) : fmtShortTime.format(d);
    ctx.fillStyle = axisColor;
    const clampedX = Math.max(pad.left + 18, Math.min(width - pad.right - 18, x));
    ctx.fillText(label, clampedX, height - pad.bottom + 8);
  }

  // Gap threshold (don't bridge giant outages > 30 min on short ranges or > 4h on multi-day)
  const gapMax = spanSec > 48 * 3600 ? 6 * 3600 : 45 * 60;

  // Draw area + smooth line per series
  for (const s of seriesList) {
    if (!s.pts.length) continue;
    const segments = [];
    let cur = [s.pts[0]];
    for (let i = 1; i < s.pts.length; i++) {
      if (s.pts[i].ts - s.pts[i - 1].ts > gapMax) {
        segments.push(cur);
        cur = [s.pts[i]];
      } else {
        cur.push(s.pts[i]);
      }
    }
    segments.push(cur);

    for (const seg of segments) {
      if (seg.length === 1) {
        ctx.fillStyle = s.color;
        ctx.beginPath();
        ctx.arc(xOf(seg[0].ts), yOf(seg[0].v), 3, 0, Math.PI * 2);
        ctx.fill();
        continue;
      }

      // Soft vertical area fill
      const grad = ctx.createLinearGradient(0, pad.top, 0, pad.top + plotH);
      grad.addColorStop(0, s.color + "33");
      grad.addColorStop(1, s.color + "00");
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.moveTo(xOf(seg[0].ts), pad.top + plotH);
      for (const p of seg) ctx.lineTo(xOf(p.ts), yOf(p.v));
      ctx.lineTo(xOf(seg[seg.length - 1].ts), pad.top + plotH);
      ctx.closePath();
      ctx.fill();

      // Line stroke
      ctx.strokeStyle = s.color;
      ctx.lineWidth = 2.2;
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(xOf(seg[0].ts), yOf(seg[0].v));
      for (let i = 1; i < seg.length; i++) {
        ctx.lineTo(xOf(seg[i].ts), yOf(seg[i].v));
      }
      ctx.stroke();
    }
  }

  // Hover crosshair + highlight dots
  if (state.hoverTs != null && state.hoverTs >= minTs && state.hoverTs <= maxTs) {
    const hx = xOf(state.hoverTs);
    ctx.strokeStyle = crosshairColor;
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(Math.round(hx) + 0.5, pad.top);
    ctx.lineTo(Math.round(hx) + 0.5, pad.top + plotH);
    ctx.stroke();
    ctx.setLineDash([]);

    for (const s of seriesList) {
      const pt = nearestPoint(s.pts, state.hoverTs);
      if (!pt) continue;
      const px = xOf(pt.ts);
      const py = yOf(pt.v);
      ctx.fillStyle = s.color;
      ctx.beginPath();
      ctx.arc(px, py, 4.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = styles.getPropertyValue("--bg-elev").trim();
      ctx.lineWidth = 2;
      ctx.stroke();
    }
  }

  ctx.restore();
  chartMeta.set(canvas, { pad, plotW, minTs, maxTs });
}

function nearestPoint(pts, targetTs) {
  if (!pts.length) return null;
  let lo = 0;
  let hi = pts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (pts[mid].ts < targetTs) lo = mid + 1;
    else hi = mid;
  }
  const cand = pts[lo];
  if (lo > 0 && Math.abs(pts[lo - 1].ts - targetTs) < Math.abs(cand.ts - targetTs)) {
    return pts[lo - 1];
  }
  return cand;
}

function renderLegends() {
  const order = sensorOrder();
  const visible = visibleSensorIds();
  const hs = state.history?.sensors || {};
  const makeLegend = () =>
    visible.map((sid) => {
      const idx = order.indexOf(sid);
      return el(
        "span",
        { className: "legend-entry" },
        el("span", { className: "series-dot", style: { background: seriesColor(idx >= 0 ? idx : 0) } }),
        hs[sid]?.label || sid,
      );
    });
  els.tempLegend.replaceChildren(...makeLegend());
  els.humLegend.replaceChildren(...makeLegend());
}

function renderHoverBar() {
  const hs = state.history?.sensors || {};
  const order = sensorOrder();
  const visible = visibleSensorIds();

  if (state.hoverTs == null) {
    const totalPts = visible.reduce((sum, sid) => sum + (hs[sid]?.count || 0), 0);
    els.hoverBar.replaceChildren(
      el("span", { className: "muted", text: totalPts ? `${totalPts.toLocaleString()} logged readings in range · Hover or drag chart to inspect` : "No readings recorded in this range yet" }),
    );
    return;
  }

  const items = [];
  let snappedTs = state.hoverTs;
  for (const sid of visible) {
    const pts = hs[sid]?.points || [];
    const pt = nearestPoint(pts, state.hoverTs);
    if (!pt) continue;
    snappedTs = pt.ts;
    const idx = order.indexOf(sid);
    items.push(
      el(
        "span",
        { className: "hover-item" },
        el("span", { className: "series-dot", style: { background: seriesColor(idx >= 0 ? idx : 0) } }),
        el("strong", { text: hs[sid]?.label || sid }),
        ` ${formatTemp(pt.t)} · ${Number.isFinite(pt.h) ? pt.h.toFixed(1) + "%" : "—"}`,
      ),
    );
  }
  els.hoverBar.replaceChildren(
    el("strong", { text: fmtDateTime.format(new Date(snappedTs * 1000)) }),
    el("div", { className: "hover-items" }, ...items),
  );
}

function renderCharts() {
  renderLegends();
  drawChart(els.tempChart, "t");
  drawChart(els.humChart, "h");
  renderHoverBar();
}

function bindChartPointer(canvas) {
  const updateFromClientX = (clientX) => {
    const meta = chartMeta.get(canvas);
    if (!meta) return;
    const rect = canvas.getBoundingClientRect();
    const x = clientX - rect.left;
    const frac = Math.max(0, Math.min(1, (x - meta.pad.left) / meta.plotW));
    state.hoverTs = meta.minTs + frac * (meta.maxTs - meta.minTs);
    renderCharts();
  };

  canvas.addEventListener("pointermove", (e) => {
    if (e.pointerType === "touch" && e.buttons === 0) return;
    updateFromClientX(e.clientX);
  });
  canvas.addEventListener("pointerdown", (e) => {
    updateFromClientX(e.clientX);
  });
  canvas.addEventListener("pointerleave", () => {
    state.hoverTs = null;
    renderCharts();
  });
}

/* History Stats + Table */
function renderHistory() {
  const hs = state.history?.sensors || {};
  const order = sensorOrder();
  const visible = visibleSensorIds();

  const statCards = visible.map((sid) => {
    const idx = order.indexOf(sid);
    const info = hs[sid] || { label: sid, count: 0, stats: {} };
    const st = info.stats || {};
    return el(
      "div",
      { className: "stat-card" },
      el(
        "div",
        { className: "stat-card-head" },
        el("span", { className: "sensor-badge" }, el("span", { className: "series-dot", style: { background: seriesColor(idx >= 0 ? idx : 0) } }), info.label || sid),
        el("span", { className: "muted", text: `${(info.count || 0).toLocaleString()} pts` }),
      ),
      el(
        "div",
        { className: "stat-rows" },
        el("div", {}, el("span", { text: "Temp Min / Max" }), el("strong", { text: `${formatTemp(st.temp_min)} / ${formatTemp(st.temp_max)}` })),
        el("div", {}, el("span", { text: "Temp Avg" }), el("strong", { text: formatTemp(st.temp_avg) })),
        el("div", {}, el("span", { text: "Humidity Min / Max" }), el("strong", { text: Number.isFinite(st.hum_min) ? `${st.hum_min.toFixed(1)}% / ${st.hum_max.toFixed(1)}%` : "—" })),
        el("div", {}, el("span", { text: "Humidity Avg" }), el("strong", { text: Number.isFinite(st.hum_avg) ? `${st.hum_avg.toFixed(1)}%` : "—" })),
      ),
    );
  });
  els.statsGrid.replaceChildren(...statCards);

  const recent = (state.history?.recent || []).filter((r) => state.sensorFilter === "all" || r.sensor_id === state.sensorFilter);
  els.historyMeta.textContent = `${state.range.toUpperCase()} range · Showing latest ${recent.length} logged readings`;

  if (!recent.length) {
    els.historyBody.replaceChildren(el("tr", {}, el("td", { colspan: "6", className: "muted", text: "No readings logged in this range yet." })));
    return;
  }

  const rows = recent.slice(0, 120).map((r) => {
    const idx = order.indexOf(r.sensor_id);
    return el(
      "tr",
      {},
      el("td", { text: fmtFullTime.format(new Date(r.ts * 1000)) }),
      el(
        "td",
        {},
        el("span", { className: "sensor-badge" }, el("span", { className: "series-dot", style: { background: seriesColor(idx >= 0 ? idx : 0) } }), r.label || r.sensor_id),
      ),
      el("td", { className: "num", text: formatTemp(r.t) }),
      el("td", { className: "num", text: Number.isFinite(r.h) ? `${r.h.toFixed(1)}%` : "—" }),
      el("td", { className: "num hide-xs", text: Number.isFinite(r.b) ? `${Math.round(r.b)}%` : "—" }),
      el("td", { className: "hide-sm muted", text: r.source || "—" }),
    );
  });
  els.historyBody.replaceChildren(...rows);
}

/* Receivers */
function renderReceivers() {
  const receivers = state.live?.receivers || [];
  const labels = new Map((state.live?.sensors || []).map((s) => [s.id, s.label || s.id]));
  els.receiverSummary.textContent = `${receivers.length} receiver${receivers.length === 1 ? "" : "s"} reporting`;

  if (!receivers.length) {
    els.receivers.replaceChildren(el("p", { className: "muted", text: "No receivers reporting" }));
    return;
  }

  const cards = receivers.map((rec) => {
    const list = el("ul", { className: "receiver-list" });
    for (const obs of rec.sensors || []) {
      const rssi = Number.isFinite(obs.rssi) ? `${obs.rssi} dBm` : "—";
      const seen = relativeTime(obs.last_seen);
      list.append(
        el(
          "li",
          {},
          el("strong", { text: labels.get(obs.id) || obs.id }),
          el("span", { className: "muted", text: `${rssi} · ${seen}` }),
        ),
      );
    }
    return el(
      "div",
      { className: "receiver-card" },
      el("h3", { text: rec.label || rec.id }),
      el("p", { className: "muted", text: `Updated ${relativeTime(rec.updated_at)}` }),
      list,
    );
  });
  els.receivers.replaceChildren(...cards);
}

function updateStatus() {
  const sensors = state.live?.sensors || [];
  const latestMs = Math.max(0, ...sensors.map((s) => Date.parse(s.updated_at || "") || 0));
  if (!latestMs) {
    els.dot.className = "dot warn";
    els.connection.textContent = "Waiting for sensor readings";
    return;
  }
  const ageMin = (Date.now() - latestMs) / 60000;
  if (ageMin <= 15) {
    els.dot.className = "dot ok";
    els.connection.textContent = `Live · updated ${relativeTime(latestMs)}`;
  } else {
    els.dot.className = "dot warn";
    els.connection.textContent = `Stale · last reading ${relativeTime(latestMs)}`;
  }
}

function renderAll() {
  renderFilterChips();
  renderSensors();
  renderCharts();
  renderHistory();
  renderReceivers();
  if (state.live) updateStatus();
}

/* Data Loading */
async function loadLive() {
  try {
    const res = await fetch("/api/state", { cache: "no-store", signal: AbortSignal.timeout(8000) });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    state.live = await res.json();
    updateStatus();
    renderFilterChips();
    renderSensors();
    renderReceivers();
  } catch {
    els.dot.className = "dot err";
    els.connection.textContent = state.live ? "Offline · showing last data" : "Unable to reach dashboard";
  }
}

async function loadHistory() {
  try {
    const params = new URLSearchParams({ range: state.range, max_points: "360" });
    const res = await fetch(`/api/history?${params.toString()}`, { cache: "no-store", signal: AbortSignal.timeout(10000) });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    state.history = await res.json();
    renderSensors();
    renderCharts();
    renderHistory();
  } catch {
    els.chartSubtitle.textContent = "History temporarily unavailable";
  }
}

/* Event Wiring & PWA */
document.querySelectorAll("[data-unit]").forEach((btn) => {
  btn.addEventListener("click", () => {
    state.unit = btn.dataset.unit;
    applyUnit();
  });
});

els.themeToggle.addEventListener("click", () => {
  const next = { auto: "dark", dark: "light", light: "auto" };
  state.theme = next[state.theme] || "auto";
  applyTheme();
});

window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
  if (state.theme === "auto") applyTheme();
});

els.rangeGroup.querySelectorAll("[data-range]").forEach((btn) => {
  btn.addEventListener("click", () => applyRange(btn.dataset.range, true));
});

els.refreshBtn.addEventListener("click", () => {
  loadLive();
  loadHistory();
});

bindChartPointer(els.tempChart);
bindChartPointer(els.humChart);

let resizeTimer;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(renderCharts, 80);
});

window.addEventListener("beforeinstallprompt", (event) => {
  event.preventDefault();
  state.deferredInstall = event;
  els.installBtn.hidden = false;
});

els.installBtn.addEventListener("click", async () => {
  if (!state.deferredInstall) return;
  state.deferredInstall.prompt();
  await state.deferredInstall.userChoice;
  state.deferredInstall = null;
  els.installBtn.hidden = true;
});

window.addEventListener("appinstalled", () => {
  els.installBtn.hidden = true;
  state.deferredInstall = null;
});

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
  });
}

/* Boot */
applyTheme();
applyUnit();
applyRange(state.range, false);
loadLive();
loadHistory();
setInterval(loadLive, 20_000);
setInterval(loadHistory, 60_000);
