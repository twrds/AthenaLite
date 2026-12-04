/**
 * Answer cards: what a model may ask for, and how much of it.
 *
 * A model writes a ```ui block holding one JSON object. This file is the
 * only place that decides what that object may contain. Every spec is
 * rebuilt into a fresh object here and never passed through: unknown keys
 * are dropped, strings are cut to a cap, lists are cut to a length. What
 * comes out is plain data with a known shape, and the components only ever
 * turn it into text nodes.
 */

import { CONSTANTS, FUNCTIONS, parseExpr } from "./expr.js";

/** A block bigger than this is not a card, it is a dump. */
export const MAX_SOURCE = 64 * 1024;
export const MAX_POINTS = 500;

export const CHART_KINDS = ["line", "area", "bar", "scatter", "pie"];
export const TONES = ["note", "tip", "warning", "danger", "idea"];
const TONE_ALIASES = { info: "note", takeaway: "note", success: "tip", good: "tip", caution: "warning", error: "danger", bad: "danger" };
const TRENDS = ["up", "down", "flat"];

/* ---------- Primitives ---------- */

function text(value, max = 600) {
  if (value === null || value === undefined) return "";
  if (typeof value === "number" || typeof value === "boolean") return String(value).slice(0, max);
  if (typeof value !== "string") return "";
  return value.trim().slice(0, max);
}

function list(value, max) {
  return Array.isArray(value) ? value.slice(0, max) : [];
}

/** The first of several names a model might use for the same list. */
function pick(spec, ...keys) {
  for (const key of keys) if (Array.isArray(spec[key])) return spec[key];
  return [];
}

/** A number, or null. "1,200" and "45%" are numbers; "n/a" is not. */
export function num(value) {
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  if (typeof value !== "string") return null;
  const cleaned = value.trim().replace(/[\s,]/g, "").replace(/%$/, "").replace("−", "-");
  return /^[-+]?(\d+\.?\d*|\.\d+)(e[-+]?\d+)?$/i.test(cleaned) ? Number(cleaned) : null;
}

function cell(value) {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  return text(value, 300);
}

function align(value) {
  return ["left", "center", "right"].includes(value) ? value : "";
}

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

/** A slider step without 0.30000000000000004: 1, 2 or 5 x 10^n. */
function niceStep(rough) {
  const power = 10 ** Math.floor(Math.log10(rough));
  return [1, 2, 5, 10].map((m) => Number((m * power).toPrecision(12))).find((v) => v >= rough) ?? power * 10;
}

/** Right-align a column whose cells are all numbers, when nothing was said. */
export function alignNumbers(columns, rows) {
  for (const [i, c] of columns.entries()) {
    if (c.align || !rows.length) continue;
    const numeric = rows.every((r) => {
      const v = r[i];
      if (typeof v === "number") return true;
      const s = String(v ?? "").trim();
      return s === "" || s === "-" || /^[-+−]?[$€£¥]?[\d\s.,]+(%|\s?[a-zA-Z]{1,3})?$/.test(s);
    });
    if (numeric && rows.some((r) => String(r[i] ?? "").trim() !== "")) c.align = "right";
  }
}

/* ---------- Cards ---------- */

