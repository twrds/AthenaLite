/** The app shell: rail, routing, the egress line, theme and live updates. */

import assert from "node:assert/strict";
import { baseState, calls, click, done, goTo, settle, sources, startPage, test, text } from "./_env.mjs";

const { dayLabel } = await import(new URL("../static/js/dom.js", import.meta.url).href);

let state = baseState({ tokens: { total: 1284519, today: 23408, week: 184302 } });
let summary = { today: 0, blockedToday: 0, keep: "public", keepDays: 7 };
let prefs = { ...state.prefs };

const HIT_AT = new Date(2024, 2, 4, 9, 5).getTime();
const CHATS = [
  { id: "s-a", title: "Plan review", createdAt: 1, updatedAt: 3, model: null, folders: [], running: false },
  { id: "s-b", title: "Budget 2027", createdAt: 1, updatedAt: 2, model: null, folders: [], running: false },
];
const searches = [];

const routes = {
  "GET /api/chat/sessions": () => ({ sessions: CHATS }),
  "GET /api/chat/search": (_body, url) => {
    const q = url.searchParams.get("q");
    searches.push(q);
    if (q === "nothing") return { results: [] };
    return { results: [{ sessionId: "s-a", title: "Plan review", at: HIT_AT, matches: [
      { messageId: "a3", role: "assistant", snippet: "The foundation ships Monday.", hits: [[4, 14]], at: HIT_AT },
      { messageId: "a1", role: "user", snippet: "Ship the foundation", hits: [[9, 19]], at: HIT_AT - 60_000 }] }] };
  },
  "GET /api/chat/sessions/s-a": () => ({ session: CHATS[0], messages: [
    { id: "a1", role: "user", text: "Ship the foundation", attachments: [], at: HIT_AT - 60_000 },
    { id: "a2", role: "assistant", text: "Which week?", steps: [], files: [], sources: [], notices: [], error: null, at: HIT_AT - 30_000 },
    { id: "a4", role: "user", text: "Next one", attachments: [], at: HIT_AT - 20_000 },
    { id: "a3", role: "assistant", text: "The foundation ships Monday.", steps: [], files: [], sources: [], notices: [], error: null, at: HIT_AT },
  ] }),
  "GET /api/state": () => state,
  "GET /api/egress/summary": () => summary,
  "GET /api/prefs": () => prefs,
  "GET /api/egress/log": () => ({ entries: [], ...summary }),
};

const { document, main } = await startPage({ routes, hash: "#/mail" });
const rail = () => document.querySelector("#rail");

await test("the rail lists the areas in order, then Settings", () => {
  const labels = [...rail().querySelectorAll(".nav")].map(text);
  assert.deepEqual(labels, ["Chat", "Mail", "Calendar", "Notes", "Agents", "Apps", "Vault", "Settings"]);
  assert.equal(text(rail().querySelector(".brand")), "Project Athena");
  assert.equal(rail().querySelector(".newchat").getAttribute("href"), "#/chat");
  assert.equal(document.querySelector("#app").classList.contains("bare"), false);
});

await test("the hash picks the area and marks it", () => {
  assert.equal(text(document.querySelector(".bar h1")), "Mail");
  assert.equal(rail().querySelector('[aria-current="page"]').dataset.area, "mail");
  assert.equal(document.title, "Mail · Project Athena");
});

await test("moving between areas updates the view and the rail", async () => {
  await goTo("#/apps");
  assert.equal(text(document.querySelector(".bar h1")), "Apps");
  assert.equal(rail().querySelectorAll('[aria-current="page"]').length, 1);
  assert.equal(rail().querySelector('[aria-current="page"]').dataset.area, "apps");
  assert.ok(document.querySelector(".view.apps-view .apps-main"), "Apps is built: its home of cards");
  assert.equal(document.querySelector(".view.apps-view .applist"), null, "no side list");
});

await test("an unknown address falls back to Chat", async () => {
  await goTo("#/nowhere/else");
  assert.ok(document.querySelector(".view.chat"));
  assert.equal(text(document.querySelector(".bar h1")), "New chat");
});

await test("parseHash", () => {
  assert.deepEqual(main.parseHash("#/settings/privacy"), { name: "settings", sub: "privacy" });
  assert.deepEqual(main.parseHash(""), { name: "chat", sub: "" });
  assert.deepEqual(main.parseHash("#/bogus/privacy"), { name: "chat", sub: "" });
  assert.deepEqual(main.parseHash("#/vault/Projects/Supplier%20review.md"), { name: "vault", sub: "Projects/Supplier review.md" });
  assert.deepEqual(main.parseHash("#/vault"), { name: "vault", sub: "" });
});

