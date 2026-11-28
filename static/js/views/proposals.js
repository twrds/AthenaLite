/**
 * What Claude Desktop made or changed, under Needs you on Home.
 *
 * Each card comes from src/proposals.py `view()`: a new agent, workflow or
 * schedule (made switched off) with Turn on and Keep off; a new app with Add
 * the app and Discard; a change to one with what it changes, as it reads now
 * and after, with Apply and Discard. Nothing Claude made runs until then.
 */

import { api } from "../api.js";
import { clockTime, dayLabel, h } from "../dom.js";
import { icon } from "../icons.js";
import { toast } from "../ui.js";

/** A long value starts folded to a few lines. */
const LONG = 240;
/** Fields that hold code, shown in the mono font with their spacing. */
const CODE = new Set(["Python"]);

const OPEN_WORDS = { agent: "Open the agent", workflow: "Open the workflow", app: "Open the app" };

function when(ms) {
  if (!ms) return "";
  const day = dayLabel(ms);
  return day === "Today" ? clockTime(ms) : `${day}, ${clockTime(ms)}`;
}

/** The buttons a proposal gets: [primary word, other word, what each says after]. */
export function proposalWords(p) {
  if (p.gone) return { apply: "", discard: "Discard", applied: "", discarded: "Discarded." };
  if (p.action === "edit") return { apply: "Apply", discard: "Discard", applied: "Applied.", discarded: "Discarded." };
  if (p.kind === "app") return { apply: "Add the app", discard: "Discard", applied: "The app is added.", discarded: "Discarded." };
  return { apply: "Turn on", discard: "Keep off", applied: "Turned on.", discarded: "It stays off." };
}

function folded(text, cls) {
  const value = String(text ?? "");
  const block = h("div", { class: `prop-text ${cls}`, text: value || "None" });
  if (!value) block.classList.add("faint");
  if (value.length <= LONG && value.split("\n").length <= 4) return block;
  block.classList.add("folded");
  const more = h("button", { class: "more prop-more", type: "button", "aria-expanded": "false", text: "Show all" });
  more.addEventListener("click", () => {
    const open = block.classList.toggle("folded") === false;
    more.textContent = open ? "Show less" : "Show all";
    more.setAttribute("aria-expanded", String(open));
  });
  return h("div", null, block, more);
}

function summaryRows(rows) {
  return h("div", { class: "prop-rows" }, rows.map((row) => h("div", { class: "prop-row" },
    h("span", { class: "prop-label", text: row.label }),
    folded(row.value, `prop-value${CODE.has(row.label) ? " code" : ""}`))));
}

function changeRows(changes) {
  return h("div", { class: "prop-rows" }, changes.map((c) => h("div", { class: "prop-row prop-change", dataset: { field: c.label } },
    h("span", { class: "prop-label", text: c.label }),
    h("div", { class: "prop-pair" },
      h("div", { class: "prop-side" }, h("span", { class: "prop-side-t", text: "Now" }), folded(c.before, `prop-before${CODE.has(c.label) ? " code" : ""}`)),
      h("div", { class: "prop-side" }, h("span", { class: "prop-side-t", text: "After" }), folded(c.after, `prop-after${CODE.has(c.label) ? " code" : ""}`))))));
}

/** One card. `onDone(id)` after it was answered, `onError()` when that failed. */
export function proposalCard(p, { onDone, onError } = {}) {
  const words = proposalWords(p);
  let busy = false;
  const buttons = [];

  async function answer(apply) {
    if (busy) return;
    busy = true;
    for (const b of buttons) b.disabled = true;
    try {
      await api.post(`/api/claude/proposals/${encodeURIComponent(p.id)}/${apply ? "apply" : "discard"}`, {});
      toast(apply ? words.applied : words.discarded);
      onDone?.(p.id);
    } catch (error) {
      toast(error.message);
      busy = false;
      for (const b of buttons) b.disabled = false;
      onError?.();
    }
  }

  if (words.apply) buttons.push(h("button", { class: "btn sm primary", type: "button", text: words.apply, onclick: () => answer(true) }));
  buttons.push(h("button", { class: `btn sm${words.apply ? "" : " primary"}`, type: "button", text: words.discard, onclick: () => answer(false) }));
  const open = p.link && !p.gone ? h("a", { class: "btn sm ghost", href: p.link, text: OPEN_WORDS[p.kind] ?? "Open" }) : null;
  const line = ["Proposed by Claude", p.kindLabel, when(p.at)].filter(Boolean).join(" · ");
  return h("div", { class: "need prop", dataset: { proposal: p.id, kind: p.kind, action: p.action }, role: "group", "aria-label": p.title },
    icon("spark"),
    h("div", { class: "need-body" },
      h("div", { class: "need-title", text: p.title }),
      h("div", { class: "faint small", text: line }),
      p.action === "edit" ? (p.changes?.length ? changeRows(p.changes) : null) : (p.summary?.length ? summaryRows(p.summary) : null),
      (p.notes ?? []).map((n) => h("p", { class: "prop-note", text: n })),
      h("div", { class: "acts" }, buttons, open)));
}
