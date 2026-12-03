/** The rail: brand, New chat, the seven areas, search and Recent chats, the egress line, Settings. */

import { api } from "./api.js";
import { dayLabel, h, mount } from "./dom.js";
import { icon } from "./icons.js";
import { odometer } from "./odometer.js";
import * as store from "./store.js";

export const AREAS = [
  { name: "chat", label: "Chat", icon: "chat" },
  { name: "mail", label: "Mail", icon: "mail" },
  { name: "calendar", label: "Calendar", icon: "calendar" },
  { name: "notes", label: "Notes", icon: "pen" },
  { name: "agents", label: "Agents", icon: "agents" },
  { name: "apps", label: "Apps", icon: "apps" },
  { name: "vault", label: "Vault", icon: "folder" },
];

export function egressText(count) {
  const n = Number(count) || 0;
  if (n === 0) return "No requests out today";
  return n === 1 ? "1 request out today" : `${n.toLocaleString("en-US")} requests out today`;
}

const SEARCH_DEBOUNCE_MS = 200;

/** `text` with the `[start, end]` ranges in `hits` marked. */
export function marked(text, hits = []) {
  const out = [];
  let at = 0;
  for (const [start, end] of [...hits].sort((a, b) => a[0] - b[0])) {
    if (start < at || end <= start) continue;
    if (start > at) out.push(text.slice(at, start));
    out.push(h("mark", { text: text.slice(start, end) }));
    at = end;
  }
  if (at < text.length) out.push(text.slice(at));
  return out;
}

