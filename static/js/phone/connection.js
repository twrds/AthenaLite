/**
 * How the page's connection to the computer is doing, for the dot in the phone's drawer and
 * Settings: from the live stream (static/js/live.js).
 *
 * - "ok", green: the stream is open.
 * - "warn", yellow: it is reconnecting, or has not opened yet.
 * - "bad", red: it has been reconnecting for REACH_MS or more.
 */

import * as store from "../store.js";

/** How long reconnecting may last before the computer counts as not reachable. */
export const REACH_MS = 20_000;

let since = Date.now();

store.on("live", (value) => {
  if (value === "open") since = 0;
  else if (!since) since = Date.now();
});

/** The computer's name, as it calls itself (`/api/session`). */
export function computerName() {
  return store.state.session?.computer || "this computer";
}

export function connection(now = Date.now()) {
  const live = store.state.live;
  const level = live === "open" ? "ok" : live === "reconnecting" && since && now - since >= REACH_MS ? "bad" : "warn";
  const name = computerName();
  const text = level === "ok" ? `Connected to ${name}` : level === "warn" ? `Reconnecting to ${name}` : `Can't reach ${name}`;
  const short = level === "ok" ? "Connected" : level === "warn" ? "Reconnecting" : "Not reachable";
  return { level, text, short };
}

/** For tests. */
export function _since(value) {
  since = value;
}
