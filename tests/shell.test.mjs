/** The app shell: rail, routing, the egress line, theme and live updates. */

import assert from "node:assert/strict";
import { baseState, calls, click, done, goTo, settle, sources, startPage, test, text } from "./_env.mjs";

let state = baseState();
let summary = { today: 0, blockedToday: 0, keep: "public", keepDays: 7 };
let prefs = { ...state.prefs };

const routes = {
  "GET /api/state": () => state,
  "GET /api/egress/summary": () => summary,
  "GET /api/prefs": () => prefs,
  "GET /api/egress/log": () => ({ entries: [], ...summary }),
};

const { document, main } = await startPage({ routes, hash: "#/mail" });
const rail = () => document.querySelector("#rail");

await test("the rail lists the areas in order, then Settings", () => {
  const labels = [...rail().querySelectorAll(".nav")].map(text);
  assert.deepEqual(labels, ["Chat", "Mail", "Calendar", "Agents", "Apps", "Vault", "Settings"]);
  assert.equal(text(rail().querySelector(".brand")), "Athena Lite");
  assert.equal(rail().querySelector(".newchat").getAttribute("href"), "#/chat");
  assert.equal(document.querySelector("#app").classList.contains("bare"), false);
});

await test("the hash picks the area and marks it", () => {
  assert.equal(text(document.querySelector(".bar h1")), "Mail");
  assert.equal(rail().querySelector('[aria-current="page"]').dataset.area, "mail");
  assert.equal(document.title, "Mail · Athena Lite");
});

await test("moving between areas updates the view and the rail", async () => {
  await goTo("#/apps");
  assert.equal(text(document.querySelector(".bar h1")), "Apps");
  assert.equal(rail().querySelectorAll('[aria-current="page"]').length, 1);
  assert.equal(rail().querySelector('[aria-current="page"]').dataset.area, "apps");
  assert.match(text(document.querySelector(".empty")), /Not built yet\./);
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

done();
