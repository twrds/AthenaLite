/**
 * A chart in an answer: line, area, bar, scatter or pie, drawn as SVG by
 * the app from numbers the model gave. No library and nothing fetched.
 *
 * House rules: one y-axis, hairline gridlines, 2 px lines, bars with a
 * rounded top, series colours in a fixed order (c1 to c5, by position,
 * never by value), text in text colours, tabular numbers. A legend sits in
 * the header from two series up. The numbers are one click away under
 * "Show data", so nothing is reachable only by hovering.
 *
 * Colours are classes (`ui-s1` to `ui-s5`) that set `color`; the marks
 * paint with currentColor. The stylesheet scopes those classes to `.ai`.
 */

import { h } from "../../dom.js";
import { card } from "./card.js";

const SVG = "http://www.w3.org/2000/svg";
const DEFAULT_W = 640;
const H = 240;
const PAD = { top: 12, right: 16, bottom: 36, left: 48 };
const PLOT_H = H - PAD.top - PAD.bottom;
const PIE_SLICES = 5;

function s(name, attrs = {}, content = null) {
  const node = document.createElementNS(SVG, name);
  for (const [key, value] of Object.entries(attrs)) if (value !== null && value !== undefined) node.setAttribute(key, String(value));
  if (content !== null) node.textContent = String(content);
  return node;
}

/** Series colour class by position: ui-s1 to ui-s5, then round again. */
export function seriesClass(index) {
  return `ui-s${(index % 5) + 1}`;
}

const formatter = new Intl.NumberFormat("en-US", { maximumFractionDigits: 3 });
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });

export function formatValue(value, unit = "") {
  if (value === null || value === undefined || !Number.isFinite(value)) return "-";
  const shown = Math.abs(value) >= 10000 ? compact.format(value) : formatter.format(value);
  if (!unit) return shown;
  return unit === "%" ? `${shown}%` : /^[$€£¥]$/.test(unit) ? `${unit}${shown}` : `${shown} ${unit}`;
}

function tick(value) {
  return Math.abs(value) >= 1000 ? compact.format(value) : formatter.format(Number(value.toPrecision(6)));
}

/** Round tick values covering [min, max]: 0, 25, 50 rather than 13, 41. */
export function niceTicks(min, max, count = 5) {
  if (min === max) {
    const pad = Math.abs(min) || 1;
    min -= pad / 2;
    max += pad / 2;
  }
  const rough = (max - min) / Math.max(1, count - 1);
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((v) => v >= rough) ?? 10 * power;
  const start = Math.floor(min / step) * step;
  const end = Math.ceil(max / step) * step;
  const ticks = [];
  for (let v = start; v <= end + step / 2; v += step) ticks.push(Number(v.toPrecision(12)));
  return ticks;
}

function numericX(spec) {
  if (spec.kind === "scatter") return true;
  return (spec.kind === "line" || spec.kind === "area") && spec.x.values.length > 1 && spec.x.values.every((v) => typeof v === "number");
}

/* ---------- Cartesian ---------- */

function geometry(spec, W) {
  const plotW = W - PAD.left - PAD.right;
  const scatter = spec.kind === "scatter";
  const values = scatter ? spec.series.flatMap((x) => x.points.map((p) => p[1])) : spec.series.flatMap((x) => x.values).filter((v) => v !== null);
  let lo = Math.min(...values);
  let hi = Math.max(...values);
  // Bars and areas measure from zero; lines and dots may zoom to their
  // range when zero would squash them into a flat band.
  if (spec.kind === "bar" || spec.kind === "area" || lo <= 0 || lo < (hi - lo) * 0.6) {
    lo = Math.min(0, lo);
    hi = Math.max(0, hi);
  }
  const yTicks = niceTicks(lo, hi);
  const y0 = yTicks[0];
  const y1 = yTicks[yTicks.length - 1];
  const y = (v) => PAD.top + PLOT_H - ((v - y0) / (y1 - y0 || 1)) * PLOT_H;

  const n = spec.x.values.length;
  let x = null;
  let xTicks;
  let xs = [];
  if (numericX(spec)) {
    const raw = scatter ? spec.series.flatMap((ser) => ser.points.map((p) => p[0])) : spec.x.values;
    const t = niceTicks(Math.min(...raw), Math.max(...raw), 6);
    const x0 = scatter ? t[0] : Math.min(...raw);
    const x1 = scatter ? t[t.length - 1] : Math.max(...raw);
    x = (v) => PAD.left + ((v - x0) / (x1 - x0 || 1)) * plotW;
    const shown = scatter ? t : spec.x.values.length <= 8 ? spec.x.values : t.filter((v) => v >= x0 && v <= x1);
    xTicks = shown.map((v) => ({ at: x(v), label: tick(v) }));
    if (!scatter) xs = spec.x.values.map((v) => x(v));
  } else {
    const band = plotW / Math.max(1, n);
    const centre = (i) => (spec.kind === "bar" ? PAD.left + band * (i + 0.5) : PAD.left + (n === 1 ? plotW / 2 : (i / (n - 1)) * plotW));
    xs = spec.x.values.map((_, i) => centre(i));
    // As many x labels as fit at about 64 px apiece.
    const every = Math.ceil(n / Math.max(2, Math.floor(plotW / 64)));
    xTicks = spec.x.values
      .map((v, i) => ({ at: centre(i), label: typeof v === "number" ? tick(v) : String(v), i }))
      .filter((t) => t.i % every === 0 || t.i === n - 1);
  }
  return { W, plotW, y, yTicks, x, xs, xTicks, baseline: y(Math.max(y0, Math.min(0, y1))) };
}

