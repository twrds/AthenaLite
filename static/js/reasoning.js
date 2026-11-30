/**
 * How much a model thinks before it answers, chosen per model (src/reasoning.py).
 *
 * The server sends its name table, the choices made and the models whose
 * server refused the setting (boot `reasoning`). A model takes levels (Auto,
 * Off, Low, Medium, High), only a switch (Auto, Off, On), or nothing, and the
 * chat box shows only what it takes.
 */

import { api } from "./api.js";
import * as store from "./store.js";

export const ROWS = {
  levels: [
    ["auto", "Auto", "The model decides, as it does by default."],
    ["off", "Off", "Answers straight away. Fastest, least careful."],
    ["low", "Low", "A little thinking. Good for most chat."],
    ["medium", "Medium", "More care for plans, numbers and code."],
    ["high", "High", "The most care. Slow, and fills the context faster."],
  ],
  switch: [
    ["auto", "Auto", "The model decides, as it does by default."],
    ["off", "Off", "No thinking. Much faster, and the chat stays small."],
    ["on", "On", "Thinks before answering. Slower, and uses room."],
  ],
};

const O_SERIES = /(?:^|[^a-z0-9])o[134](?:$|[^a-z0-9])/;

function state() {
  return store.state.boot?.reasoning ?? { table: [], choices: {}, refused: [] };
}

/** The same key the server keeps choices under (chat.reasoning_key). */
export function keyOf(model) {
  return `${model?.endpointId || model?.provider || ""}|${model?.model || ""}`;
}

/** "levels", "switch" or "" for a model, as the server's table says; "" once its server refused the setting. */
export function controlOf(model) {
  if (!model?.model) return "";
  const { table = [], refused = [] } = state();
  if (refused.includes(keyOf(model))) return "";
  const lower = model.model.toLowerCase();
  if (O_SERIES.test(lower)) return "levels";
  const row = table.find(([needle]) => lower.includes(needle));
  return row ? row[1] : "";
}

export function chosen(model) {
  const level = state().choices?.[keyOf(model)] ?? "auto";
  const kind = controlOf(model);
  return (ROWS[kind] ?? []).some(([key]) => key === level) ? level : "auto";
}

export function labelOf(model) {
  const level = chosen(model);
  return (ROWS[controlOf(model)] ?? []).find(([key]) => key === level)?.[1] ?? "Auto";
}

/** Keep a choice for a model, on the server and in the page. */
export async function choose(model, level) {
  const { choices } = await api.post("/api/chat/reasoning", { model, level });
  const boot = store.state.boot ?? (store.state.boot = {});
  boot.reasoning = { ...state(), choices };
  return choices;
}