await test("the egress line starts at none and opens Privacy", () => {
  const line = rail().querySelector(".egress-line");
  assert.equal(text(line), "No requests out today");
  assert.equal(line.getAttribute("href"), "#/settings/privacy");
});

await test("a live egress event refreshes the count", async () => {
  summary = { ...summary, today: 3 };
  sources[0].emit("egress", { host: "api.example.com", result: "sent" });
  await settle(400);
  assert.ok(calls.some((c) => c.path === "/api/egress/summary"));
  assert.equal(text(rail().querySelector(".egress-line")), "3 requests out today");
  summary = { ...summary, today: 1 };
  sources[0].emit("egress", {});
  await settle(400);
  assert.equal(text(rail().querySelector(".egress-line")), "1 request out today");
});

await test("the rail says when an update is available and links to General", async () => {
  const link = rail().querySelector(".update-line");
  assert.equal(link.hidden, true, "nothing to say yet");
  sources[0].emit("updates", { status: "available", busy: null });
  await settle();
  assert.equal(link.hidden, false);
  assert.equal(text(link), "Update available");
  assert.equal(link.getAttribute("href"), "#/settings/general");
  sources[0].emit("updates", { status: "current", busy: null });
  await settle();
  assert.equal(link.hidden, true);
});

await test("the live stream listens for its topics", () => {
  assert.equal(sources.length, 1);
  assert.match(sources[0].url, /^\/api\/live\?after=/);
  assert.ok(sources[0].listeners.egress && sources[0].listeners.prefs);
});

await test("the saved theme is applied, and a live change follows", async () => {
  assert.equal(document.documentElement.dataset.theme, "light");
  prefs = { ...prefs, theme: "dark" };
  sources[0].emit("prefs", { count: 1 }, "7");
  await settle(60);
  assert.equal(document.documentElement.dataset.theme, "dark");
  assert.equal(window.localStorage.getItem("athena-lite-theme"), "dark");
});

await test("a change to a preference the page does not show is ignored", async () => {
  const before = calls.filter((c) => c.path === "/api/prefs").length;
  sources[0].emit("prefs", { count: 1, keys: ["vaultPath"] }, "8");
  await settle(60);
  assert.equal(calls.filter((c) => c.path === "/api/prefs").length, before);
  sources[0].emit("prefs", { count: 1, keys: ["theme"] }, "9");
  await settle(60);
  assert.equal(calls.filter((c) => c.path === "/api/prefs").length, before + 1);
});

await test("New chat goes to Chat", async () => {
  await goTo("#/apps");
  click(rail().querySelector(".newchat"));
  window.location.hash = "#/chat";
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  await settle();
  assert.ok(document.querySelector(".view.chat"));
  assert.equal(document.querySelector('.side [aria-current="page"]').dataset.area, "chat");
});

/* ---------- Searching all chats ---------- */

const searchBox = () => rail().querySelector('[aria-label="Search chats"]');
const list = () => rail().querySelector(".recent-list");

function typeSearch(value) {
  searchBox().value = value;
  searchBox().dispatchEvent(new window.Event("input"));
}

await test("a search field sits at the top of Recent", () => {
  const box = searchBox();
  assert.ok(box, "the field is there");
  assert.equal(box.getAttribute("placeholder"), "Search chats");
  assert.equal(box.closest(".rail-search").getAttribute("role"), "search");
  assert.ok(box.closest(".rail-search").compareDocumentPosition(list()) & window.Node.DOCUMENT_POSITION_FOLLOWING);
  assert.equal(text(list().querySelector("h6")), "Recent");
  assert.deepEqual([...list().querySelectorAll("a")].map(text), ["Plan review", "Budget 2027"]);
});

await test("typing searches every chat, once it pauses, and shows the matching chats", async () => {
  typeSearch("fou");
  typeSearch("foundat");
  await settle(300);
  assert.deepEqual(searches, ["foundat"], "debounced");
  assert.equal(list().getAttribute("aria-label"), "Chat search results");
  assert.equal(text(list().querySelector("h6")), "1 chat");
  const hit = list().querySelector("a.hit");
  assert.equal(hit.getAttribute("href"), "#/chat/s-a");
  assert.equal(text(hit.querySelector(".recent-title")), "Plan review");
  assert.equal(text(hit.querySelector(".hit-line")), "The foundation ships Monday.");
  assert.deepEqual([...hit.querySelectorAll(".hit-line mark")].map(text), ["foundation"]);
  assert.equal(text(hit.querySelector(".hit-day")), dayLabel(HIT_AT));
  assert.equal(list().querySelectorAll("a").length, 1, "Recent is replaced");
  assert.equal(rail().querySelector('[aria-label="Clear search"]').hidden, false);
});

