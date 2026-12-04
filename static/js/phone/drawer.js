/**
 * The phone's drawer (docs/PLAN-mobile.md, stage 1): the whole screen over the page, blurred.
 *
 * The connection to the computer with its dot, Chat, Notes, Vault and Apps, then the chats,
 * newest first, grouped by day. New chat, Search and Settings sit as three icons where the tabs
 * are. It opens from the menu button in a screen's top bar (the store signal "drawer") and with
 * a swipe from the left edge; a tap on the page around the rows, a swipe to the left, Escape or
 * going anywhere closes it.
 */

import { api } from "../api.js";
import { h, mount } from "../dom.js";
import { icon } from "../icons.js";
import { marked } from "../rail.js";
import * as store from "../store.js";
import { connection, REACH_MS } from "./connection.js";
import { openSheet } from "./sheet.js";

/** How long the closing fade takes, in ms (static/css/phone.css). */
export const CLOSE_MS = 280;
/** A swipe that starts this close to the left edge opens the drawer. */
export const EDGE = 24;

const DAY = 86_400_000;

/** "Today", "Yesterday", "This week" or "Older", for a chat's last change. */
export function dayGroup(ms, now = Date.now()) {
  const start = new Date(now);
  start.setHours(0, 0, 0, 0);
  const today = start.getTime();
  if (ms >= today) return "Today";
  if (ms >= today - DAY) return "Yesterday";
  if (ms >= today - 6 * DAY) return "This week";
  return "Older";
}

const NAV = [
  { href: "#/chat", icon: "chat", label: "Chat" },
  { href: "#/notes", icon: "note", label: "Notes" },
  { href: "#/vault", icon: "folder", label: "Vault" },
  { href: "#/apps", icon: "apps", label: "Apps" },
];

