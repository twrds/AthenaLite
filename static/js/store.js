/**
 * The page's state and a tiny signal bus.
 *
 * `state` holds what several views share (what `/api/state` returned, the
 * live stream's status). Views call `on(name, fn)` for the signals they care
 * about; `on` returns a function that removes the listener.
 *
 * Signals: `boot` (state loaded or reloaded), `route`, `live`,
 * `live:<topic>`, `egress` (today's count changed), `prefs`.
 */

export const state = {
  boot: null,
  route: { name: "chat", sub: "" },
  live: "closed",
  // Who this page is (`/api/session`): this computer, or another device over the tailnet.
  session: { remote: false, signedIn: true, device: null },
};

/** True on another device: things that change the computer Project Athena runs on are changed there. */
export function remote() {
  return Boolean(state.session?.remote);
}

export function setSession(session) {
  state.session = { remote: false, signedIn: true, device: null, ...(session ?? {}) };
  emit("session", state.session);
}

const listeners = new Map();

export function on(name, fn) {
  if (!listeners.has(name)) listeners.set(name, new Set());
  listeners.get(name).add(fn);
  return () => listeners.get(name)?.delete(fn);
}

export function emit(name, data) {
  for (const fn of [...(listeners.get(name) ?? [])]) {
    try {
      fn(data);
    } catch (error) {
      console.error(`listener for ${name} failed`, error);
    }
  }
}

export function setBoot(boot) {
  state.boot = boot;
  emit("boot", boot);
}

export function setEgress(summary) {
  if (!state.boot) return;
  state.boot.egress = { ...state.boot.egress, ...summary };
  emit("egress", state.boot.egress);
}

export function setPrefs(prefs) {
  if (!state.boot) return;
  state.boot.prefs = { ...state.boot.prefs, ...prefs };
  emit("prefs", state.boot.prefs);
}

export function setLiveState(value) {
  state.live = value;
  emit("live", value);
}

export function noteLive(topic, data) {
  emit(`live:${topic}`, data);
}

/** For tests. */
export function reset() {
  listeners.clear();
  state.boot = null;
  state.route = { name: "chat", sub: "" };
  state.live = "closed";
  state.session = { remote: false, signedIn: true, device: null };
}
