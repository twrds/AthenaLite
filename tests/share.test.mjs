/** Shared from another app to Project Athena, in the phone app (docs/PLAN-mobile.md, stage 6,
 *  static/js/phone/share.js): the sheet shows what came, and Start a new chat, Add to a chat or Save in
 *  the Vault take it there. Nothing is sent until the person sends it; closing puts it aside. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { baseState, byText, calls, click, done, goTo, settle, startPage, test, text } from "./_env.mjs";

const NOW = Date.now();
const state = baseState();
const chats = [
  { id: "s1", title: "Trip plan", createdAt: NOW, updatedAt: NOW - 60_000, running: false },
  { id: "s2", title: "Garden", createdAt: NOW, updatedAt: NOW - 30_000, running: false },
  { id: "s3", title: "Board app", createdAt: NOW, updatedAt: NOW, running: false, app: "Board" },
];
let failUpload = false;
const routes = {
  "GET /api/session": () => ({ version: "0.9.0", remote: true, signedIn: true, device: { id: "d1", name: "Sam's phone" }, host: ["mini.tail1234.ts.net"], computer: "Sam's Mac mini" }),
  "GET /api/state": () => state,
  "GET /api/prefs": () => state.prefs,
  "GET /api/recent": () => ({ items: [] }),
  "GET /api/chat/sessions": () => ({ sessions: chats }),
  "GET /api/chat/models": () => ({ groups: [] }),
  "GET /api/chat/sessions/s1": () => ({ session: { ...chats[0], folders: [] }, messages: [] }),
  "GET /api/chat/sessions/s2": () => ({ session: { ...chats[1], folders: [] }, messages: [] }),
  "GET /api/vault/tree": () => ({ path: "", name: "Vault", entries: [
    { name: ".trash", path: ".trash", kind: "dir" }, { name: "Inbox", path: "Inbox", kind: "dir" },
    { name: "Photos", path: "Photos", kind: "dir" }, { name: "todo.md", path: "todo.md", kind: "file" },
  ] }),
  "GET /__athena/share/1-a/0": () => "jpeg bytes",
  "GET /__athena/share/1-a/1": () => "pdf bytes",
  "POST /api/chat/upload": (form) => {
    if (failUpload) throw { status: 400, kind: "bad-request", message: "Files can be up to 50 MB." };
    const file = form.get("file");
    return { attachment: { path: `/vault/Attachments/${file.name}`, name: file.name, display: `Vault/Attachments/${file.name}`, size: 9 } };
  },
  "POST /api/vault/upload": (form, url) => ({ path: `${url.searchParams.get("folder")}/${form.get("file").name}`, name: form.get("file").name, size: 9 }),
};

const { document, window } = await startPage({ routes, hash: "#/chat", width: 390 });
const share = await import("../static/js/phone/share.js");
const store = await import("../static/js/store.js");

const SHARED = {
  id: "1-a",
  text: "https://example.com/trip",
  files: [
    { name: "Beach.jpg", type: "image/jpeg", size: 2_400_000, url: "/__athena/share/1-a/0" },
    { name: "Tickets.pdf", type: "application/pdf", size: 81_000, url: "/__athena/share/1-a/1" },
  ],
};
const bridged = [];
let waiting = null;
const bridge = {
  invoke: async (command, args) => {
    bridged.push({ command, args });
    if (command === "pending_share") return waiting;
    return null;
  },
};
const sheet = () => document.querySelector(".p-sheet-layer:not(.closing) .p-sheet");
const rowNamed = (name) => byText(".p-sheet-layer:not(.closing) .p-row", name);
const finished = () => bridged.filter((c) => c.command === "finish_share").map((c) => c.args.id);
const uploads = (path) => calls.filter((c) => c.method === "POST" && c.path === path);
const closeSheet = async () => {
  click(sheet()?.querySelector('[aria-label="Close"]'));
  await settle(320);
};

await test("what was shared is said in a few words", () => {
  assert.equal(share.summary(SHARED), "A photo, a file and a link");
  assert.equal(share.summary({ files: [{ type: "image/png" }, { type: "image/heic" }] }), "2 photos");
  assert.equal(share.summary({ text: "Buy milk and eggs" }), "Some text");
  assert.equal(share.summary({ files: [{ type: "text/csv" }, { type: "" }, { type: "application/pdf" }] }), "3 files");
  assert.equal(share.summary({}), "Nothing");
});

await test("shared text saved in the Vault is a note named for when it came", () => {
  const note = share.noteFor("  Buy milk  ", new Date(2026, 11, 4, 9, 5));
  assert.equal(note.name, "Shared 2026-12-04 09.05.md");
  assert.equal(note.type, "text/markdown");
});

await test("in a browser nothing is asked of the app", async () => {
  assert.equal(await share.check(), null);
  share.watch();
  window.dispatchEvent(new window.Event("athena:share"));
  await settle();
  assert.equal(bridged.length, 0);
  assert.equal(sheet(), null);
});

window.__TAURI_INTERNALS__ = bridge;

await test("in the app with nothing shared, no sheet", async () => {
  share.watch();
  await settle();
  assert.deepEqual(bridged.map((c) => c.command), ["pending_share"]);
  assert.equal(sheet(), null);
});

await test("a share shows its photos, files and text with three choices", async () => {
  waiting = SHARED;
  window.dispatchEvent(new window.Event("athena:share"));
  await settle();
  const el = sheet();
  assert.ok(el);
  assert.equal(text(el.querySelector(".p-sheet-title h2")), "Share to Project Athena");
  assert.equal(text(el.querySelector(".p-share-what")), "A photo, a file and a link");
  assert.equal(el.querySelector(".p-share-pic img").getAttribute("src"), "/__athena/share/1-a/0");
  assert.equal(el.querySelector(".p-share-pic img").getAttribute("alt"), "Beach.jpg");
  assert.match(text(el.querySelector(".p-share-file")), /Tickets\.pdf/);
  assert.equal(text(el.querySelector(".p-share-text")), "https://example.com/trip");
  assert.deepEqual([...el.querySelectorAll(".p-grp .p-row .p-t")].map(text), ["Start a new chat", "Add to a chat", "Save in the Vault"]);
  assert.equal(text(rowNamed("Add to a chat").querySelector(".p-s")), "One of your recent chats");
  assert.equal(text(rowNamed("Save in the Vault").querySelector(".p-s")), "Pick a folder");
});

await test("one share at a time: another nudge does not open a second sheet", async () => {
  window.dispatchEvent(new window.Event("athena:share"));
  await settle();
  assert.equal(document.querySelectorAll(".p-sheet-layer:not(.closing)").length, 1);
});

await test("Start a new chat puts the files and the text in a new chat's box, not sent", async () => {
  const before = calls.length;
  click(rowNamed("Start a new chat"));
  await settle(320);
  assert.deepEqual(uploads("/api/chat/upload").map((c) => c.body.get("file").name), ["Beach.jpg", "Tickets.pdf"]);
  assert.equal(uploads("/api/chat/upload")[0].body.get("file").type, "image/jpeg");
  assert.deepEqual(finished(), ["1-a"]);
  assert.equal(sheet(), null);
  assert.equal(window.location.hash, "#/chat");
  await settle(40);
  const chips = [...document.querySelectorAll(".composer .chip")].map(text);
  assert.ok(chips.some((c) => c.includes("Beach.jpg")), chips.join(" | "));
  assert.ok(chips.some((c) => c.includes("Tickets.pdf")));
  assert.match(text(document.querySelector(".composer [contenteditable]")), /https:\/\/example\.com\/trip/);
  assert.equal(calls.slice(before).some((c) => c.method === "POST" && c.path.startsWith("/api/chat/sessions")), false);
  assert.equal(store.state.pendingShare, null);
});

await test("Add to a chat lists recent chats (not app chats) and fills the one picked", async () => {
  bridged.length = 0;
  calls.length = 0;
  waiting = { id: "2-b", text: "", files: [{ name: "Map.png", type: "image/png", size: 10, url: "/__athena/share/1-a/0" }] };
  await share.check();
  await settle();
  click(rowNamed("Add to a chat"));
  await settle();
  assert.ok(byText(".p-sheet-layer:not(.closing) .p-back", "Back"));
  assert.deepEqual([...sheet().querySelectorAll(".p-grp .p-t")].map(text), ["Garden", "Trip plan"]);
  click(rowNamed("Trip plan"));
  await settle(320);
  assert.equal(window.location.hash, "#/chat/s1");
  await settle(40);
  assert.ok([...document.querySelectorAll(".composer .chip")].some((c) => text(c).includes("Map.png")));
  assert.deepEqual(finished(), ["2-b"]);
});

await test("Back returns to the three choices", async () => {
  waiting = { id: "3-c", text: "Buy milk", files: [] };
  await share.check();
  await settle();
  click(rowNamed("Add to a chat"));
  await settle();
  click(byText(".p-sheet-layer:not(.closing) .p-back", "Back"));
  await settle();
  assert.ok(rowNamed("Start a new chat"));
  assert.equal(text(sheet().querySelector(".p-share-what")), "Some text");
});

await test("Save in the Vault lists folders (not hidden ones) and saves files and text there", async () => {
  bridged.length = 0;
  calls.length = 0;
  click(rowNamed("Save in the Vault"));
  await settle();
  assert.deepEqual([...sheet().querySelectorAll(".p-grp .p-t")].map(text), ["Vault", "Inbox", "Photos"]);
  click(rowNamed("Inbox"));
  await settle(320);
  const saved = uploads("/api/vault/upload");
  assert.deepEqual(saved.map((c) => c.query), ["?folder=Inbox"]);
  assert.match(saved[0].body.get("file").name, /^Shared \d{4}-\d\d-\d\d \d\d\.\d\d\.md$/);
  assert.equal(text(document.querySelector(".toast")), "Saved in Inbox.");
  assert.deepEqual(finished(), ["3-c"]);
});

await test("closing the sheet puts the share aside without sending anything", async () => {
  bridged.length = 0;
  calls.length = 0;
  waiting = SHARED;
  await share.check();
  await settle();
  await closeSheet();
  assert.deepEqual(finished(), ["1-a"]);
  assert.equal(calls.some((c) => c.method === "POST"), false);
});

await test("when an upload fails the share stays, the choices come back and the reason shows", async () => {
  bridged.length = 0;
  failUpload = true;
  waiting = SHARED;
  await share.check();
  await settle();
  click(rowNamed("Start a new chat"));
  await settle();
  assert.ok(sheet());
  assert.equal(text(document.querySelector(".toast")), "Files can be up to 50 MB.");
  assert.equal(rowNamed("Start a new chat").disabled, false);
  assert.deepEqual(finished(), []);
  failUpload = false;
  await closeSheet();
});

await test("coming back to the app looks for a share", async () => {
  bridged.length = 0;
  waiting = null;
  Object.defineProperty(document, "hidden", { value: false, configurable: true });
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
  assert.deepEqual(bridged.map((c) => c.command), ["pending_share"]);
});

await test("the share sheet is styled with the theme's colors", () => {
  const css = readFileSync(new URL("../static/css/phone.css", import.meta.url), "utf8");
  const block = css.slice(css.indexOf("/* Shared from another app"));
  assert.match(block, /\.p-share-pic \{[^}]*width: 72px; height: 72px;/);
  assert.doesNotMatch(block, /#[0-9a-fA-F]{3,6}\b/);
});

await goTo("#/chat");
done();
