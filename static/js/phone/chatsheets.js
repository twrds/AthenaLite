/**
 * The chat's sheets on a phone (docs/PLAN-mobile.md, stage 2).
 *
 * - The + sheet: Camera, Photos and Files; From the Vault; Search the web; Changes (Ask first or
 *   Auto); Reasoning, with the levels the model has.
 * - The model sheet: a search, the models grouped by where they run, what we know each can do,
 *   the current one checked. A group with many models opens in place.
 * - More under an answer: Save as note, and Share where the phone can share.
 *
 * The chat view (views/chat.js) owns the state; these only draw it and call back.
 */

import { api } from "../api.js";
import { h, mount } from "../dom.js";
import { icon } from "../icons.js";
import { modelName, sameModel } from "../modelmenu.js";
import * as reasoning from "../reasoning.js";
import * as store from "../store.js";
import { toast } from "../ui.js";
import { openSheet } from "./sheet.js";

/** Models in one group above which the group shows as one row that opens it. */
export const FOLD_FROM = 8;

/** A switch: a button with aria-pressed. */
export function switchButton(on, onChange, label) {
  const el = h("button", { class: "p-sw", type: "button", role: "switch", "aria-checked": String(on), "aria-label": label });
  el.addEventListener("click", () => {
    const now = el.getAttribute("aria-checked") !== "true";
    el.setAttribute("aria-checked", String(now));
    onChange(now);
  });
  return el;
}

/** A segmented control whose highlight slides to the choice picked. `options` is [[key, name], ...]. */
export function segmented(options, value, onPick, label) {
  const thumb = h("span", { class: "p-thumb", "aria-hidden": "true" });
  const el = h("div", { class: "p-segs", role: "radiogroup", "aria-label": label, style: `--n:${options.length}` }, thumb);
  const place = (key) => {
    const at = Math.max(0, options.findIndex(([k]) => k === key));
    el.style.setProperty("--at", String(at));
    for (const b of el.querySelectorAll("button")) b.setAttribute("aria-checked", String(b.dataset.key === key));
  };
  for (const [key, name] of options) {
    el.append(h("button", { type: "button", role: "radio", dataset: { key }, text: name, onclick: () => { place(key); onPick(key); } }));
  }
  place(value);
  return el;
}

function row(ic, title, { sub = "", end = null, onclick = null, below = null } = {}) {
  const inner = [h("span", { class: "p-ic" }, icon(ic, { size: 18 })),
    h("span", { class: "p-tx" }, h("span", { class: "p-t", text: title }), sub ? h("span", { class: "p-s", text: sub }) : null), end];
  const top = onclick ? h("button", { class: "p-row", type: "button", onclick }, inner) : h("div", { class: "p-row" }, inner);
  return below ? h("div", { class: "p-row-wrap" }, top, h("div", { class: "p-row-below" }, below)) : top;
}

/**
 * The + sheet. `chat` has: web, mode, model, pickFiles(kind) with kind "camera", "photos" or
 * "files", fromVault(), setWeb(on), setMode(mode), onReasoning().
 */
export function plusSheet(chat) {
  let sheet = null;
  const tile = (ic, name, kind) => h("button", { class: "p-tile", type: "button", onclick: () => { sheet.close(); chat.pickFiles(kind); } },
    icon(ic, { size: 24 }), h("span", { text: name }));
  const model = chat.model;
  const kind = reasoning.controlOf(model);
  const think = kind ? row("spark", "Reasoning", {
    below: segmented(reasoning.ROWS[kind].map(([key, name]) => [key, name]), reasoning.chosen(model), async (key) => {
      try {
        await reasoning.choose(model, key);
      } catch (error) {
        toast(error.message);
      }
      chat.onReasoning?.();
    }, "Reasoning"),
  }) : null;
  const body = [
    h("div", { class: "p-tiles" }, tile("camera", "Camera", "camera"), tile("image", "Photos", "photos"), tile("file", "Files", "files")),
    h("div", { class: "p-grp" },
      row("folder", "From the Vault", { sub: "A file, an email, a chat or a workflow", end: icon("chevron", { size: 16 }),
        onclick: () => { sheet.close(); chat.fromVault(); } }),
      row("globe", "Search the web", { end: switchButton(chat.web, (on) => chat.setWeb(on), "Search the web") }),
      row("shield", "Changes", { end: segmented([["ask", "Ask first"], ["auto", "Auto"]], chat.mode, (m) => chat.setMode(m), "Changes") }),
      think),
  ];
  sheet = openSheet({ body, label: "Add to this message" });
  return sheet;
}

