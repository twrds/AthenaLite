/**
 * The phone's Home (docs/PLAN-mobile.md, stage 1): what a new chat shows on a phone before the
 * first message. The mark, a greeting by the time of day, "What can I help with?", and up to
 * three cards of the person's own recent work (`GET /api/recent`, src/recent.py): the latest
 * chat, the latest agent or workflow run that ended or waits, the latest app that changed.
 */

import { api } from "../api.js";
import { clockTime, dayLabel, h, mount } from "../dom.js";
import { icon } from "../icons.js";

/** "Good morning" from 5 to 11, "Good afternoon" to 17, "Good evening" to 22, then "Hello". */
export function greeting(hour = new Date().getHours()) {
  if (hour >= 5 && hour < 12) return "Good morning";
  if (hour >= 12 && hour < 18) return "Good afternoon";
  if (hour >= 18 && hour < 23) return "Good evening";
  return "Hello";
}

/** "09:12" today, "Yesterday", or a short date. */
export function when(ms, now = Date.now()) {
  if (!ms) return "";
  const day = dayLabel(ms, now);
  return day === "Today" ? clockTime(ms) : day;
}

const STATUS = { done: "finished", failed: "failed", needs_you: "needs you" };

/** A card's icon, title and the line under it. */
export function cardText(item, now = Date.now()) {
  const at = when(item.at, now);
  if (item.kind === "chat") return { icon: "chat", title: item.title, sub: item.running ? "Chat · answering now" : `Chat · ${at}` };
  if (item.kind === "run") {
    return { icon: "agents", title: `${item.name} ${STATUS[item.status] ?? "finished"}`,
      sub: `${item.runKind === "workflow" ? "Workflow run" : "Agent run"} · ${at}` };
  }
  return { icon: "apps", title: item.title, sub: `App · ${at}` };
}

let kept = [];

/** The Home node for one chat view; it asks for the cards once and keeps the last ones for the next. */
export function renderHome() {
  const cards = h("div", { class: "p-grp" });
  const recent = h("div", { class: "p-recent", hidden: true }, h("div", { class: "p-label", text: "Pick up where you left off" }), cards);
  const el = h("div", { class: "p-home" },
    h("div", { class: "p-hello" },
      h("i", { class: "mark", "aria-hidden": "true" }),
      h("h2", { class: "p-greet", text: greeting() }),
      h("p", { text: "What can I help with?" })),
    recent);

  const paint = (items) => {
    recent.hidden = !items.length;
    mount(cards, items.map((item) => {
      const t = cardText(item);
      const inner = [h("span", { class: "p-ic" }, icon(t.icon, { size: 18 })),
        h("span", { class: "p-tx" }, h("span", { class: "p-t", text: t.title }), h("span", { class: "p-s", text: t.sub }))];
      return item.href ? h("a", { class: "p-row", href: item.href }, inner) : h("div", { class: "p-row" }, inner);
    }));
  };
  paint(kept);
  api.get("/api/recent").then((data) => {
    kept = Array.isArray(data?.items) ? data.items.slice(0, 3) : [];
    paint(kept);
  }).catch(() => { /* the cards stay as they were */ });
  return el;
}
