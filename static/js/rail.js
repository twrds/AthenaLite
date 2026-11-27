/** The rail: brand, New chat, the seven areas, the egress line, Settings. */

import { h, mount } from "./dom.js";
import { icon } from "./icons.js";
import * as store from "./store.js";

export const AREAS = [
  { name: "chat", label: "Chat", icon: "chat" },
  { name: "mail", label: "Mail", icon: "mail" },
  { name: "calendar", label: "Calendar", icon: "calendar" },
  { name: "agents", label: "Agents", icon: "agents" },
  { name: "apps", label: "Apps", icon: "apps" },
  { name: "vault", label: "Vault", icon: "folder" },
];

export function egressText(count) {
  const n = Number(count) || 0;
  if (n === 0) return "No requests out today";
  return n === 1 ? "1 request out today" : `${n.toLocaleString("en-US")} requests out today`;
}

export function renderRail(root) {
  const navLink = (area) => h("a", { class: "nav", href: `#/${area.name}`, dataset: { area: area.name } }, icon(area.icon), area.label);
  const egressLabel = h("span", { text: egressText(store.state.boot?.egress?.today) });
  const settings = navLink({ name: "settings", label: "Settings", icon: "settings" });

  mount(
    root,
    h("div", { class: "brand" }, h("i", { class: "mark", "aria-hidden": "true" }), h("span", { text: "Athena Lite" })),
    h("a", { class: "newchat", href: "#/chat" }, icon("plus"), "New chat"),
    h("nav", { "aria-label": "Areas" }, AREAS.map(navLink)),
    h("div", { class: "grow" }),
    h("a", { class: "egress-line", href: "#/settings/privacy", title: "Settings, Privacy" }, icon("shield"), egressLabel),
    settings,
  );

  const markCurrent = (route) => {
    for (const link of root.querySelectorAll(".nav")) {
      if (link.dataset.area === route.name) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
  };
  markCurrent(store.state.route);
  const offRoute = store.on("route", markCurrent);
  const offEgress = store.on("egress", (summary) => { egressLabel.textContent = egressText(summary.today); });
  return () => { offRoute(); offEgress(); };
}
