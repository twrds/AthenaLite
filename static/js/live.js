/**
 * The live stream: one connection to `/api/live` for the life of the page.
 * Every event becomes a store signal, `live:<topic>`. EventSource reconnects
 * by itself and the last event id makes the server replay what was missed.
 */

import * as store from "./store.js";

export const TOPICS = ["prefs", "egress", "chats", "vault", "graph", "mail", "calendar", "updates", "agents", "apps", "connections", "skills", "memory", "notes", "tokens", "devices"];

let source = null;
let lastId = "0";

export function start({ EventSourceImpl = globalThis.EventSource } = {}) {
  if (source || typeof EventSourceImpl !== "function") return null;
  source = new EventSourceImpl(`/api/live?after=${encodeURIComponent(lastId)}`);
  for (const topic of TOPICS) source.addEventListener(topic, (event) => deliver(topic, event));
  source.onopen = () => store.setLiveState("open");
  source.onerror = () => {
    store.setLiveState("reconnecting");
    // Closed for good (the server restarted with a non-stream answer): make a new one.
    if (source?.readyState === 2) {
      source = null;
      setTimeout(() => start({ EventSourceImpl }), 3000);
    }
  };
  return source;
}

export function stop() {
  source?.close();
  source = null;
  store.setLiveState("closed");
}

export function deliver(topic, event) {
  if (event?.lastEventId) lastId = String(event.lastEventId);
  let data = {};
  try {
    data = JSON.parse(event?.data || "{}");
  } catch {
    data = {};
  }
  store.noteLive(topic, data);
}