const CARDS = {
  chart: {
    label: "a chart",
    normalise(spec) {
      const kind = CHART_KINDS.includes(spec.kind ?? spec.chart) ? (spec.kind ?? spec.chart) : "line";
      const xs = spec.x && typeof spec.x === "object" && !Array.isArray(spec.x) ? spec.x : {};
      const ys = spec.y && typeof spec.y === "object" && !Array.isArray(spec.y) ? spec.y : {};
      const given = Array.isArray(spec.x) ? spec.x : pick(xs, "values", "labels").length ? pick(xs, "values", "labels") : pick(spec, "labels", "categories");
      const xValues = list(given, MAX_POINTS).map((v) => (typeof v === "number" && Number.isFinite(v) ? v : text(v, 40)));
      let source = pick(spec, "series", "datasets");
      // One series written flat: {"values": [...]} on the card itself.
      if (!source.length && Array.isArray(spec.values)) source = [{ name: spec.name, values: spec.values }];
      if (!source.length && Array.isArray(spec.points)) source = [{ name: spec.name, points: spec.points }];
      const series = list(source, 5)
        .filter((s) => s && typeof s === "object")
        .map((s, i) => {
          const name = text(s.name ?? s.label, 60);
          if (kind === "scatter") {
            const points = list(s.points ?? s.data, MAX_POINTS)
              .map((p) => (Array.isArray(p) ? [num(p[0]), num(p[1])] : p && typeof p === "object" ? [num(p.x), num(p.y)] : null))
              .filter((p) => p && p[0] !== null && p[1] !== null);
            return { name: name || `Series ${i + 1}`, points };
          }
          return { name, values: list(s.values ?? s.data, MAX_POINTS).map(num) };
        })
        .filter((s) => (kind === "scatter" ? s.points.length : s.values.some((v) => v !== null)));
      if (!series.length) return null;
      const out = {
        type: "chart",
        kind,
        title: text(spec.title, 120),
        x: { label: text(xs.label ?? spec.xLabel, 60), values: [] },
        y: { label: text(ys.label ?? spec.yLabel, 60), unit: text(ys.unit ?? spec.unit, 12) },
        series,
        highlight: -1,
        caption: text(spec.caption, 300),
      };
      if (kind === "scatter") return out;
      if (kind === "pie") {
        // A pie has one series; negative and empty slices are not drawable.
        out.series = [series[0]];
        out.series[0].values = out.series[0].values.map((v) => (v !== null && v > 0 ? v : null));
        if (!out.series[0].values.some((v) => v !== null)) return null;
      }
      const length = Math.max(...out.series.map((s) => s.values.length));
      out.x.values = Array.from({ length }, (_, i) => xValues[i] ?? (kind === "pie" ? `Slice ${i + 1}` : String(i + 1)));
      for (const s of out.series) while (s.values.length < length) s.values.push(null);
      out.series.forEach((s, i) => {
        if (!s.name && out.series.length > 1) s.name = `Series ${i + 1}`;
      });
      const highlight = spec.highlight;
      if (typeof highlight === "number" && Number.isInteger(highlight) && highlight >= 0 && highlight < length) out.highlight = highlight;
      else if (highlight !== undefined && highlight !== null) out.highlight = out.x.values.findIndex((v) => String(v) === String(highlight));
      return out;
    },
  },

  table: {
    label: "a table",
    normalise(spec) {
      const columns = list(pick(spec, "columns", "headers"), 12)
        .map((c) => {
          if (c && typeof c === "object") {
            const label = text(c.label ?? c.title ?? c.key, 60);
            return { key: text(c.key, 60) || label, label, align: align(c.align) };
          }
          const label = text(c, 60);
          return { key: label, label, align: "" };
        })
        .filter((c) => c.label);
      if (!columns.length) return null;
      const rows = list(spec.rows, 200)
        .map((row) => {
          if (Array.isArray(row)) return columns.map((_, i) => cell(row[i]));
          if (row && typeof row === "object") return columns.map((c) => cell(row[c.key] ?? row[c.label]));
          return null;
        })
        .filter(Boolean);
      if (!rows.length) return null;
      alignNumbers(columns, rows);
      return { type: "table", title: text(spec.title, 120), columns, rows, caption: text(spec.caption, 300) };
    },
  },

  stats: {
    label: "figures",
    normalise(spec) {
      const items = list(pick(spec, "items", "stats"), 6)
        .filter((item) => item && typeof item === "object")
        .map((item) => {
          const delta = text(item.delta ?? item.change, 30);
          let trend = TRENDS.includes(item.trend) ? item.trend : "";
          if (!trend && delta) trend = /^[-−–]/.test(delta) ? "down" : /^\+/.test(delta) ? "up" : "flat";
          return { label: text(item.label, 60), value: text(item.value, 40), delta, trend, hint: text(item.hint ?? item.note, 120) };
        })
        .filter((item) => item.label && item.value);
      if (!items.length) return null;
      return { type: "stats", title: text(spec.title, 120), items, caption: text(spec.caption, 300) };
    },
  },

  callout: {
    label: "a note",
    normalise(spec) {
      const raw = text(spec.tone ?? spec.kind, 20).toLowerCase();
      const tone = TONES.includes(raw) ? raw : TONE_ALIASES[raw] ?? "note";
      const body = text(spec.text ?? spec.body, 1200);
      const title = text(spec.title, 120);
      if (!body && !title) return null;
      return { type: "callout", tone, title, text: body };
    },
  },

  steps: {
    label: "steps",
    normalise(spec) {
      const items = list(pick(spec, "items", "steps"), 12)
        .map((item) => (typeof item === "string" ? { title: text(item, 160), text: "" } : item && typeof item === "object" ? { title: text(item.title ?? item.label, 160), text: text(item.text ?? item.body, 600) } : null))
        .filter((item) => item && item.title);
      if (!items.length) return null;
      return { type: "steps", title: text(spec.title, 120), items, caption: text(spec.caption, 300) };
    },
  },

  checklist: {
    label: "a checklist",
    normalise(spec) {
      const items = list(pick(spec, "items", "tasks"), 30)
        .map((item) => (typeof item === "string" ? { text: text(item, 200), checked: false } : item && typeof item === "object" ? { text: text(item.text ?? item.title ?? item.label, 200), checked: item.checked === true || item.done === true } : null))
        .filter((item) => item && item.text);
      if (!items.length) return null;
      return { type: "checklist", title: text(spec.title, 120), items, caption: text(spec.caption, 300) };
    },
  },

  timeline: {
    label: "a timeline",
    normalise(spec) {
      const items = list(pick(spec, "items", "events"), 16)
        .filter((e) => e && typeof e === "object")
        .map((e) => ({ date: text(e.date ?? e.when, 40), title: text(e.title ?? e.label, 120), text: text(e.text ?? e.body, 400) }))
        .filter((e) => e.title);
      if (!items.length) return null;
      return { type: "timeline", title: text(spec.title, 120), items, caption: text(spec.caption, 300) };
    },
  },

  compare: {
    label: "a comparison",
    normalise(spec) {
      const items = list(pick(spec, "items", "columns"), 4)
        .filter((item) => item && typeof item === "object")
        .map((item) => ({
          title: text(item.title ?? item.label, 80),
          value: text(item.value, 60),
          text: text(item.text ?? item.caption, 300),
          points: list(item.points, 8).map((p) => text(p, 160)).filter(Boolean),
          highlight: item.highlight === true,
        }))
        .filter((item) => item.title);
      if (items.length < 2) return null;
      return { type: "compare", title: text(spec.title, 120), items, caption: text(spec.caption, 300) };
    },
  },

  options: {
    label: "options",
    normalise(spec) {
      const items = list(pick(spec, "items", "options"), 4)
        .filter((o) => o && typeof o === "object")
        .map((o) => ({
          title: text(o.title ?? o.label, 80),
          text: text(o.text ?? o.body, 400),
          pros: list(o.pros, 6).map((p) => text(p, 160)).filter(Boolean),
          cons: list(o.cons, 6).map((p) => text(p, 160)).filter(Boolean),
          recommended: o.recommended === true,
        }))
        .filter((o) => o.title);
      if (items.length < 2) return null;
      return { type: "options", title: text(spec.title, 120), items, caption: text(spec.caption, 300) };
    },
  },

  tabs: {
    label: "tabs",
    normalise(spec) {
      const items = list(pick(spec, "items", "tabs"), 6)
        .filter((t) => t && typeof t === "object")
        .map((t) => ({ label: text(t.label ?? t.title, 40), content: text(t.content ?? t.text ?? t.body, 6000) }))
        .filter((t) => t.label && t.content);
      if (items.length < 2) return null;
      return { type: "tabs", title: text(spec.title, 120), items, caption: text(spec.caption, 300) };
    },
  },

  calc: {
    label: "a calculator",
    normalise(spec) {
      const inputs = list(pick(spec, "inputs", "variables"), 6)
        .filter((v) => v && typeof v === "object")
        .map((v) => {
          const name = text(v.name ?? v.id, 16);
          const min = num(v.min);
          const max = num(v.max);
          if (!/^[A-Za-z_]\w*$/.test(name) || Object.hasOwn(FUNCTIONS, name) || Object.hasOwn(CONSTANTS, name) || name in Object.prototype) return null;
          if (min === null || max === null || !(max > min)) return null;
          let step = num(v.step);
          if (step === null || step <= 0 || step > max - min) step = niceStep((max - min) / 100);
          const start = num(v.value ?? v.default);
          return { name, label: text(v.label, 60) || name, min, max, step, value: clamp(start === null ? min : start, min, max), unit: text(v.unit, 12) };
        })
        .filter(Boolean);
      const names = inputs.map((v) => v.name);
      if (!inputs.length || new Set(names).size !== names.length) return null;
      const out = spec.output && typeof spec.output === "object" ? spec.output : spec;
      const expr = text(out.expr ?? out.formula ?? spec.expr ?? spec.formula, 300);
      try {
        parseExpr(expr, names);
      } catch {
        return null;
      }
      const digits = num(out.digits);
      return {
        type: "calc",
        title: text(spec.title, 120),
        inputs,
        output: { label: text(out.label, 60) || "Result", expr, unit: text(out.unit, 12), digits: digits !== null && digits >= 0 && digits <= 6 ? Math.round(digits) : 2 },
        caption: text(spec.caption, 300),
      };
    },
  },
};

