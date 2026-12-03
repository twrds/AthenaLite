/** The phone layout: under 720 px a bottom bar with Chat, Notes, Vault and Apps, the chat list as a
 *  screen of its own, the rest in the full version, and the switch between the two. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { baseState, byText, calls, click, done, goTo, settle, startPage, test, text } from "./_env.mjs";

const NOW = Date.now();
const state = baseState();
const chats = [
  { id: "s1", title: "Trip plan", createdAt: NOW - 7_200_000, updatedAt: NOW - 600_000, running: false },
  { id: "s2", title: "Budget for the garden", createdAt: NOW - 3 * 86_400_000, updatedAt: NOW - 3 * 86_400_000, app: "Garden tracker" },
];
const wideApp = { id: "Board", name: "Board", kind: "custom", kindLabel: "Made with AI", description: "", createdAt: NOW, updatedAt: NOW, source: "",
  folder: "Apps/Board", display: "Vault/Apps/Board", fitsPhone: false };
const routes = {
  "GET /api/session": () => ({ version: "0.1.0", remote: true, signedIn: true, device: { id: "d1", name: "Sam's phone" }, host: [] }),
  "GET /api/state": () => state,
  "GET /api/prefs": () => state.prefs,
  "GET /api/chat/sessions": () => ({ sessions: chats }),
  "GET /api/chat/search": () => ({ results: [{ sessionId: "s1", title: "Trip plan", matches: [{ at: NOW, snippet: "a day on the coast", hits: [[13, 18]] }] }] }),
  "GET /api/chat/sessions/s1": () => ({ session: { ...chats[0], messages: [], folders: [] } }),
  "GET /api/chat/models": () => ({ groups: [] }),
  "GET /api/notes": () => ({ notes: [], folders: [], total: 0, pinned: 0, vault: true }),
  "GET /api/apps": () => ({ apps: [wideApp, { ...wideApp, id: "Groceries", name: "Groceries", fitsPhone: true }], templates: [], vault: true }),
  "GET /api/apps/Board": () => ({ app: { ...wideApp, html: "<main class='app'></main>", versions: [], dataFiles: [], errors: [] } }),
  "GET /api/apps/Groceries": () => ({ app: { ...wideApp, id: "Groceries", name: "Groceries", fitsPhone: true, html: "<main class='app'></main>", versions: [], dataFiles: [], errors: [] } }),
  "GET /api/apps/Board/data": () => ({ app: { id: "Board", name: "Board", kind: "custom" }, records: {}, data: {}, source: null }),
  "GET /api/apps/Groceries/data": () => ({ app: { id: "Groceries", name: "Groceries", kind: "custom" }, records: {}, data: {}, source: null }),
  "GET /api/vault/tree": () => ({ entries: [], name: "Vault" }),
  "GET /api/vault/status": () => ({ index: { files: 0 }, graph: { state: "ready", nodes: 0 } }),
  "POST /api/devices/signout": () => ({ ok: true }),
};

const { document, window } = await startPage({ routes, hash: "#/chat", width: 390 });

await test("a phone gets the bottom bar in place of the side bar", () => {
  assert.ok(document.querySelector("#app").classList.contains("phone"));
  assert.equal(document.querySelector("#rail").children.length, 0);
  const tabs = [...document.querySelectorAll(".tabs .tab")].map(text);
  assert.deepEqual(tabs, ["Chat", "Notes", "Vault", "Apps", "More"]);
  assert.equal(document.querySelector('.tabs [aria-current="page"]').dataset.area, "chat");
});

await test("Chat is the list of chats, newest first, with New chat", () => {
  const rows = [...document.querySelectorAll(".pchat")];
  assert.deepEqual(rows.map((r) => text(r.querySelector(".pchat-title"))), ["Trip plan", "Budget for the garden"]);
  assert.equal(rows[0].getAttribute("href"), "#/chat/s1");
  assert.match(text(rows[1]), /Garden tracker/);
  assert.equal(byText(".pchat-list .bar a", "New chat").getAttribute("href"), "#/chat/new");
});

await test("searching the chats shows the line that matched", async () => {
  const input = document.querySelector('.pchat-list [aria-label="Search chats"]');
  input.value = "coast";
  input.dispatchEvent(new window.Event("input", { bubbles: true }));
  await settle(300);
  assert.ok(calls.some((c) => c.path === "/api/chat/search" && c.query === "?q=coast"));
  assert.equal(text(document.querySelector(".pchat-snip mark")), "coast");
  input.value = "";
  input.dispatchEvent(new window.Event("input", { bubbles: true }));
  await settle();
  assert.equal(document.querySelectorAll(".pchat").length, 2);
});

await test("New chat is the desktop's new chat, with a way back to the list", async () => {
  await goTo("#/chat/new");
  assert.equal(text(document.querySelector(".chat .bar h1")), "New chat");
  assert.ok(document.querySelector(".chat .composer"));
  assert.equal(document.querySelector(".chat .chat-back").getAttribute("href"), "#/chat");
  assert.ok(!calls.some((c) => c.path === "/api/chat/sessions/new"), "new is not a chat's id");
});

await test("Notes, Vault and Apps are the desktop's own views", async () => {
  await goTo("#/notes");
  assert.ok(document.querySelector(".notes-view"));
  assert.equal(document.querySelector('.tabs [aria-current="page"]').dataset.area, "notes");
  await goTo("#/vault");
  assert.ok(document.querySelector(".vault-view"));
  await goTo("#/apps");
  assert.ok(document.querySelector(".apps-view"));
});

await test("an app made for a larger screen says so on a phone; one that fits does not", async () => {
  await goTo("#/apps/Board");
  await settle();
  assert.equal(text(document.querySelector(".phone-note")), "Made for a larger screen. Ask the chat to make it fit a phone.");
  await goTo("#/apps/Groceries");
  await settle();
  assert.equal(document.querySelector(".phone-note"), null);
  await goTo("#/apps");
  assert.equal(text(document.querySelector(".app-card .app-fits")), "Fits a phone");
});

await test("Mail and the rest are in the full version", async () => {
  await goTo("#/mail");
  assert.match(text(document.querySelector("#main")), /Mail is in the full version\.The phone layout has Chat, Notes, Vault and Apps\./);
  assert.ok(byText("#main button", "Use the full version"));
});

await test("More has Full version and Sign out for this device", async () => {
  await goTo("#/chat");
  click(byText(".tabs button", "More"));
  await settle();
  const items = [...document.querySelectorAll(".tabs-menu .menu-item")].map(text);
  assert.deepEqual(items, ["Full version", "Sign out Sam's phone"]);
});

await test("Full version shows the desktop layout and is kept; Phone version comes back", async () => {
  click(byText(".tabs-menu .menu-item", "Full version"));
  await settle();
  assert.ok(!document.querySelector("#app").classList.contains("phone"));
  assert.equal(document.querySelector(".tabs"), null);
  assert.ok(document.querySelector("#rail .nav"));
  assert.equal(window.localStorage.getItem("athena-lite-layout"), "full");
  click(document.querySelector("#rail .phone-switch"));
  await settle();
  assert.ok(document.querySelector("#app").classList.contains("phone"));
  assert.equal(window.localStorage.getItem("athena-lite-layout"), null);
});

await test("a wider window switches to the desktop layout by itself", async () => {
  window.innerWidth = 1280;
  window.dispatchEvent(new window.Event("resize"));
  await settle(200);
  assert.ok(!document.querySelector("#app").classList.contains("phone"));
  assert.equal(document.querySelector("#rail .phone-switch"), null);
  window.innerWidth = 390;
  window.dispatchEvent(new window.Event("resize"));
  await settle(200);
  assert.ok(document.querySelector("#app").classList.contains("phone"));
});

await test("the page can be added to the home screen", () => {
  const html = readFileSync(new URL("../static/index.html", import.meta.url), "utf8");
  assert.match(html, /<link rel="manifest" href="\/manifest\.webmanifest">/);
  assert.match(html, /viewport-fit=cover/);
  assert.match(html, /<link rel="stylesheet" href="\/static\/css\/phone\.css">/);
});

await test("the phone styles stay under .phone and use the theme tokens", () => {
  const css = readFileSync(new URL("../static/css/phone.css", import.meta.url), "utf8");
  const rules = css.replace(/\/\*[\s\S]*?\*\//g, "").split("}").map((r) => r.split("{")[0].trim()).filter(Boolean);
  const outside = rules.filter((sel) => !/\.phone|\.tabs|\.pchat|\.phone-switch|\.vault-back|\.chat-back/.test(sel));
  assert.deepEqual(outside, []);
  assert.ok(!/#[0-9a-f]{3,6}\b/i.test(css), "no colors of its own");
  assert.match(css, /env\(safe-area-inset-bottom\)/);
});

done();