/** "27B" from "qwen3.8:27b", "109B" from "llama4:16x17b" is not guessed: only a plain size. */
export function sizeOf(name) {
  const match = String(name ?? "").toLowerCase().match(/(?:^|[:\-_ ])(\d+(?:\.\d+)?)b(?:$|[\-_ ])/);
  return match ? `${match[1]}B` : "";
}

/** What we know a model can do, for the line under its name. */
export function modelNote(model) {
  return [sizeOf(model.model), reasoning.controlOf(model) ? "thinks" : ""].filter(Boolean).join(" · ");
}

/** Where a group of models runs, for its heading. */
export function groupTitle(group) {
  const computer = store.state.session?.computer || "This computer";
  if (group.kind === "cloud") return `Cloud · ${group.label}`;
  if (group.kind === "local") return `${computer} · ${group.label}`;
  return group.label;
}

/** The model sheet. `current()` is the model in use, `onPick(model)` is called with the one picked. */
export function modelSheet({ current, onPick }) {
  let groups = null;
  let error = "";
  const opened = new Set();
  const input = h("input", { class: "p-field-input", type: "search", placeholder: "Search models", "aria-label": "Search models",
    autocomplete: "off", spellcheck: "false" });
  const list = h("div", { class: "p-model-list", role: "listbox", "aria-label": "Models" });
  const computer = store.state.session?.computer || "this computer";
  const foot = h("p", { class: "p-sheet-foot", text: `Local models run on ${computer}. The phone only shows the answers.` });
  const sheet = openSheet({ title: "Model", tall: true, body: [h("label", { class: "p-field" }, icon("search", { size: 17 }), input), list, foot] });

  const modelRow = (m) => {
    const on = sameModel(m, current());
    const note = modelNote(m);
    return h("button", { class: "p-row plain", type: "button", role: "option", "aria-selected": String(on), title: m.model,
      onclick: () => { sheet.close(); onPick(m); } },
    h("span", { class: "p-tx" }, h("span", { class: "p-t", text: modelName(m) }), note ? h("span", { class: "p-s", text: note }) : null),
    on ? icon("check", { size: 20 }) : null);
  };

  function paint() {
    if (!groups) {
      mount(list, h("p", { class: "p-dr-empty", text: "Looking for models..." }));
      return;
    }
    const query = input.value.trim().toLowerCase();
    const parts = [];
    groups.forEach((g, i) => {
      const models = g.models ?? [];
      const shown = query ? models.filter((m) => `${m.display} ${m.model}`.toLowerCase().includes(query)) : models;
      if (query && !shown.length) return;
      parts.push(h("div", { class: "p-glabel", text: groupTitle(g) }));
      if (!models.length) {
        parts.push(h("div", { class: "p-grp" }, row("globe", g.label, { sub: "Not reachable" })));
        return;
      }
      const holds = models.some((m) => sameModel(m, current()));
      if (!query && models.length > FOLD_FROM && !opened.has(i) && !holds) {
        parts.push(h("div", { class: "p-grp" }, row(g.kind === "cloud" ? "globe" : "computer", `${models.length} models`, {
          sub: g.kind === "cloud" ? `Sent to ${g.label} when you use them` : "", end: icon("chevron", { size: 16 }),
          onclick: () => { opened.add(i); paint(); },
        })));
        return;
      }
      parts.push(h("div", { class: "p-grp" }, shown.map(modelRow)));
    });
    if (!parts.length) parts.push(h("p", { class: "p-dr-empty", text: error || (query ? "No model matches." : "No models found. Add one on the computer, in Settings, Models.") }));
    mount(list, parts);
  }

  input.addEventListener("input", paint);
  paint();
  api.get("/api/chat/models").then((data) => {
    groups = data.groups ?? [];
  }).catch((err) => {
    groups = [];
    error = err.message;
  }).finally(paint);
  return sheet;
}

/** More under an answer: Save as note, Share. */
export function answerSheet(text, { title = "" } = {}) {
  let sheet = null;
  const save = async () => {
    sheet.close();
    try {
      const { note } = await api.post("/api/notes", { title: title || "From a chat", body: text });
      toast(`Saved as the note ${note.title ?? note.path}.`);
    } catch (error) {
      toast(error.message);
    }
  };
  const share = async () => {
    sheet.close();
    try {
      await navigator.share({ text });
    } catch {
      /* closed without sharing */
    }
  };
  sheet = openSheet({ label: "Answer", body: h("div", { class: "p-grp" },
    row("note", "Save as note", { onclick: save }),
    typeof navigator.share === "function" ? row("out", "Share", { onclick: share }) : null) });
  return sheet;
}