export const TYPES = Object.keys(CARDS);

/** A clean spec, or null when there is nothing in it worth drawing. */
export function normalise(spec) {
  if (!spec || typeof spec !== "object" || Array.isArray(spec)) return null;
  const card = CARDS[text(spec.type, 30).toLowerCase()];
  return card ? card.normalise(spec) : null;
}

/**
 * Brackets as they should be: a closer that skips one (`"]]}` where `"]}]}`
 * was meant) gets the missing closers put in, a stray closer is dropped, and
 * whatever is still open at the end is closed. Line breaks inside strings
 * become `\n`. What is still open at the end stays open: a block cut off
 * part way is not a card.
 */
export function balance(raw) {
  const pairs = { "}": "{", "]": "[" };
  const closer = { "{": "}", "[": "]" };
  const stack = [];
  let out = "";
  let inString = false;
  for (let i = 0; i < raw.length; i += 1) {
    const ch = raw[i];
    if (inString) {
      if (ch === "\\") {
        out += ch + (raw[i + 1] ?? "");
        i += 1;
      } else if (ch === '"') {
        inString = false;
        out += ch;
      } else if (ch === "\n") out += "\\n";
      else if (ch === "\r") out += "\\r";
      else if (ch === "\t") out += "\\t";
      else out += ch;
      continue;
    }
    if (ch === '"') inString = true;
    else if (ch === "{" || ch === "[") stack.push(ch);
    else if (ch === "}" || ch === "]") {
      if (!stack.includes(pairs[ch])) continue;
      while (stack[stack.length - 1] !== pairs[ch]) out += closer[stack.pop()];
      stack.pop();
    }
    out += ch;
  }
  return out;
}

