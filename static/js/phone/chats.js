/**
 * The phone's chat list (#/chat): the chats as a screen of their own, newest
 * first, with New chat. A chat opens full width (#/chat/<id>), and New chat is
 * #/chat/new, the desktop's new chat.
 */

import { api } from "../api.js";
import { clockTime, dayLabel, h, mount } from "../dom.js";
import { icon } from "../icons.js";
import { marked } from "../rail.js";
import * as store from "../store.js";

export function whenText(ms, now = Date.now()) {
  if (!ms) return "";
  const day = dayLabel(ms, now);
  return day === "Today" ? clockTime(ms) : day;
}

export function renderChatList() {
  const list = h("div", { class: "pchats", role: "list", "aria-label": "Chats" });
  const input = h("input", { class: "input", type: "search", placeholder: "Search chats", "aria-label": "Search chats", autocomplete: "off", spellcheck: "false" });
  let results = null;
  let asked = 0;
  let timer = 0;

  const row = (chat, match = null) => h("a", { class: "pchat", role: "listitem", href: `#/chat/${encodeURIComponent(chat.id)}` },
    h("div", { class: "pchat-top" },
      chat.running ? h("span", { class: "dot", "aria-label": "Answering" }) : null,
      h("span", { class: "pchat-title", text: chat.title }),
      h("span", { class: "pchat-when", text: whenText(match?.at ?? chat.updatedAt) })),
    chat.app ? h("div", { class: "pchat-app" }, icon("apps", { size: 12 }), h("span", { text: chat.app })) : null,
    match ? h("div", { class: "pchat-snip" }, marked(match.snippet ?? "", match.hits)) : null);

  const paint = () => {
    if (results) {
      mount(list, results.length ? results.map((r) => row({ id: r.sessionId, title: r.title ?? "" }, r.matches?.[0] ?? null))
        : h("p", { class: "faint pchats-empty", text: "No chats found." }));
      return;
    }
    const chats = store.state.chats ?? [];
    mount(list, chats.length ? chats.map((c) => row(c))
      : h("p", { class: "faint pchats-empty", text: "No chats yet. Start one with New chat." }));
  };

  input.addEventListener("input", () => {
    clearTimeout(timer);
    const q = input.value.trim();
    if (!q) {
      results = null;
      paint();
      return;
    }
    timer = setTimeout(async () => {
      const mine = ++asked;
      try {
        const data = await api.get(`/api/chat/search?q=${encodeURIComponent(q)}`);
        if (mine === asked) {
          results = data.results ?? [];
          paint();
        }
      } catch {
        /* the list stays */
      }
    }, 200);
  });

  const el = h("section", { class: "view pchat-list", "aria-labelledby": "view-title" },
    h("header", { class: "bar" }, h("h1", { id: "view-title", text: "Chats" }), h("span", { class: "sp" }),
      h("a", { class: "btn sm primary", href: "#/chat/new" }, icon("plus", { size: 14 }), "New chat")),
    h("div", { class: "pchats-search" }, input),
    list);
  paint();
  const off = store.on("chats", paint);
  return { el, dispose: () => { off(); clearTimeout(timer); } };
}