function axes(svg, spec, geo) {
  const grid = s("g", { class: "ui-chart-grid" });
  for (const v of geo.yTicks) {
    const at = Math.round(geo.y(v)) + 0.5;
    grid.appendChild(s("line", { class: v === 0 ? "ui-chart-zero" : null, x1: PAD.left, x2: geo.W - PAD.right, y1: at, y2: at }));
    grid.appendChild(s("text", { x: PAD.left - 8, y: at, "text-anchor": "end", "dominant-baseline": "middle", class: "ui-chart-tick" }, tick(v)));
  }
  for (const t of geo.xTicks) {
    const label = t.label.length > 14 ? `${t.label.slice(0, 13)}...` : t.label;
    grid.appendChild(s("text", { x: t.at, y: H - PAD.bottom + 16, "text-anchor": "middle", class: "ui-chart-tick" }, label));
  }
  if (spec.x.label) grid.appendChild(s("text", { x: PAD.left + geo.plotW / 2, y: H - 3, "text-anchor": "middle", class: "ui-chart-axis" }, spec.x.label));
  if (spec.y.label) grid.appendChild(s("text", { x: 0, y: 0, transform: `translate(11 ${PAD.top + PLOT_H / 2}) rotate(-90)`, "text-anchor": "middle", class: "ui-chart-axis" }, spec.y.label));
  svg.appendChild(grid);
}

/** A bar with a rounded data end and a square foot on the baseline. */
function barPath(x0, width, top, base) {
  const r = Math.min(3, width / 2, Math.abs(base - top));
  const f = (v) => v.toFixed(1);
  if (top <= base) {
    return `M${f(x0)},${f(base)}V${f(top + r)}Q${f(x0)},${f(top)} ${f(x0 + r)},${f(top)}H${f(x0 + width - r)}Q${f(x0 + width)},${f(top)} ${f(x0 + width)},${f(top + r)}V${f(base)}Z`;
  }
  return `M${f(x0)},${f(base)}V${f(top - r)}Q${f(x0)},${f(top)} ${f(x0 + r)},${f(top)}H${f(x0 + width - r)}Q${f(x0 + width)},${f(top)} ${f(x0 + width)},${f(top - r)}V${f(base)}Z`;
}

function linePath(points) {
  let d = "";
  let pen = false;
  for (const p of points) {
    if (!p) {
      pen = false;
      continue;
    }
    d += `${pen ? "L" : "M"}${p[0].toFixed(1)},${p[1].toFixed(1)}`;
    pen = true;
  }
  return d;
}