export function renderRail(root) {
  const navLink = (area) => h("a", { class: "nav", href: `#/${area.name}`, dataset: { area: area.name } }, icon(area.icon), area.label);
  const egressLabel = h("span", { text: egressText(store.state.boot?.egress?.today) });
  const settings = navLink({ name: "settings", label: "Settings", icon: "settings" });
  // Tokens generated: the total rolls up while an answer streams (src/tokencount.py).
  const tokNumber = h("span");
  const tokCount = odometer(tokNumber);
  const tokSpoken = h("span", { class: "sr-only" });
  const tokRows = { today: h("b"), week: h("b"), total: h("b") };
  const tokLine = h("div", { class: "tok-line", tabindex: "0" },
    tokNumber, h("span", { class: "tok-unit", "aria-hidden": "true", text: "tok" }), tokSpoken,
    h("div", { class: "tok-pop", role: "tooltip" },
      h("h4", { text: "Tokens generated" }),
      h("div", { class: "row" }, h("span", { text: "Today" }), tokRows.today),
      h("div", { class: "row" }, h("span", { text: "Last 7 days" }), tokRows.week),
      h("div", { class: "row" }, h("span", { text: "All time" }), tokRows.total),
      h("p", { text: "Every token a model wrote for you: chats, agents, apps and titles. Counted on this computer, never sent anywhere." })));
  const showTokens = (summary) => {
    if (!summary) return;
    const total = Number(summary.total) || 0;
    tokCount.set(total);
    tokSpoken.textContent = `${total.toLocaleString("en-US")} tokens generated`;
    for (const key of ["today", "week", "total"]) tokRows[key].textContent = (Number(summary[key]) || 0).toLocaleString("en-US");
  };
  showTokens(store.state.boot?.tokens ?? { total: 0, today: 0, week: 0 });
  const recent = h("nav", { class: "recent-list", "aria-label": "Recent chats" });
  const searchInput = h("input", { class: "rail-search-input", type: "text", placeholder: "Search chats", "aria-label": "Search chats",
    autocomplete: "off", spellcheck: "false" });
  const clearBtn = h("button", { class: "rail-search-clear", type: "button", title: "Clear search", "aria-label": "Clear search", hidden: true },
    icon("close", { size: 12 }));
  const searchBox = h("div", { class: "rail-search", role: "search" }, icon("search", { size: 14 }), searchInput, clearBtn);
  const chatsBox = h("div", { class: "rail-chats grow" }, searchBox, recent);
  // `results` is null while the Recent list shows.
  let search = { q: "", results: null, error: "" };
  let searchTimer = 0;
  let asked = 0;
  const updateLink = h("a", { class: "update-line", href: "#/settings/general", title: "Settings, General", hidden: !store.state.boot?.update?.available },
    icon("up"), h("span", { text: "Update available" }));

  const openHit = (event, result, match) => {
    const focus = { id: result.sessionId, messageId: match?.messageId ?? null };
    store.state.chatFocus = focus;
    if (location.hash === `#/chat/${result.sessionId}`) {
      // Already open: no hashchange, so tell the chat directly.
      event.preventDefault();
      store.emit("chat-focus", focus);
    }
  };

  const renderResults = (current) => {
    const results = search.results ?? [];
    recent.setAttribute("aria-label", "Chat search results");
    mount(recent,
      h("h6", { text: search.error || (results.length ? (results.length === 1 ? "1 chat" : `${results.length} chats`) : "No chats found") }),
      results.map((r) => {
        const match = r.matches?.[0];
        return h("a", {
          class: `recent hit${r.sessionId === current ? " on" : ""}`, href: `#/chat/${r.sessionId}`, title: r.title,
          "aria-current": r.sessionId === current ? "page" : null, onclick: (event) => openHit(event, r, match),
        },
        h("span", { class: "hit-top" }, h("span", { class: "recent-title", text: r.title }),
          match?.at ? h("span", { class: "hit-day", text: dayLabel(match.at) }) : null),
        match ? h("span", { class: "hit-line" }, marked(match.snippet ?? "", match.hits)) : null);
      }));
  };

  const renderRecent = () => {
    const chats = store.state.chats ?? [];
    const current = store.state.route.name === "chat" ? store.state.route.sub : "";
    searchBox.hidden = !chats.length && !searchInput.value;
    if (search.results !== null) {
      renderResults(current);
      return;
    }
    recent.setAttribute("aria-label", "Recent chats");
    mount(recent,
      chats.length ? h("h6", { text: "Recent" }) : null,
      chats.slice(0, 30).map((c) => h("a", {
        class: `recent${c.id === current ? " on" : ""}${c.app ? " two" : ""}`, href: `#/chat/${c.id}`, title: c.app ? `${c.title}, about the app ${c.app}` : c.title,
        "aria-current": c.id === current ? "page" : null,
      }, c.app
        // A chat about an app: its name under the title.
        ? [h("span", { class: "recent-top" }, c.running ? h("span", { class: "dot", "aria-label": "Answering" }) : null, h("span", { class: "recent-title", text: c.title })),
          h("span", { class: "recent-app" }, icon("apps", { size: 12 }), h("span", { text: c.app }))]
        : [c.running ? h("span", { class: "dot", "aria-label": "Answering" }) : null, h("span", { class: "recent-title", text: c.title })])));
  };

  const runSearch = async (q) => {
    const mine = ++asked;
    try {
      const { results } = await api.get(`/api/chat/search?q=${encodeURIComponent(q)}`);
      if (mine !== asked) return;
      search = { q, results, error: "" };
    } catch (error) {
      if (mine !== asked) return;
      search = { q, results: [], error: error.message };
    }
    renderRecent();
  };

  const clearSearch = () => {
    asked += 1;
    clearTimeout(searchTimer);
    searchInput.value = "";
    clearBtn.hidden = true;
    search = { q: "", results: null, error: "" };
    renderRecent();
  };

  searchInput.addEventListener("input", () => {
    clearTimeout(searchTimer);
    const q = searchInput.value.trim();
    clearBtn.hidden = !searchInput.value;
    if (!q) {
      clearSearch();
      return;
    }
    searchTimer = setTimeout(() => runSearch(q), SEARCH_DEBOUNCE_MS);
  });
  searchInput.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && searchInput.value) {
      event.preventDefault();
      clearSearch();
    }
  });
  clearBtn.addEventListener("click", () => {
    clearSearch();
    searchInput.focus();
  });

  mount(
    root,
    h("div", { class: "brand" }, h("i", { class: "mark", "aria-hidden": "true" }), h("span", { text: "Project Athena" })),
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
    chatsBox,
    updateLink,
    tokLine,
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
  const offTokens = store.on("live:tokens", showTokens);
  return () => { offRoute(); offEgress(); offChats(); offUpdates(); offTokens(); clearTimeout(searchTimer); };
}