export function renderDrawer() {
  const el = h("div", { class: "p-drawer", hidden: true, role: "dialog", "aria-modal": "true", "aria-label": "Menu" });
  let open = false;
  let timer = 0;
  let before = null;

  function dot() {
    const c = connection();
    return h("div", { class: "p-conn p-in", role: "status" }, h("span", { class: `p-dot ${c.level}`, "aria-hidden": "true" }), h("span", { text: c.text }));
  }

  function chatRows() {
    const groups = new Map();
    for (const chat of store.state.chats ?? []) {
      const name = dayGroup(chat.updatedAt ?? 0);
      if (!groups.has(name)) groups.set(name, []);
      groups.get(name).push(chat);
    }
    if (!groups.size) return h("p", { class: "p-dr-empty", text: "No chats yet." });
    return [...groups].map(([name, chats]) => [
      h("div", { class: "p-dr-sec", text: name }),
      chats.map((c) => h("a", { class: "p-dc", href: `#/chat/${encodeURIComponent(c.id)}` },
        h("span", { class: "p-dc-t", text: c.title }),
        c.running ? h("span", { class: "p-run", "aria-label": "Answering" }) : null)),
    ]);
  }

  function paint() {
    let n = 0;
    const lag = (node) => {
      node.style.animationDelay = `${(n++) * 35}ms`;
      return node;
    };
    const list = h("div", { class: "p-dr-list p-in" }, h("div", { class: "p-dr-sec top", text: "Chats" }), chatRows());
    mount(el,
      h("div", { class: "p-dr-head p-in" }, h("i", { class: "mark", "aria-hidden": "true" }), h("b", { text: "Project Athena" })),
      lag(dot()),
      NAV.map((item) => lag(h("a", { class: "p-nav p-in", href: item.href }, icon(item.icon, { size: 24 }), h("span", { text: item.label })))),
      lag(list),
      h("nav", { class: "p-tabs p-dr-tabs", "aria-label": "Drawer" }, h("div", { class: "p-tabs-row" },
        h("span", { class: "p-ind", "aria-hidden": "true" }),
        h("a", { class: "p-tab", href: "#/chat", "aria-label": "New chat", title: "New chat" }, icon("compose", { size: 24 })),
        h("button", { class: "p-tab", type: "button", "aria-label": "Search chats", title: "Search chats", onclick: () => searchSheet() }, icon("search", { size: 24 })),
        h("a", { class: "p-tab", href: "#/settings", "aria-label": "Settings", title: "Settings" }, icon("settings", { size: 24 })))));
  }

  function show() {
    if (open) return;
    open = true;
    before = document.activeElement;
    clearTimeout(timer);
    paint();
    el.classList.remove("closing");
    el.hidden = false;
    document.addEventListener("keydown", onKey, true);
    // Yellow turns red once reconnecting has lasted long enough.
    if (connection().level === "warn") timer = setTimeout(() => open && el.querySelector(".p-conn")?.replaceWith(dot()), REACH_MS);
    queueMicrotask(() => el.querySelector(".p-nav")?.focus());
  }

  function hide() {
    if (!open) return;
    open = false;
    document.removeEventListener("keydown", onKey, true);
    el.classList.add("closing");
    clearTimeout(timer);
    timer = setTimeout(() => {
      el.hidden = true;
      el.classList.remove("closing");
    }, CLOSE_MS);
    if (before?.isConnected) before.focus?.();
  }

  function onKey(event) {
    if (event.key === "Escape" && !document.querySelector(".p-sheet-layer")) {
      event.preventDefault();
      hide();
    }
  }

  /** Search every chat, in a sheet over the drawer. */
  function searchSheet() {
    const input = h("input", { class: "p-field-input", type: "search", placeholder: "Search chats", "aria-label": "Search chats", autocomplete: "off", spellcheck: "false" });
    const results = h("div", { class: "p-search-results", role: "list" });
    let asked = 0;
    let wait = 0;
    const sheet = openSheet({ title: "Search", tall: true, body: [h("label", { class: "p-field" }, icon("search", { size: 17 }), input), results] });
    input.addEventListener("input", () => {
      clearTimeout(wait);
      const q = input.value.trim();
      if (!q) {
        mount(results);
        return;
      }
      wait = setTimeout(async () => {
        const mine = ++asked;
        try {
          const data = await api.get(`/api/chat/search?q=${encodeURIComponent(q)}`);
          if (mine !== asked) return;
          const found = data.results ?? [];
          mount(results, found.length ? found.map((r) => {
            const match = r.matches?.[0];
            return h("a", { class: "p-hit", role: "listitem", href: `#/chat/${encodeURIComponent(r.sessionId)}`, onclick: () => sheet.close() },
              h("span", { class: "p-hit-t", text: r.title ?? "" }),
              match ? h("span", { class: "p-hit-s" }, marked(match.snippet ?? "", match.hits)) : null);
          }) : h("p", { class: "p-dr-empty", text: "No chats found." }));
        } catch {
          /* the results stay */
        }
      }, 200);
    });
  }

  // A tap on the page around the rows closes it; a tap on a link closes it as the page changes.
  el.addEventListener("click", (event) => {
    if (event.target.closest("a[href]")) hide();
    else if (event.target === el || event.target.classList.contains("p-dr-list")) hide();
  });
  // Swipe left to close.
  let x0 = null;
  el.addEventListener("touchstart", (event) => { x0 = event.touches[0]?.clientX ?? null; }, { passive: true });
  el.addEventListener("touchend", (event) => {
    const x1 = event.changedTouches[0]?.clientX;
    if (x0 !== null && x1 !== undefined && x1 - x0 < -60) hide();
    x0 = null;
  });

  const offChats = store.on("chats", () => {
    if (!open) return;
    const list = el.querySelector(".p-dr-list");
    if (list) mount(list, h("div", { class: "p-dr-sec top", text: "Chats" }), chatRows());
  });
  const offLive = store.on("live", () => {
    if (open) el.querySelector(".p-conn")?.replaceWith(dot());
  });
  const offSignal = store.on("drawer", () => show());

  // Swipe from the left edge to open.
  let edge = null;
  const onStart = (event) => {
    const x = event.touches[0]?.clientX ?? 999;
    edge = !open && x <= EDGE ? x : null;
  };
  const onEnd = (event) => {
    const x = event.changedTouches[0]?.clientX;
    if (edge !== null && x !== undefined && x - edge > 60) show();
    edge = null;
  };
  document.addEventListener("touchstart", onStart, { passive: true });
  document.addEventListener("touchend", onEnd);

  return {
    el,
    open: show,
    close: hide,
    isOpen: () => open,
    dispose: () => {
      offChats();
      offLive();
      offSignal();
      clearTimeout(timer);
      document.removeEventListener("keydown", onKey, true);
      document.removeEventListener("touchstart", onStart);
      document.removeEventListener("touchend", onEnd);
      el.remove();
    },
  };
}
