/**
 * The phone layout (docs/PLAN-project-athena.md, part 3): the same address,
 * the same server, a layout for a narrow screen. Under 720 px the page shows a
 * bar at the bottom with Chat, Notes, Vault and Apps, and More (Full version,
 * Sign out). Each area is the desktop's own view, laid out for a phone by
 * static/css/phone.css under `.phone`; only the chat list is the phone's own
 * (phone/chats.js), as the desktop keeps it in the side bar.
 *
 * Mail, Calendar, Agents, Workflows and Settings are not in the phone layout.
 * "Full version" shows the desktop layout, and the choice is kept on this
 * device until "Phone version" switches back.
 */

import { api } from "../api.js";
import { h, mount } from "../dom.js";
import { icon } from "../icons.js";
import * as store from "../store.js";

export const PHONE_WIDTH = 720;
export const LAYOUT_KEY = "athena-lite-layout";

export const PHONE_AREAS = [
  { name: "chat", label: "Chat", icon: "chat" },
  { name: "notes", label: "Notes", icon: "pen" },
  { name: "vault", label: "Vault", icon: "folder" },
  { name: "apps", label: "Apps", icon: "apps" },
];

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

/** The bottom bar. `onLayout()` is called when the person picks Full version. */
export function renderTabs({ onLayout }) {
  const links = PHONE_AREAS.map((area) => h("a", { class: "tab", href: `#/${area.name}`, dataset: { area: area.name } },
    icon(area.icon), h("span", { text: area.label })));
  const moreBtn = h("button", { class: "tab", type: "button", "aria-haspopup": "menu", "aria-expanded": "false" }, icon("more"), h("span", { text: "More" }));
  const menu = h("div", { class: "menu up right tabs-menu", role: "menu", hidden: true });
  const close = () => {
    menu.hidden = true;
    moreBtn.setAttribute("aria-expanded", "false");
  };
  moreBtn.addEventListener("click", (event) => {
    event.stopPropagation();
    if (!menu.hidden) {
      close();
      return;
    }
    const device = store.state.session?.device;
    mount(menu,
      h("button", { class: "menu-item", type: "button", role: "menuitem", text: "Full version", onclick: () => { close(); chooseLayout("full"); onLayout?.(); } }),
      device ? h("button", { class: "menu-item", type: "button", role: "menuitem", onclick: async () => {
        close();
        try {
          await api.post("/api/devices/signout");
        } catch {
          /* signed out either way */
        }
        location.reload();
      }, text: `Sign out ${device.name}` }) : null);
    menu.hidden = false;
    moreBtn.setAttribute("aria-expanded", "true");
  });
  const onDoc = () => close();
  document.addEventListener("click", onDoc);
  const el = h("nav", { class: "tabs", "aria-label": "Main" }, links, h("div", { class: "menu-wrap tab-more" }, moreBtn, menu));
  const mark = (route) => {
    for (const link of links) {
      const on = link.dataset.area === route?.name;
      link.classList.toggle("on", on);
      link.setAttribute("aria-current", on ? "page" : "false");
    }
  };
  mark(store.state.route);
  const off = store.on("route", mark);
  return { el, dispose: () => { off(); document.removeEventListener("click", onDoc); } };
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
