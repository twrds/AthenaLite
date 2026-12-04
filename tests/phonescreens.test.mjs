/** Notes, Apps, the Vault and Settings on a phone (docs/PLAN-mobile.md, stage 3): serif titles,
 *  pinned notes first with two lines of each, two app cards a row with where each fits, + in the
 *  Vault adds a picture or a file to the folder you are in, and Settings has the connection,
 *  Search the web, the look on this phone, the default model (changed on the computer) and About. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { baseState, calls, click, done, goTo, settle, startPage, test, text } from "./_env.mjs";

const NOW = Date.now();
const DAY = 86_400_000;
const state = baseState({ prefs: { ...baseState().prefs, chatWeb: true } });
const note = (title, extra = {}) => ({ path: `Notes/${title}.md`, title, folder: "", line: `About ${title}.`, pinned: false, updatedAt: NOW - DAY, mtime: 1, ...extra });
const notes = [note("Reading list", { updatedAt: NOW }), note("Garden budget", { pinned: true, updatedAt: NOW - 20 * DAY }), note("Bread")];
const app = (id, extra) => ({ id, name: id, kind: "custom", kindLabel: "Made with AI", description: "", createdAt: NOW, updatedAt: NOW, source: "",
  folder: `Apps/${id}`, display: `Vault/Apps/${id}`, ...extra });
const appList = [
  app("Groceries", { fits: { computer: true, phone: "fits" }, fitsPhone: true }),
  app("Budget", { fits: { computer: true, phone: "maybe" }, fitsPhone: false }),
  app("Board", { fits: { computer: true, phone: "no" }, fitsPhone: false }),
  app("Habits", { fits: { computer: false, phone: "fits" }, fitsPhone: true }),
  app("Old", { fitsPhone: false }),
];
const trees = {
  "": [{ name: "Receipts", path: "Receipts", kind: "dir" }, { name: "Inbox.md", path: "Inbox.md", kind: "file", ext: ".md" }],
  Receipts: [{ name: "March.pdf", path: "Receipts/March.pdf", kind: "file", ext: ".pdf" }],
};
let prefsPatched = null;
const routes = {
  "GET /api/session": () => ({ version: "0.8.1", remote: true, signedIn: true, device: { id: "d1", name: "Sam's phone" }, host: ["mini.tail1234.ts.net"], computer: "Sam's Mac mini" }),
  "GET /api/state": () => state,
  "GET /api/prefs": () => state.prefs,
  "PATCH /api/prefs": (body) => { prefsPatched = body; return { ...state.prefs, ...body }; },
  "GET /api/recent": () => ({ items: [] }),
  "GET /api/chat/sessions": () => ({ sessions: [] }),
  "GET /api/notes": () => ({ notes, folders: [], total: notes.length, pinned: 1, vault: true }),
  "GET /api/apps": () => ({ apps: appList, templates: [], vault: true }),
  "GET /api/vault/tree": (_, url) => ({ name: "Vault", entries: trees[url.searchParams.get("path")] ?? [] }),
  "GET /api/vault/status": () => ({ index: { files: 0 }, graph: { state: "ready", nodes: 0 } }),
};

const { document, window } = await startPage({ routes, hash: "#/notes", width: 390 });
const sheet = () => document.querySelector(".p-sheet-layer:not(.closing) .p-sheet");

await test("Notes: a serif title, the pinned notes first, then the rest by when they changed", async () => {
  await settle(50);
  assert.equal(text(document.querySelector(".notes-view .p-big")), "Notes");
  const groups = [...document.querySelectorAll(".nt-group")].map(text);
  assert.equal(groups[0], "Pinned");
  const titles = [...document.querySelectorAll(".nt-item-title")].map(text);
  assert.deepEqual(titles, ["Garden budget", "Reading list", "Bread"]);
  assert.equal(text(document.querySelector(".nt-item .p")), "About Garden budget.");
});

await test("Apps: two cards a row, each with where it fits", async () => {
  await goTo("#/apps");
  await settle(50);
  const cards = [...document.querySelectorAll(".app-card")];
  const said = cards.map((c) => c.querySelector(".p-fit").getAttribute("aria-label"));
  assert.deepEqual(said, [
    "Fits a computer and a phone",
    "Fits a computer. May work on a phone, not checked",
    "Made for a computer, not for a phone",
    "Made for a phone, not for a computer",
    "Made for a computer, not for a phone",
  ]);
  const icons = (c) => [...c.querySelectorAll(".p-fit svg")].map((s) => s.getAttribute("class"));
  assert.deepEqual(icons(cards[0]), ["i ok", "i ok"]);
  assert.deepEqual(icons(cards[1]), ["i ok", "i warn"]);
  assert.deepEqual(icons(cards[2]), ["i ok"], "no phone icon");
  assert.deepEqual(icons(cards[3]), ["i ok"], "the phone only");
  assert.deepEqual([...document.querySelectorAll(".p-fit-legend > span")].map(text), ["Fits both", "May work on a phone", "Computer only", "Phone only"]);
});

await test("Vault: a serif title; + adds to the folder you are in", async () => {
  await goTo("#/vault");
  await settle(50);
  assert.equal(text(document.querySelector(".vault-view .p-big")), "Vault");
  const receipts = [...document.querySelectorAll(".tn")].find((n) => text(n) === "Receipts");
  click(receipts);
  await settle(30);
  click(document.querySelector(".tree-head .icon-btn"));
  await settle();
  assert.equal(text(sheet().querySelector(".p-sheet-title h2")), "Add to Receipts");
  assert.deepEqual([...sheet().querySelectorAll(".p-tile")].map(text), ["Camera", "Photos", "Files"]);
  assert.deepEqual([...sheet().querySelectorAll(".p-t")].map(text), ["New folder", "New note here"]);
  const input = document.querySelector(".vault-view input[type='file']");
  input.click = () => {};
  click(sheet().querySelectorAll(".p-tile")[1]);
  assert.equal(input.getAttribute("accept"), "image/*");
  assert.equal(input.getAttribute("capture"), null, "Photos: no camera");
  assert.ok(document.querySelector(".vault-view .menu").hidden, "no desktop menu on a phone");
  click(document.querySelector(".tree-head .icon-btn"));
  await settle();
  assert.ok(sheet());
  await goTo("#/notes");
  await settle(300);
  assert.equal(document.querySelector(".p-sheet-layer"), null, "going to another page takes the sheet away");
});

await test("Settings: the phone, the connection, Chat, the look, Full version and About", async () => {
  await settle(300);
  await goTo("#/settings");
  await settle(30);
  const set = document.querySelector(".p-settings");
  assert.deepEqual([...set.querySelectorAll(".p-glabel")].map(text), ["Connection", "Chat", "This phone", "More"]);
  assert.deepEqual([...set.querySelectorAll(".p-grp .p-t")].map(text),
    ["Computer", "Address", "Network", "Default model", "Search the web", "Appearance", "Full version", "About"]);
  const rows = [...set.querySelectorAll(".p-row")];
  const byTitle = (t) => rows.find((r) => text(r.querySelector(".p-t")) === t);
  assert.equal(text(byTitle("Address").querySelector(".p-s")), "mini.tail1234.ts.net");
  assert.equal(text(byTitle("Default model").querySelector(".p-v")), "qwen3:14b");
  assert.equal(text(byTitle("Default model").querySelector(".p-s")), "Set on the computer");
  assert.equal(byTitle("Default model").tagName, "DIV", "not a button: it changes on the computer");
  assert.equal(text(byTitle("About").querySelector(".p-v")), "Project Athena 0.8.1");
  assert.equal(text(set.querySelector(".p-out")), "Sign out Sam's phone");
});

await test("Search the web is saved; the look is this phone's own", async () => {
  const set = document.querySelector(".p-settings");
  click(set.querySelector(".p-sw"));
  await settle();
  assert.deepEqual(prefsPatched, { chatWeb: false });
  click(set.querySelector(".p-segs [data-key='dark']"));
  assert.equal(document.documentElement.dataset.theme, "dark");
  assert.equal(window.localStorage.getItem("athena-lite-theme"), "dark");
  assert.ok(!calls.some((c) => c.method === "PATCH" && c.body?.theme), "the computer's look is left alone");
});

await test("the phone screens' styles: serif titles, two cards a row, fit colors from the status tokens", () => {
  const css = readFileSync(new URL("../static/css/phone.css", import.meta.url), "utf8");
  assert.match(css, /\.phone \.p-big \{[^}]*font-family: var\(--serif\);[^}]*font-size: 34px;/);
  assert.match(css, /\.phone \.app-gallery \{ grid-template-columns: repeat\(2, minmax\(0, 1fr\)\);/);
  assert.match(css, /\.p-fit \.ok \{ color: var\(--ok\); \}/);
  assert.match(css, /\.p-fit \.warn \{ color: var\(--warn\); \}/);
  assert.match(css, /-webkit-line-clamp: 2;/);
});

done();
