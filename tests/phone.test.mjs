/** The phone layout (docs/PLAN-mobile.md, stage 1): under 720 px Chat, Notes and Apps float at the
 *  bottom as icons with a sliding highlight, Chat opens on Home with the person's recent work, a
 *  drawer holds the rest with the connection to the computer, sheets come up from the bottom,
 *  Settings has this phone and Full version, and a wider window gets the desktop. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { baseState, byText, calls, click, done, goTo, settle, sources, startPage, test, text } from "./_env.mjs";

const NOW = Date.now();
const DAY = 86_400_000;
const state = baseState();
const chats = [
  { id: "s1", title: "Trip plan", createdAt: NOW - 7_200_000, updatedAt: NOW - 60_000, running: false },
  { id: "s2", title: "Fix the boiler", createdAt: NOW - 7_200_000, updatedAt: NOW - 120_000, running: true },
  { id: "s3", title: "Budget for the garden", createdAt: NOW - 3 * DAY, updatedAt: NOW - 20 * DAY, app: "Garden tracker" },
];
const wideApp = { id: "Board", name: "Board", kind: "custom", kindLabel: "Made with AI", description: "", createdAt: NOW, updatedAt: NOW, source: "",
  folder: "Apps/Board", display: "Vault/Apps/Board", fitsPhone: false };
const recent = [
  { kind: "chat", title: "Trip plan", at: NOW - 60_000, running: false, href: "#/chat/s1" },
  { kind: "run", runKind: "workflow", name: "Weekly digest", status: "done", at: NOW - 3_600_000, href: "#/vault/Workflows/Weekly%20digest/Answer.md" },
  { kind: "app", title: "Groceries", at: NOW - DAY, href: "#/apps/Groceries" },
];
const routes = {
  "GET /api/session": () => ({ version: "0.1.0", remote: true, signedIn: true, device: { id: "d1", name: "Sam's phone" }, host: ["mini.tail1234.ts.net"], computer: "Sam's Mac mini" }),
  "GET /api/state": () => state,
  "GET /api/prefs": () => state.prefs,
  "GET /api/recent": () => ({ items: recent }),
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
const app = document.querySelector("#app");
const store = await import("../static/js/store.js");
const home = await import("../static/js/phone/home.js");
const drawerMod = await import("../static/js/phone/drawer.js");
const conn = await import("../static/js/phone/connection.js");
const sheetMod = await import("../static/js/phone/sheet.js");

const tabs = () => [...document.querySelectorAll(".p-tabs:not(.p-dr-tabs) .p-tab")];
const drawer = () => document.querySelector(".p-drawer");
const touch = (target, type, x) => {
  const event = new window.Event(type, { bubbles: true });
  Object.defineProperty(event, type === "touchend" ? "changedTouches" : "touches", { value: [{ clientX: x }] });
  target.dispatchEvent(event);
};

await test("a phone gets three floating tabs, icons only, in place of the side bar", () => {
  assert.ok(app.classList.contains("phone"));
  assert.equal(document.querySelector("#rail").children.length, 0);
  assert.deepEqual(tabs().map((t) => t.getAttribute("aria-label")), ["Chat", "Notes", "Apps"]);
  assert.deepEqual(tabs().map(text), ["", "", ""], "no words under the icons");
  assert.equal(tabs()[0].getAttribute("aria-current"), "page");
  assert.equal(document.querySelector(".p-tabs .p-ind").style.getPropertyValue("--at"), "0");
  assert.ok(app.classList.contains("p-with-tabs"));
  assert.equal(document.querySelector(".tabs"), null, "the old bar with More is gone");
});

await test("Chat opens on Home: a greeting, the person's recent work, and the chat box", () => {
  assert.ok(["Good morning", "Good afternoon", "Good evening", "Hello"].includes(text(document.querySelector(".p-greet"))));
  assert.equal(text(document.querySelector(".p-hello p")), "What can I help with?");
  assert.equal(text(document.querySelector(".p-recent .p-label")), "Pick up where you left off");
  const rows = [...document.querySelectorAll(".p-recent .p-row")];
  assert.deepEqual(rows.map((r) => text(r.querySelector(".p-t"))), ["Trip plan", "Weekly digest finished", "Groceries"]);
  assert.match(text(rows[1].querySelector(".p-s")), /^Workflow run · /);
  assert.match(text(rows[2].querySelector(".p-s")), /^App · /);
  assert.deepEqual(rows.map((r) => r.getAttribute("href")), ["#/chat/s1", "#/vault/Workflows/Weekly%20digest/Answer.md", "#/apps/Groceries"]);
  assert.ok(document.querySelector(".chat .composer"));
});

await test("the top row has the menu, the model and where it runs, and a new chat", () => {
  const bar = document.querySelector(".chat > .bar");
  assert.ok(bar.querySelector(".p-menu"));
  assert.equal(text(bar.querySelector(".p-model-n")), "qwen3:14b");
  assert.equal(text(bar.querySelector(".p-model-w")), "on Sam's Mac mini");
  assert.equal(bar.querySelector(".p-new").getAttribute("href"), "#/chat");
  assert.equal(bar.querySelector(".chat-back"), null);
});

await test("the highlight moves to the tab picked; a chat, the Vault and Settings have no tabs", async () => {
  await goTo("#/notes");
  assert.ok(document.querySelector(".notes-view"));
  assert.equal(document.querySelector(".p-tabs .p-ind").style.getPropertyValue("--at"), "1");
  assert.equal(tabs()[1].getAttribute("aria-current"), "page");
  assert.ok(document.querySelector(".notes-view .p-menu"), "the drawer opens from Notes too");
  await goTo("#/apps");
  assert.equal(document.querySelector(".p-tabs .p-ind").style.getPropertyValue("--at"), "2");
  await goTo("#/chat/s1");
  assert.ok(document.querySelector(".p-tabs").hidden);
  assert.ok(!app.classList.contains("p-with-tabs"));
  await goTo("#/vault");
  assert.ok(document.querySelector(".vault-view"));
  assert.ok(document.querySelector(".p-tabs").hidden);
  assert.ok(document.querySelector(".vault-view .p-menu"));
  await goTo("#/chat");
  assert.ok(!document.querySelector(".p-tabs").hidden);
});

await test("the menu button opens the drawer over the page: connection, places, chats by day", async () => {
  click(document.querySelector(".chat .p-menu"));
  await settle();
  assert.ok(!drawer().hidden);
  assert.equal(text(drawer().querySelector(".p-dr-head")), "Project Athena");
  assert.equal(text(drawer().querySelector(".p-conn")), "Reconnecting to Sam's Mac mini");
  assert.ok(drawer().querySelector(".p-conn .p-dot.warn"));
  assert.deepEqual([...drawer().querySelectorAll(".p-nav")].map(text), ["Chat", "Notes", "Vault", "Apps"]);
  assert.deepEqual([...drawer().querySelectorAll(".p-dr-sec")].map(text), ["Chats", "Today", "Older"]);
  assert.deepEqual([...drawer().querySelectorAll(".p-dc")].map((r) => text(r.querySelector(".p-dc-t"))), ["Trip plan", "Fix the boiler", "Budget for the garden"]);
  assert.ok(drawer().querySelectorAll(".p-dc")[1].querySelector(".p-run"), "a chat that is answering shows a dot");
  assert.deepEqual([...drawer().querySelectorAll(".p-dr-tabs .p-tab")].map((t) => t.getAttribute("aria-label")), ["New chat", "Search chats", "Settings"]);
  assert.deepEqual([...drawer().querySelectorAll(".p-dr-tabs .p-tab")].map(text), ["", "", ""]);
});

await test("the dot follows the connection: green when open, yellow reconnecting, red when it lasts", async () => {
  sources[0].onopen();
  await settle();
  assert.equal(text(drawer().querySelector(".p-conn")), "Connected to Sam's Mac mini");
  assert.ok(drawer().querySelector(".p-dot.ok"));
  sources[0].onerror();
  await settle();
  assert.ok(drawer().querySelector(".p-dot.warn"));
  conn._since(Date.now() - conn.REACH_MS - 1);
  assert.deepEqual(conn.connection(), { level: "bad", text: "Can't reach Sam's Mac mini", short: "Not reachable" });
  sources[0].onopen();
  await settle();
  assert.equal(conn.connection().level, "ok");
});

await test("picking a chat in the drawer closes it with a fade and opens the chat", async () => {
  click(drawer().querySelector('.p-dc[href="#/chat/s1"]'));
  assert.ok(drawer().classList.contains("closing"));
  await goTo("#/chat/s1");
  await settle(drawerMod.CLOSE_MS + 40);
  assert.ok(drawer().hidden);
  assert.ok(!drawer().classList.contains("closing"));
  assert.equal(window.location.hash, "#/chat/s1");
});

await test("a tap on the page around the rows, Escape, or a swipe left closes the drawer", async () => {
  store.emit("drawer");
  await settle();
  click(drawer());
  assert.ok(drawer().classList.contains("closing"));
  await settle(drawerMod.CLOSE_MS + 40);
  store.emit("drawer");
  document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  await settle(drawerMod.CLOSE_MS + 40);
  assert.ok(drawer().hidden);
  store.emit("drawer");
  touch(drawer(), "touchstart", 300);
  touch(drawer(), "touchend", 120);
  await settle(drawerMod.CLOSE_MS + 40);
  assert.ok(drawer().hidden);
});

await test("a swipe from the left edge opens the drawer; one from the middle does not", async () => {
  touch(document, "touchstart", 200);
  touch(document, "touchend", 320);
  await settle();
  assert.ok(drawer().hidden);
  touch(document, "touchstart", 8);
  touch(document, "touchend", 140);
  await settle();
  assert.ok(!drawer().hidden);
});

await test("Search opens a sheet that searches every chat", async () => {
  click(drawer().querySelector('.p-dr-tabs [aria-label="Search chats"]'));
  await settle();
  const sheet = document.querySelector(".p-sheet");
  assert.equal(text(sheet.querySelector(".p-sheet-title h2")), "Search");
  assert.equal(sheet.getAttribute("role"), "dialog");
  const input = sheet.querySelector('input[aria-label="Search chats"]');
  input.value = "coast";
  input.dispatchEvent(new window.Event("input", { bubbles: true }));
  await settle(300);
  assert.ok(calls.some((c) => c.path === "/api/chat/search" && c.query === "?q=coast"));
  assert.equal(text(sheet.querySelector(".p-hit mark")), "coast");
  assert.equal(sheet.querySelector(".p-hit").getAttribute("href"), "#/chat/s1");
  document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  assert.ok(document.querySelector(".p-sheet-layer").classList.contains("closing"), "the sheet slides away");
  assert.ok(!drawer().hidden, "Escape closes the sheet first, not the drawer");
  await settle(sheetMod.CLOSE_MS + 40);
  assert.equal(document.querySelector(".p-sheet-layer"), null);
  click(drawer().querySelector('.p-dr-tabs [aria-label="Settings"]'));
  await goTo("#/settings");
  await settle(drawerMod.CLOSE_MS + 40);
});

await test("a sheet closes on a drag down past the line, the scrim and the close button; a short drag springs back", async () => {
  const pointer = (node, type, y) => node.dispatchEvent(new window.MouseEvent(type, { bubbles: true, clientY: y }));
  let closed = 0;
  let s = sheetMod.openSheet({ title: "Try", body: window.document.createElement("p"), onClose: () => { closed += 1; } });
  const head = s.el.querySelector(".p-sheet-head");
  pointer(head, "pointerdown", 100);
  pointer(head, "pointermove", 140);
  assert.equal(s.el.querySelector(".p-sheet").style.transform, "translateY(40px)");
  pointer(head, "pointerup", 140);
  assert.equal(s.el.querySelector(".p-sheet").style.transform, "");
  assert.equal(closed, 0);
  pointer(head, "pointerdown", 100);
  pointer(head, "pointermove", 100 + sheetMod.DRAG_CLOSE + 20);
  pointer(head, "pointerup", 100 + sheetMod.DRAG_CLOSE + 20);
  assert.equal(closed, 1);
  s = sheetMod.openSheet({ title: "Try" });
  click(s.el.querySelector(".p-scrim"));
  assert.equal(closed, 1, "this one has no onClose");
  assert.ok(s.el.classList.contains("closing"));
  s = sheetMod.openSheet({ title: "Try", onClose: () => { closed += 1; } });
  click(s.el.querySelector('[aria-label="Close"]'));
  assert.equal(closed, 2);
  await settle(sheetMod.CLOSE_MS + 40);
  assert.equal(document.querySelectorAll(".p-sheet-layer").length, 0);
});

await test("Settings on a phone: this phone, the connection, Full version and Sign out", async () => {
  const view = document.querySelector(".p-settings");
  assert.ok(view);
  assert.equal(text(view.querySelector(".p-top-title")), "Settings");
  assert.equal(view.querySelector('.p-top [aria-label="Close"]').getAttribute("href"), "#/chat");
  assert.equal(text(view.querySelector(".p-me b")), "Sam's phone");
  assert.equal(text(view.querySelector(".p-me .p-s")), "Signed in to Sam's Mac mini");
  assert.match(text(byText(".p-settings .p-row", "Computer")), /Sam's Mac mini/);
  assert.equal(text(byText(".p-settings .p-row", "Network").querySelector(".p-s")), "Your tailnet");
  assert.equal(text(byText(".p-settings .p-row", "Network").querySelector(".p-v")), "Connected");
  assert.ok(byText(".p-settings .p-row", "Network").querySelector(".p-dot.ok"));
  assert.equal(text(view.querySelector(".p-out")), "Sign out Sam's phone");
  assert.ok(document.querySelector(".p-tabs").hidden);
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
  assert.ok(document.querySelector(".p-tabs").hidden);
});

await test("Full version in Settings shows the desktop layout and is kept; Phone version comes back", async () => {
  await goTo("#/settings");
  click(byText(".p-settings .p-row", "Full version"));
  await settle();
  assert.ok(!app.classList.contains("phone"));
  assert.equal(document.querySelector(".p-tabs"), null);
  assert.equal(document.querySelector(".p-drawer"), null, "the drawer goes with the phone layout");
  assert.ok(document.querySelector("#rail .nav"));
  assert.equal(window.localStorage.getItem("athena-lite-layout"), "full");
  click(document.querySelector("#rail .phone-switch"));
  await settle();
  assert.ok(app.classList.contains("phone"));
  assert.equal(window.localStorage.getItem("athena-lite-layout"), null);
});

await test("a wider window switches to the desktop layout by itself", async () => {
  window.innerWidth = 1280;
  window.dispatchEvent(new window.Event("resize"));
  await settle(200);
  assert.ok(!app.classList.contains("phone"));
  assert.equal(document.querySelector("#rail .phone-switch"), null);
  const css = readFileSync(new URL("../static/css/phone.css", import.meta.url), "utf8");
  assert.match(css, /^\.p-menu, \.p-model, \.p-new \{ display: none; \}$/m, "the phone's top row stays hidden on the desktop");
  window.innerWidth = 390;
  window.dispatchEvent(new window.Event("resize"));
  await settle(200);
  assert.ok(app.classList.contains("phone"));
});

await test("Home's words: the greeting by the hour, and each card's line", () => {
  assert.equal(home.greeting(7), "Good morning");
  assert.equal(home.greeting(13), "Good afternoon");
  assert.equal(home.greeting(20), "Good evening");
  assert.equal(home.greeting(2), "Hello");
  const at = new Date(2026, 11, 4, 9, 12).getTime();
  assert.deepEqual(home.cardText({ kind: "run", runKind: "agent", name: "Reader", status: "needs_you", at }, at + 60_000).title, "Reader needs you");
  assert.equal(home.cardText({ kind: "run", runKind: "agent", name: "Reader", status: "failed", at }, at).sub.split(" · ")[0], "Agent run");
  assert.equal(home.cardText({ kind: "chat", title: "Trip", at, running: true }, at).sub, "Chat · answering now");
  assert.equal(home.cardText({ kind: "app", title: "Groceries", at: at - DAY }, at).sub, "App · Yesterday");
});

await test("the drawer groups chats by day", () => {
  const now = new Date(2026, 11, 4, 15, 0).getTime();
  assert.equal(drawerMod.dayGroup(now - 3_600_000, now), "Today");
  assert.equal(drawerMod.dayGroup(now - DAY, now), "Yesterday");
  assert.equal(drawerMod.dayGroup(now - 4 * DAY, now), "This week");
  assert.equal(drawerMod.dayGroup(now - 9 * DAY, now), "Older");
});

await test("the page can be added to the home screen", () => {
  const html = readFileSync(new URL("../static/index.html", import.meta.url), "utf8");
  assert.match(html, /<link rel="manifest" href="\/manifest\.webmanifest">/);
  assert.match(html, /viewport-fit=cover/);
  assert.match(html, /<link rel="stylesheet" href="\/static\/css\/phone\.css">/);
});

await test("the phone styles stay under .phone or the phone's own p- classes, and use the theme tokens", () => {
  const css = readFileSync(new URL("../static/css/phone.css", import.meta.url), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  // Keyframes and the reduced-motion block are checked by what they hold.
  const plain = css.replace(/@keyframes[^{]+\{(?:[^{}]*\{[^}]*\})*\s*\}/g, "").replace(/@media[^{]+\{/g, "");
  const rules = plain.split("}").map((r) => r.split("{")[0].trim()).filter(Boolean);
  const outside = rules.filter((sel) => !/\.phone|\.p-|\.phone-switch|\.vault-back|\.phone-note-box/.test(sel));
  assert.deepEqual(outside, []);
  assert.ok(!/#[0-9a-f]{3,6}\b/i.test(css), "no colors of its own");
  assert.ok(!/rgba?\(/.test(css), "no colors of its own");
  assert.match(css, /env\(safe-area-inset-bottom\)/);
  assert.match(css, /prefers-reduced-motion: reduce/);
});

await test("icons on a phone are sized for touch, over the 16px they have elsewhere", () => {
  const css = readFileSync(new URL("../static/css/phone.css", import.meta.url), "utf8");
  assert.match(css, /\.p-tab svg\.i \{ width: 24px; height: 24px; \}/);
  assert.match(css, /\.p-nav svg\.i \{ width: 25px; height: 25px; \}/);
  assert.match(css, /\.p-round svg\.i \{ width: 20px; height: 20px; \}/);
  assert.match(css, /\.p-ic svg\.i \{ width: 18px; height: 18px; \}/);
});

done();