function marks(svg, spec, geo) {
  const g = s("g", { class: "ui-chart-marks" });
  if (spec.kind === "bar") {
    const n = spec.x.values.length;
    const m = spec.series.length;
    const band = geo.plotW / Math.max(1, n);
    const thick = Math.max(2, Math.min(28, (band * 0.7 - (m - 1) * 3) / m));
    const group = thick * m + (m - 1) * 3;
    spec.series.forEach((ser, si) => {
      ser.values.forEach((v, i) => {
        if (v === null) return;
        const x0 = geo.xs[i] - group / 2 + si * (thick + 3);
        g.appendChild(s("path", { d: barPath(x0, thick, geo.y(v), geo.baseline), class: `ui-bar ${seriesClass(si)}`, "data-i": i }));
      });
    });
  } else if (spec.kind === "scatter") {
    spec.series.forEach((ser, si) => {
      for (const p of ser.points) g.appendChild(s("circle", { cx: geo.x(p[0]).toFixed(1), cy: geo.y(p[1]).toFixed(1), r: 3.5, class: `ui-dot ${seriesClass(si)}` }));
    });
  } else {
    spec.series.forEach((ser, si) => {
      const pts = ser.values.map((v, i) => (v === null ? null : [geo.xs[i], geo.y(v)]));
      const cls = seriesClass(si);
      if (spec.kind === "area") {
        // One closed shape per unbroken run, so a gap in the data stays a gap.
        let run = [];
        const flush = () => {
          if (run.length > 1) {
            const d = `${linePath(run)}L${run[run.length - 1][0].toFixed(1)},${geo.baseline.toFixed(1)}L${run[0][0].toFixed(1)},${geo.baseline.toFixed(1)}Z`;
            g.appendChild(s("path", { d, class: `ui-area ${cls}` }));
          }
          run = [];
        };
        for (const p of pts) (p ? run.push(p) : flush());
        flush();
      }
      g.appendChild(s("path", { d: linePath(pts), class: `ui-line ${cls}` }));
      const small = pts.length > 40;
      pts.forEach((p, i) => {
        if (p) g.appendChild(s("circle", { cx: p[0].toFixed(1), cy: p[1].toFixed(1), r: small ? 0 : 2.5, class: `ui-point ${cls}`, "data-i": i }));
      });
    });
  }
  svg.appendChild(g);
}

function paintCartesian(svg, spec, readout, state, W) {
  const geo = geometry(spec, W);
  axes(svg, spec, geo);
  marks(svg, spec, geo);
  const guide = s("line", { class: "ui-chart-guide", y1: PAD.top, y2: PAD.top + PLOT_H, x1: 0, x2: 0, visibility: "hidden" });
  const focus = s("g", { class: "ui-chart-focus" });
  svg.append(guide, focus);

  const scatterPoints = spec.kind === "scatter" ? spec.series.flatMap((ser, si) => ser.points.map((p) => ({ si, p, cx: geo.x(p[0]), cy: geo.y(p[1]) }))) : [];
  state.count = spec.kind === "scatter" ? scatterPoints.length : spec.x.values.length;

  state.show = (i) => {
    focus.replaceChildren();
    if (spec.kind === "scatter") {
      const pt = scatterPoints[i];
      if (!pt) return;
      focus.appendChild(s("circle", { cx: pt.cx, cy: pt.cy, r: 5.5, class: `ui-ring ${seriesClass(pt.si)}` }));
      readout.replaceChildren(
        h("span", { class: "ui-readout-label", text: spec.series[pt.si].name }),
        h("span", { class: "ui-readout-value", text: `${formatValue(pt.p[0])}, ${formatValue(pt.p[1], spec.y.unit)}` }),
      );
      return;
    }
    const at = geo.xs[i];
    if (at === undefined) return;
    if (spec.kind !== "bar") {
      guide.setAttribute("x1", at);
      guide.setAttribute("x2", at);
      guide.setAttribute("visibility", state.hovering ? "visible" : "hidden");
    }
    for (const bar of svg.querySelectorAll(".ui-bar")) bar.classList.toggle("is-dim", state.hovering && Number(bar.dataset.i) !== i);
    if (spec.kind !== "bar" && state.hovering) {
      spec.series.forEach((ser, si) => {
        const v = ser.values[i];
        if (v !== null) focus.appendChild(s("circle", { cx: at, cy: geo.y(v), r: 4.5, class: `ui-ring ${seriesClass(si)}` }));
      });
    }
    const xv = spec.x.values[i];
    readout.replaceChildren(
      h("span", { class: "ui-readout-label", text: `${spec.x.label ? `${spec.x.label} ` : ""}${typeof xv === "number" ? formatValue(xv) : xv}` }),
      ...spec.series.map((ser, si) =>
        h(
          "span",
          { class: "ui-readout-item" },
          spec.series.length > 1 ? h("i", { class: `ui-key ${seriesClass(si)}`, "aria-hidden": "true" }) : null,
          h("span", { class: "ui-readout-value", text: formatValue(ser.values[i], spec.y.unit) }),
          spec.series.length > 1 || ser.name ? h("span", { class: "ui-readout-name", text: ser.name }) : null,
        ),
      ),
    );
  };

  state.nearest = (event) => {
    const box = svg.getBoundingClientRect();
    const vx = ((event.clientX - box.left) / (box.width || W)) * W;
    const vy = ((event.clientY - box.top) / (box.height || H)) * H;
    let best = 0;
    if (spec.kind === "scatter") {
      let dist = Infinity;
      scatterPoints.forEach((pt, k) => {
        const d = (pt.cx - vx) ** 2 + (pt.cy - vy) ** 2;
        if (d < dist) {
          dist = d;
          best = k;
        }
      });
      return best;
    }
    geo.xs.forEach((at, k) => {
      if (Math.abs(at - vx) < Math.abs(geo.xs[best] - vx)) best = k;
    });
    return best;
  };

  state.start = spec.kind === "scatter" ? Math.max(0, state.count - 1) : spec.highlight >= 0 ? spec.highlight : lastWithValue(spec);
  // The point the model pointed at stays marked.
  if (spec.highlight >= 0 && spec.kind !== "scatter") {
    if (spec.kind === "bar") {
      for (const bar of svg.querySelectorAll(".ui-bar")) bar.classList.toggle("is-soft", Number(bar.dataset.i) !== spec.highlight);
    } else {
      spec.series.forEach((ser, si) => {
        const v = ser.values[spec.highlight];
        if (v !== null) svg.insertBefore(s("circle", { cx: geo.xs[spec.highlight], cy: geo.y(v), r: 4.5, class: `ui-mark ${seriesClass(si)}` }), guide);
      });
    }
  }
}

