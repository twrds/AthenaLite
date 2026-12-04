/**
 * Start the page: load `/api/state`, then show first run or the app.
 * Routing is the URL hash (`#/mail`, `#/settings/privacy`), so a reload stays
 * where it was.
 *
 * Under 720 px the page shows the phone layout (static/js/phone/shell.js,
 * docs/PLAN-mobile.md): Chat, Notes and Apps as floating tabs and a drawer in
 * place of the side bar, Home for a new chat, and the rest in the full
 * version. It is picked at start and again when the width crosses 720 px.
 */

import { api } from "./api.js";
import { $, h, mount } from "./dom.js";
import * as live from "./live.js";
import * as native from "./native.js";
import { AREAS, renderRail } from "./rail.js";
import * as store from "./store.js";
import { toast } from "./ui.js";
import { renderAgents } from "./views/agents.js";
import { renderApps } from "./views/apps.js";
import { renderCalendar } from "./views/calendar.js";
import { loadSessions, renderChat } from "./views/chat.js";
import { renderMail } from "./views/mail.js";
import { renderNotes } from "./views/notes.js";
import { renderPlaceholder } from "./views/placeholder.js";
import { renderSettings } from "./views/settings.js";
import { renderSignIn } from "./views/signin.js";
import { renderVault } from "./views/vault.js";
import { renderWelcome } from "./views/welcome.js";
import { renderDrawer } from "./phone/drawer.js";
import { renderHome } from "./phone/home.js";
import { renderPhoneSettings } from "./phone/settings.js";
import { followKeyboard, menuButton, narrow, PHONE_AREAS, phoneSwitch, renderElsewhere, renderTabs, wantPhone } from "./phone/shell.js";
import * as share from "./phone/share.js";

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
let disposeTabs = null;
let disposeDrawer = null;
let disposeKeyboard = null;
let phone = false;
const PHONE_NAMES = new Set(PHONE_AREAS.map((a) => a.name));

/** Which screen a route is: on the phone the areas left out are a screen of their own. */
export function screenOf(route, onPhone) {
  if (!onPhone) return route.name;
  if (!PHONE_NAMES.has(route.name)) return `elsewhere:${route.name}`;
  return route.name;
}

/** On the phone, the drawer's menu button at the left of a screen's own top row (until stage 3 redoes them). */
function addMenuButton(el) {
  if (el.querySelector(".p-menu")) return;
  el.querySelector(".bar, .tree-head, .nt-list-head")?.prepend(menuButton());
}

function showView() {
  const main = $("#main");
  const route = parseHash(location.hash);
  store.state.route = route;
  store.emit("route", route);
  // On the phone, #/chat and #/chat/new are Home: a new chat.
  const viewRoute = phone && route.name === "chat" && route.sub === "new" ? { ...route, sub: "" } : route;
  const screen = screenOf(route, phone);
  if (current?.name === screen && current.view.update) {
    current.view.update(viewRoute);
    return;
  }
  disposeView?.();
  const home = phone && route.name === "chat" && !viewRoute.sub ? renderHome() : null;
  const view = screen.startsWith("elsewhere:") ? renderElsewhere(route, { onLayout: showShell })
    : route.name === "settings" ? (phone ? renderPhoneSettings({ onLayout: showShell }) : renderSettings(route))
      : route.name === "chat" ? renderChat(viewRoute, { hello: home ? () => home : null })
          : route.name === "vault" ? renderVault(route)
            : route.name === "mail" ? renderMail(route)
              : route.name === "calendar" ? renderCalendar(route)
                : route.name === "notes" ? renderNotes(route)
                  : route.name === "agents" ? renderAgents(route)
                    : route.name === "apps" ? renderApps(route) : renderPlaceholder(route);
  mount(main, view.el);
  if (phone && route.name !== "chat") addMenuButton(view.el);
  disposeView = view.dispose ?? null;
  current = { name: screen, view };
  document.title = route.name === "settings" ? "Settings · Project Athena" : `${AREAS.find((a) => a.name === route.name)?.label} · Project Athena`;
}

function showShell() {
  const app = $("#app");
  app.classList.remove("bare");
  phone = wantPhone();
  app.classList.toggle("phone", phone);
  document.documentElement.classList.toggle("phone-page", phone);
  disposeRail?.();
  disposeRail = null;
  disposeTabs?.();
  disposeTabs = null;
  disposeDrawer?.();
  disposeDrawer = null;
  disposeKeyboard?.();
  disposeKeyboard = null;
  app.querySelector(":scope > .p-tabs")?.remove();
  if (phone) {
    $("#rail").replaceChildren();
    const tabs = renderTabs();
    app.append(tabs.el);
    disposeTabs = () => { tabs.dispose(); tabs.el.remove(); };
    const drawer = renderDrawer();
    app.append(drawer.el);
    disposeDrawer = drawer.dispose;
    disposeKeyboard = followKeyboard(app);
  } else {
    disposeRail = renderRail($("#rail"));
    // The full layout on a phone: the way back to the phone layout.
    if (narrow()) $("#rail").append(phoneSwitch({ onLayout: showShell }));
  }
  window.removeEventListener("hashchange", showView);
  window.addEventListener("hashchange", showView);
  window.removeEventListener("resize", onResize);
  window.addEventListener("resize", onResize);
  disposeView?.();
  disposeView = null;
  current = null;
  showView();
}

let resizeTimer = 0;

function onResize() {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    if ($("#app").classList.contains("bare")) return;
    const wasNarrow = $("#rail").querySelector(".phone-switch") !== null;
    if (wantPhone() !== phone || (!phone && narrow() !== wasNarrow)) showShell();
  }, 120);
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

function showSignIn() {
  $("#app").classList.add("bare");
  disposeView?.();
  current = null;
  const view = renderSignIn({ onDone: () => boot() });
  mount($("#main"), view.el);
  disposeView = view.dispose ?? null;
  document.title = "Sign in · Project Athena";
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
  store.on("live:chats", (event) => {
    native.chatFinished(event, store.state.chats ?? []);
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
  // After a restart (an update on the computer Project Athena runs on), a new version reloads the page.
  let wasOpen = false;
  store.on("live", async (value) => {
    if (value !== "open") return;
    if (!wasOpen) {
      wasOpen = true;
      return;
    }
    try {
      const health = await api.get("/api/health");
      if (health.version && store.state.boot?.version && health.version !== store.state.boot.version) {
        toast("Project Athena was updated. Loading the new version...");
        setTimeout(() => location.reload(), 1500);
      }
    } catch {
      /* asked again on the next reconnect */
    }
  });
  live.start();
}

let wired = false;

let signinWired = false;

export async function boot() {
  let data;
  try {
    // Another device over the tailnet signs in once with a code (src/devices.py).
    // A refusal other than sign-in shows with /api/state's own answer below.
    store.setSession(await api.get("/api/session").catch((error) => {
      if (error.kind === "signin") throw error;
      return {};
    }));
    if (!store.state.session.signedIn) {
      showSignIn();
      return;
    }
    data = await api.get("/api/state");
  } catch (error) {
    if (error.kind === "signin") {
      showSignIn();
      return;
    }
    showError(error.message);
    return;
  }
  if (!signinWired) {
    signinWired = true;
    // The key was removed on the computer: sign in again.
    window.addEventListener("athena:signin", () => {
      store.setSession({ ...store.state.session, signedIn: false, device: null });
      live.stop();
      showSignIn();
    });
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
    // In the phone app: what other apps shared to Project Athena (stage 6).
    if (wantPhone()) share.watch();
  } else {
    showWelcome();
  }
}

export const ready = boot();