/** JSON as small models write it: trailing commas, lone backslashes, a bracket too few. */
function lenientJson(raw) {
  try {
    return JSON.parse(raw);
  } catch {
    const fixed = raw.replace(/\\(\\|["/bfnrt]|u[0-9a-fA-F]{4})?/g, (whole, valid) => (valid ? whole : "\\\\"));
    const repaired = (text) => text.replace(/,(\s*[}\]])/g, "$1");
    try {
      return JSON.parse(repaired(fixed));
    } catch {
      return JSON.parse(repaired(balance(fixed)));
    }
  }
}

/**
 * Read a block's source.
 * @returns {{ok: true, spec: object} | {ok: false, error: string}}
 */
export function parse(source) {
  const raw = String(source ?? "").trim();
  if (raw.length > MAX_SOURCE) return { ok: false, error: "too large" };
  let data;
  try {
    data = lenientJson(raw);
  } catch {
    return { ok: false, error: "not JSON" };
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) return { ok: false, error: "not an object" };
  const type = text(data.type, 30).toLowerCase();
  if (!CARDS[type]) return { ok: false, error: type ? `unknown type "${type}"` : "no type" };
  let spec = null;
  try {
    spec = normalise(data);
  } catch {
    spec = null;
  }
  return spec ? { ok: true, spec } : { ok: false, error: "nothing to draw" };
}

/** What a reader sees while the block is still arriving: "a chart". */
export function labelFor(partialSource) {
  const match = /"type"\s*:\s*"(\w+)"/.exec(String(partialSource ?? ""));
  return CARDS[match?.[1]?.toLowerCase()]?.label ?? "";
}

/**
 * A block fenced with a card's own name (```chart) holding a JSON object,
 * as the source a ```ui block would have. Anything else under that name
 * (a ```table of plain text) is not a card and gets null.
 */
export function namedSource(tag, body) {
  const kind = String(tag ?? "").toLowerCase();
  if (kind === "ui" || !Object.hasOwn(CARDS, kind)) return null;
  const raw = String(body ?? "").trim();
  if (!raw.startsWith("{")) return null;
  const rest = raw.slice(1).trimStart();
  return `{"type": "${kind}"${rest.startsWith("}") ? "" : ", "}${rest}`;
}

/** Is this fence name one a card can live under? */
export function isCardFence(tag) {
  const kind = String(tag ?? "").toLowerCase();
  return kind === "ui" || Object.hasOwn(CARDS, kind);
}