function lastWithValue(spec) {
  for (let i = spec.x.values.length - 1; i >= 0; i--) if (spec.series.some((ser) => ser.values[i] !== null)) return i;
  return 0;
}

/* ---------- Pie ---------- */

export function pieSlices(spec) {
  const entries = spec.x.values.map((label, i) => ({ label: String(label), value: spec.series[0].values[i], i })).filter((e) => e.value !== null);
  // Five colours, five slices: the rest fold into "Other" rather than
  // repeat a colour that already means something.
  if (entries.length > PIE_SLICES) {
    const sorted = [...entries].sort((a, b) => b.value - a.value);
    const rest = sorted.slice(PIE_SLICES - 1);
    return [...sorted.slice(0, PIE_SLICES - 1), { label: "Other", value: rest.reduce((t, e) => t + e.value, 0), i: -1, other: true }];
  }
  return entries;
}

function arc(cx, cy, r0, r1, a0, a1) {
  const p = (r, a) => [(cx + r * Math.sin(a)).toFixed(2), (cy - r * Math.cos(a)).toFixed(2)];
  const large = a1 - a0 > Math.PI ? 1 : 0;
  const [x0, y0] = p(r1, a0);
  const [x1, y1] = p(r1, a1);
  const [x2, y2] = p(r0, a1);
  const [x3, y3] = p(r0, a0);
  return `M${x0},${y0}A${r1},${r1} 0 ${large} 1 ${x1},${y1}L${x2},${y2}A${r0},${r0} 0 ${large} 0 ${x3},${y3}Z`;
}

function paintPie(svg, spec, readout, state, W) {
  const slices = pieSlices(spec);
  const total = slices.reduce((t, e) => t + e.value, 0);
  const cx = W / 2;
  const cy = H / 2;
  const r1 = H / 2 - 10;
  const r0 = r1 * 0.62;
  const pct = (v) => `${new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 }).format((v / total) * 100)}%`;
  let angle = 0;
  const paths = slices.map((e, k) => {
    const a1 = angle + (e.value / total) * Math.PI * 2;
    const path = s("path", { d: arc(cx, cy, r0, r1, angle, Math.min(a1, angle + Math.PI * 2 - 0.0001)), class: `ui-slice ${e.other ? "ui-s0" : seriesClass(k)}` });
    path.addEventListener("pointerenter", () => state.show(k));
    angle = a1;
    svg.appendChild(path);
    return path;
  });
  state.count = slices.length;
  state.show = (k) => {
    const e = slices[k];
    if (!e) return;
    paths.forEach((p, j) => p.classList.toggle("is-dim", state.hovering && j !== k));
    readout.replaceChildren(
      h("span", { class: "ui-readout-label", text: e.label }),
      h("span", { class: "ui-readout-value", text: formatValue(e.value, spec.y.unit) }),
      h("span", { class: "ui-readout-name", text: `${pct(e.value)} of ${formatValue(total, spec.y.unit)}` }),
    );
  };
  state.start = spec.highlight >= 0 ? Math.max(0, slices.findIndex((e) => e.i === spec.highlight)) : 0;
  return slices.map((e, k) => ({ name: `${e.label} ${pct(e.value)}`, cls: e.other ? "ui-s0" : seriesClass(k) }));
}

