/**
 * The phone layout (docs/PLAN-project-athena.md part 3, redone in docs/PLAN-mobile.md): the
 * same address, the same server, a layout for a narrow screen. Under 720 px the page shows Chat,
 * Notes and Apps as three floating icons at the bottom, with a highlight that slides to the one
 * picked, and a drawer (phone/drawer.js) with Vault, the chats and Settings. Chat opens on Home
 * (phone/home.js). Each area is the desktop's own view, laid out for a phone by
 * static/css/phone.css under `.phone`.
 *
 * Mail, Calendar, Agents and Workflows are not in the phone layout. "Full version" (in Settings)
 * shows the desktop layout, and the choice is kept on this device until "Phone version"
 * switches back.
 */

import { h } from "../dom.js";
import { icon } from "../icons.js";
import * as store from "../store.js";

export const PHONE_WIDTH = 720;
export const LAYOUT_KEY = "athena-lite-layout";

/** The screens the phone layout has. */
export const PHONE_AREAS = [
  { name: "chat", label: "Chat", icon: "chat" },
  { name: "notes", label: "Notes", icon: "note" },
  { name: "vault", label: "Vault", icon: "folder" },
  { name: "apps", label: "Apps", icon: "apps" },
  { name: "settings", label: "Settings", icon: "settings" },
];

/** The three at the bottom. */
export const TABS = ["chat", "notes", "apps"];

/** The tabs show on Home, the notes list and the apps list; a chat, a note, an app, the Vault and Settings have the room. */
export function tabsShown(route) {
  if (!route || !TABS.includes(route.name)) return false;
  return !route.sub || (route.name === "chat" && route.sub === "new");
}

const NAMES = { mail: "Mail", calendar: "Calendar", agents: "Agents", settings: "Settings" };

/** "full" when this device asked for the desktop layout, else "auto". */
export function chosenLayout() {
  try {
    return localStorage.getItem(LAYOUT_KEY) === "full" ? "full" : "auto";
  } catch {
    return "auto";
  }
}

export function chooseLayout(value) {
  try {
    if (value === "full") localStorage.setItem(LAYOUT_KEY, "full");
    else localStorage.removeItem(LAYOUT_KEY);
  } catch {
    /* private mode: for this page only */
  }
}

export function narrow(width = window.innerWidth ?? 1280) {
  return width < PHONE_WIDTH;
}

/** True when the page should show the phone layout. */
export function wantPhone(width = window.innerWidth ?? 1280) {
  return narrow(width) && chosenLayout() !== "full";
}

/** The floating tabs. The highlight sits under the current tab and slides when it changes. */
export function renderTabs() {
  const links = TABS.map((name) => {
    const area = PHONE_AREAS.find((a) => a.name === name);
    return h("a", { class: "p-tab", href: `#/${name}`, dataset: { area: name }, "aria-label": area.label, title: area.label }, icon(area.icon, { size: 24 }));
  });
  const ind = h("span", { class: "p-ind", "aria-hidden": "true" });
  const el = h("nav", { class: "p-tabs", "aria-label": "Main" }, h("div", { class: "p-tabs-row" }, ind, links));
  const mark = (route) => {
    const at = TABS.indexOf(route?.name);
    links.forEach((link, i) => {
      link.classList.toggle("on", i === at);
      if (i === at) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
    if (at >= 0) ind.style.setProperty("--at", String(at));
    const shown = tabsShown(route);
    el.hidden = !shown;
    document.querySelector("#app")?.classList.toggle("p-with-tabs", shown);
  };
  mark(store.state.route);
  const off = store.on("route", mark);
  return { el, dispose: () => { off(); document.querySelector("#app")?.classList.remove("p-with-tabs"); } };
}

/** An area that is only in the full layout. */
export function renderElsewhere(route, { onLayout }) {
  const name = NAMES[route.name] ?? "This page";
  const el = h("section", { class: "view phone-elsewhere", "aria-label": name },
    h("div", { class: "empty" }, h("div", null,
      h("i", { class: "mark", "aria-hidden": "true" }),
      h("p", { text: `${name} is in the full version.` }),
      h("p", { class: "faint small", text: "The phone layout has Chat, Notes, Vault and Apps." }),
      h("p", null, h("button", { class: "btn sm", type: "button", style: { marginTop: "12px" }, text: "Use the full version",
        onclick: () => { chooseLayout("full"); onLayout?.(); } })))));
  return { el };
}

/** In the full layout on a narrow screen: the way back. */
export function phoneSwitch({ onLayout }) {
  return h("button", { class: "phone-switch", type: "button", onclick: () => { chooseLayout("auto"); onLayout?.(); } },
    icon("back", { size: 14 }), "Phone version");
}

/** The round menu button at the left of a screen's top row: it opens the drawer (phone/drawer.js). */
export function menuButton() {
  return h("button", { class: "p-round p-menu", type: "button", "aria-label": "Menu", title: "Menu", onclick: (event) => {
    event.stopPropagation();
    store.emit("drawer");
  } }, icon("menu", { size: 20 }));
}

/**
 * Keep the page above the phone's keyboard: the layout gets the visible height (`--vvh`) and
 * follows the visible part when the browser scrolls it (`--vvtop`), so the chat box sits right
 * on top of the keyboard. Returns a function that stops it.
 */
export function followKeyboard(app) {
  const vv = window.visualViewport;
  if (!vv || !app) return () => {};
  // The keyboard is up when the visible part is much shorter than the tallest it has been at this
  // width. Not innerHeight: in the phone app's web view it shrinks with the keyboard too.
  let width = 0;
  let tallest = 0;
  const update = () => {
    if (vv.width !== width) {
      width = vv.width;
      tallest = 0;
    }
    tallest = Math.max(tallest, vv.height, window.innerHeight || 0);
    app.style.setProperty("--vvh", `${Math.round(vv.height)}px`);
    app.style.setProperty("--vvtop", `${Math.round(vv.offsetTop || 0)}px`);
    app.classList.toggle("p-kb", tallest - vv.height > 120);
  };
  update();
  vv.addEventListener("resize", update);
  vv.addEventListener("scroll", update);
  return () => {
    vv.removeEventListener("resize", update);
    vv.removeEventListener("scroll", update);
    app.style.removeProperty("--vvh");
    app.style.removeProperty("--vvtop");
    app.classList.remove("p-kb");
  };
}