await test("picking a result opens the chat at the matching message and marks it", async () => {
  const scrolled = [];
  window.HTMLElement.prototype.scrollIntoView = function scrollIntoView() { scrolled.push(this.dataset.id); };
  click(list().querySelector("a.hit"));
  await settle();
  if (window.location.hash !== "#/chat/s-a") await goTo("#/chat/s-a");
  await settle(60);
  const marked = document.querySelector(".thread .flash");
  assert.ok(marked, "the message is marked");
  assert.equal(marked.dataset.id, "a3");
  assert.ok(marked.classList.contains("ai"));
  assert.deepEqual(scrolled, ["a3"]);
  assert.equal(searchBox().value, "foundat", "the results stay");
  assert.equal(list().querySelector("a.hit").getAttribute("aria-current"), "page");
  await settle(2600);
  assert.equal(document.querySelector(".thread .flash"), null, "only for a moment");
  // The same result again, while the chat is open, marks it again.
  click(list().querySelector("a.hit"));
  await settle(40);
  assert.equal(document.querySelector(".thread .flash")?.dataset.id, "a3");
  assert.deepEqual(scrolled, ["a3", "a3"]);
});

await test("no match says so", async () => {
  typeSearch("nothing");
  await settle(300);
  assert.equal(text(list().querySelector("h6")), "No chats found");
  assert.equal(list().querySelectorAll("a").length, 0);
});

await test("Escape, or clearing the field, brings Recent back", async () => {
  searchBox().dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
  await settle();
  assert.equal(searchBox().value, "");
  assert.equal(list().getAttribute("aria-label"), "Recent chats");
  assert.equal(text(list().querySelector("h6")), "Recent");
  typeSearch("foundat");
  await settle(300);
  assert.ok(list().querySelector("a.hit"));
  click(rail().querySelector('[aria-label="Clear search"]'));
  await settle();
  assert.equal(searchBox().value, "");
  assert.equal(rail().querySelector('[aria-label="Clear search"]').hidden, true);
  assert.deepEqual([...list().querySelectorAll("a")].map(text), ["Plan review", "Budget 2027"]);
  typeSearch("   ");
  await settle(300);
  assert.equal(searches.filter((q) => !q.trim()).length, 0, "an empty search is not sent");
});

await test("tokens generated: a rolling number and tok above the requests line, with today, the last 7 days and all time", async () => {
  const line = document.querySelector(".side .tok-line");
  assert.ok(line, "the counter is in the sidebar");
  assert.equal(line.nextElementSibling.classList.contains("egress-line"), true, "right above the requests line");
  assert.equal(line.querySelector("svg"), null, "no icon: the number and tok");
  const number = line.querySelector(".odo");
  assert.equal(number.getAttribute("aria-label"), "1,284,519");
  const digits = [...number.children].map((c) => (c.classList.contains("odo-sep") ? "," : String(Number(c.firstChild.style.transform.match(/-(\d+)%/)[1]) / 10)));
  assert.equal(digits.join(""), "1,284,519", "each column rolled to its digit");
  assert.equal(text(line.querySelector(".tok-unit")), "tok");
  assert.equal(text(line.querySelector(".sr-only")), "1,284,519 tokens generated", "a screen reader hears the words");
  assert.deepEqual([...line.querySelectorAll(".tok-pop .row")].map((r) => text(r)), ["Today23,408", "Last 7 days184,302", "All time1,284,519"]);
  // The live stream rolls it up, a column at a time, without new columns while the width holds.
  const firstColumn = number.children[0];
  sources[0].emit("tokens", { total: 1284611, today: 23500, week: 184394 });
  await settle();
  assert.equal(number.getAttribute("aria-label"), "1,284,611");
  assert.equal(number.children[0], firstColumn, "the same columns roll");
  assert.equal(number.children[6].firstChild.style.transform, "translateY(-60%)");
  // A digit more: a new column comes in at the front.
  sources[0].emit("tokens", { total: 10000000, today: 1, week: 1 });
  await settle();
  assert.equal(number.getAttribute("aria-label"), "10,000,000");
  assert.ok(number.children[0].classList.contains("enter"));
  assert.equal(text(line.querySelector(".tok-pop .row:last-of-type b")), "10,000,000");
});

done();