/* ---------- The card ---------- */

function legendFor(spec) {
  if (spec.kind === "pie" || spec.series.length < 2) return [];
  return spec.series.map((ser, si) => ({ name: ser.name, cls: seriesClass(si) }));
}

function legendNode(items, extra = "") {
  return h(
    "span",
    { class: `ui-legend${extra}` },
    ...items.map((l) => h("span", { class: "ui-legend-item" }, h("i", { class: `ui-key ${l.cls}`, "aria-hidden": "true" }), h("span", { text: l.name }))),
  );
}

/** The numbers behind the chart. */
function dataTable(spec) {
  let head;
  let rows;
  if (spec.kind === "scatter") {
    head = ["Series", spec.x.label || "x", spec.y.label || "y"];
    rows = spec.series.flatMap((ser) => ser.points.map((p) => [ser.name, formatValue(p[0]), formatValue(p[1], spec.y.unit)]));
  } else {
    head = [spec.x.label || "", ...spec.series.map((ser, i) => ser.name || spec.y.label || (i === 0 ? "Value" : `Series ${i + 1}`))];
    rows = spec.x.values.map((xv, i) => [typeof xv === "number" ? formatValue(xv) : String(xv), ...spec.series.map((ser) => formatValue(ser.values[i], spec.y.unit))]);
  }
  return h(
    "details",
    { class: "ui-chart-data" },
    h("summary", { text: "Show data" }),
    h(
      "div",
      { class: "ui-table-wrap" },
      h(
        "table",
        { class: "ui-table" },
        h("thead", null, h("tr", null, ...head.map((c, i) => h("th", { class: i ? "is-right" : null, text: c })))),
        h("tbody", null, ...rows.map((r) => h("tr", null, ...r.map((c, i) => h("td", { class: i ? "is-right" : null, text: c }))))),
      ),
    ),
  );
}

export function chart(spec, ctx) {
  const svg = s("svg", { class: "ui-chart-svg", role: "img", tabindex: "0", "aria-label": spec.title || spec.y.label || "Chart", "data-kind": spec.kind });
  const readout = h("div", { class: "ui-readout", "aria-live": "polite" });
  const below = h("div", { class: "ui-chart-below" });
  const state = { count: 0, start: 0, current: 0, hovering: false, show: () => {}, nearest: () => 0 };

  const paint = (width) => {
    const W = Math.max(280, Math.round(width || DEFAULT_W));
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.setAttribute("width", String(W));
    svg.setAttribute("height", String(H));
    svg.replaceChildren();
    if (spec.kind === "pie") {
      const items = paintPie(svg, spec, readout, state, W);
      below.replaceChildren(legendNode(items, " ui-legend--pie"));
    } else {
      paintCartesian(svg, spec, readout, state, W);
    }
    state.current = state.start;
    state.show(state.start);
  };

  svg.addEventListener("pointermove", (event) => {
    if (spec.kind === "pie") return;
    state.hovering = true;
    state.current = state.nearest(event);
    state.show(state.current);
  });
  svg.addEventListener("pointerleave", () => {
    state.hovering = false;
    state.show(state.start);
  });
  svg.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
    event.preventDefault();
    state.hovering = true;
    state.current = Math.max(0, Math.min(state.count - 1, state.current + (event.key === "ArrowRight" ? 1 : -1)));
    state.show(state.current);
  });
  svg.addEventListener("blur", () => {
    state.hovering = false;
    state.show(state.start);
  });

  const plot = h("div", { class: "ui-chart-plot" }, svg);
  paint(DEFAULT_W);
  // Redraw at the width the card really has, so labels stay 11 px.
  if (typeof ResizeObserver === "function") {
    let last = 0;
    new ResizeObserver((entries) => {
      const width = Math.round(entries[0]?.contentRect?.width ?? 0);
      if (width > 0 && Math.abs(width - last) > 2) {
        last = width;
        paint(width);
      }
    }).observe(plot);
  }

  const legend = legendFor(spec);
  return card(spec, ctx, {
    side: [legend.length ? legendNode(legend) : null],
    body: [readout, plot, spec.kind === "pie" ? below : null, dataTable(spec)],
  });
}
