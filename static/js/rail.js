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
  const recent = h("nav", { class: "recent-list grow", "aria-label": "Recent chats" });
  const updateLink = h("a", { class: "update-line", href: "#/settings/general", title: "Settings, General", hidden: !store.state.boot?.update?.available },
    icon("up"), h("span", { text: "Update available" }));

  const renderRecent = () => {
    const chats = store.state.chats ?? [];
    const current = store.state.route.name === "chat" ? store.state.route.sub : "";
    mount(recent,
      chats.length ? h("h6", { text: "Recent" }) : null,
      chats.slice(0, 30).map((c) => h("a", {
        class: `recent${c.id === current ? " on" : ""}`, href: `#/chat/${c.id}`, title: c.title,
        "aria-current": c.id === current ? "page" : null,
      }, c.running ? h("span", { class: "dot", "aria-label": "Answering" }) : null, h("span", { class: "recent-title", text: c.title }))));
  };

  mount(
    root,
    h("div", { class: "brand" }, h("i", { class: "mark", "aria-hidden": "true" }), h("span", { text: "Athena Lite" })),
    h("a", {
      class: "newchat", href: "#/chat",
      // Already on a new chat: start over anyway.
      onclick: (event) => {
        if (location.hash === "#/chat") {
          event.preventDefault();
          window.dispatchEvent(new HashChangeEvent("hashchange"));
        }
      },
    }, icon("plus"), "New chat"),
    h("nav", { "aria-label": "Areas" }, AREAS.map(navLink)),
    recent,
    updateLink,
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
  renderRecent();
  const offRoute = store.on("route", (route) => { markCurrent(route); renderRecent(); });
  const offChats = store.on("chats", renderRecent);
  const offEgress = store.on("egress", (summary) => { egressLabel.textContent = egressText(summary.today); });
  const offUpdates = store.on("live:updates", (data) => { updateLink.hidden = data?.status !== "available"; });
  return () => { offRoute(); offEgress(); offChats(); offUpdates(); };
}
