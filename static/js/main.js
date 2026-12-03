/**
 * Start the page: load `/api/state`, then show first run or the app.
 * Routing is the URL hash (`#/mail`, `#/settings/privacy`), so a reload stays
 * where it was.
 */

import { api } from "./api.js";
import { $, h, mount } from "./dom.js";
import * as live from "./live.js";
import { AREAS, renderRail } from "./rail.js";
import * as store from "./store.js";
import { renderAgents } from "./views/agents.js";
import { renderApps } from "./views/apps.js";
import { renderCalendar } from "./views/calendar.js";
import { loadSessions, renderChat } from "./views/chat.js";
import { renderMail } from "./views/mail.js";
import { renderNotes } from "./views/notes.js";
import { renderPlaceholder } from "./views/placeholder.js";
import { renderSettings } from "./views/settings.js";
import { renderVault } from "./views/vault.js";
import { renderWelcome } from "./views/welcome.js";

const NAMES = new Set([...AREAS.map((a) => a.name), "settings"]);

export function parseHash(hash) {
  const parts = String(hash || "").replace(/^#\/?/, "").split("/").filter(Boolean);
  const name = NAMES.has(parts[0]) ? parts[0] : "chat";
  if (name !== parts[0]) return { name, sub: "" };
  const rest = parts.slice(1).map((p) => {
    try {
      return decodeURIComponent(p);
    } catch {
      return p;
    }
  });
  return { name, sub: rest.join("/") };
}

let disposeView = null;
let current = null;
let disposeRail = null;

function showView() {
  const main = $("#main");
  const route = parseHash(location.hash);
  store.state.route = route;
  store.emit("route", route);
  if (current?.name === route.name && current.view.update) {
    current.view.update(route);
    return;
  }
  disposeView?.();
  const view = route.name === "settings" ? renderSettings(route)
    : route.name === "chat" ? renderChat(route)
      : route.name === "vault" ? renderVault(route)
        : route.name === "mail" ? renderMail(route)
          : route.name === "calendar" ? renderCalendar(route)
            : route.name === "notes" ? renderNotes(route)
            : route.name === "agents" ? renderAgents(route)
              : route.name === "apps" ? renderApps(route) : renderPlaceholder(route);
  mount(main, view.el);
  disposeView = view.dispose ?? null;
  current = { name: route.name, view };
  document.title = route.name === "settings" ? "Settings · Project Athena" : `${AREAS.find((a) => a.name === route.name)?.label} · Project Athena`;
}

function showShell() {
  $("#app").classList.remove("bare");
  disposeRail?.();
  disposeRail = renderRail($("#rail"));
  window.removeEventListener("hashchange", showView);
  window.addEventListener("hashchange", showView);
  showView();
}

function showWelcome() {
  $("#app").classList.add("bare");
  disposeView?.();
  current = null;
  const view = renderWelcome({
    onDone: async () => {
      store.setBoot(await api.get("/api/state"));
      await loadSessions();
      if (!location.hash) history.replaceState(null, "", "#/chat");
      showShell();
    },
  });
  mount($("#main"), view.el);
  disposeView = view.dispose ?? null;
  document.title = "Welcome · Project Athena";
}

function showError(message) {
  mount(
    $("#main"),
    h("div", { class: "empty" }, h("div", null,
      h("i", { class: "mark", "aria-hidden": "true" }),
      h("p", { text: message }),
      h("p", null, h("button", { class: "btn sm", style: { marginTop: "12px" }, onclick: () => boot(), text: "Try again" })),
    )),
  );
}

let egressTimer = null;

function wireLive() {
  store.on("live:egress", () => {
    clearTimeout(egressTimer);
    egressTimer = setTimeout(async () => {
      try {
        store.setEgress(await api.get("/api/egress/summary"));
      } catch {
        /* the line catches up on the next event */
      }
    }, 250);
  });
  let chatsTimer = null;
  store.on("live:chats", () => {
    clearTimeout(chatsTimer);
    chatsTimer = setTimeout(loadSessions, 200);
  });
  store.on("live:prefs", async (event) => {
    // Only the preferences the page shows; the Vault path and the like
    // arrive with their own answers.
    const shown = ["theme", "networkPolicy", "allowedHosts", "egressLog"];
    if (Array.isArray(event?.keys) && !event.keys.some((key) => shown.includes(key))) return;
    try {
      const prefs = await api.get("/api/prefs");
      store.setPrefs(prefs);
      window.__athenaTheme?.set(prefs.theme);
    } catch {
      /* stays as it was */
    }
  });
  live.start();
}

let wired = false;

export async function boot() {
  let data;
  try {
    data = await api.get("/api/state");
  } catch (error) {
    showError(error.message);
    return;
  }
  store.setBoot(data);
  window.__athenaTheme?.set(data.prefs?.theme ?? "system");
  if (!wired) {
    wired = true;
    wireLive();
  }
  if (data.setupDone) {
    await loadSessions();
    showShell();
  } else {
    showWelcome();
  }
}

export const ready = boot();
