/**
 * A ```ui block's source to DOM. Three outcomes:
 *
 * - still arriving (streaming, fence not closed): a quiet placeholder that
 *   says what is being drawn, instead of half a card;
 * - drawn: the card, built from the registry's normalised spec;
 * - unreadable: one plain line, with the source behind a disclosure so
 *   nothing the model wrote is hidden.
 *
 * No component ever sees the raw block, only `parse()`'s output, and every
 * string reaches the page as a text node. This never throws.
 */

import { h } from "../dom.js";
import { alignNumbers, labelFor, parse } from "./registry.js";
import { chart } from "./components/chart.js";
import { table } from "./components/table.js";
import { stats } from "./components/stats.js";
import { callout } from "./components/callout.js";
import { checklist, steps, timeline } from "./components/lists.js";
import { compare, options } from "./components/compare.js";
import { tabs } from "./components/tabs.js";
import { calc } from "./components/calc.js";

const DRAW = { chart, table, stats, callout, steps, checklist, timeline, compare, options, tabs, calc };

const plainInline = (t) => [document.createTextNode(String(t ?? ""))];

/**
 * @param {string} source  the block's body, without its fences
 * @param {object} opts
 * @param {boolean} [opts.closed]     the closing fence has arrived
 * @param {boolean} [opts.streaming]  the answer is still arriving
 * @param {(text: string) => Node[]} [opts.inline]    inline Markdown
 * @param {(text: string) => Node} [opts.markdown]    block Markdown, for tabs
 * @returns {HTMLElement}
 */
export function renderUiBlock(source, opts = {}) {
  if (opts.streaming && !opts.closed) return placeholder(labelFor(source));
  const result = parse(source);
  if (!result.ok) {
    // Mid-stream a block can be unreadable for a moment; wait for the end.
    if (opts.streaming) return placeholder(labelFor(source));
    return unreadable(source);
  }
  const ctx = { inline: opts.inline ?? plainInline, markdown: opts.markdown ?? null };
  try {
    return DRAW[result.spec.type](result.spec, ctx);
  } catch {
    return unreadable(source);
  }
}

/** A Markdown table, drawn as the table card with its cells as inline Markdown. */
export function renderMarkdownTable(headers, aligns, rows, inline) {
  const columns = headers.map((label, i) => ({ key: label, label, align: aligns[i] ?? "" }));
  const body = rows.map((r) => Array.from({ length: columns.length }, (_, i) => r[i] ?? ""));
  alignNumbers(columns, body);
  const node = table({ type: "table", title: "", columns, rows: body, caption: "" }, { inline: inline ?? plainInline });
  node.classList.add("aicard--md");
  return node;
}

export function placeholder(label) {
  return h(
    "div",
    { class: "aicard aicard--pending", role: "status", "aria-live": "polite" },
    h("span", { class: "aicard-pending-label", text: label ? `Drawing ${label}` : "Drawing a card" }),
    h("span", { class: "aicard-pending-bar" }),
    h("span", { class: "aicard-pending-bar is-short" }),
  );
}

export function unreadable(source) {
  const raw = String(source ?? "").trim();
  return h(
    "details",
    { class: "aicard-fallback" },
    h("summary", { text: "This card could not be shown." }),
    raw ? h("pre", null, h("code", { text: raw })) : null,
  );
}
