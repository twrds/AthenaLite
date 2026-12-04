/** The page inside the phone app (docs/PLAN-mobile.md, stage 5, static/js/native.js): a light tap on
 *  send, a notification when an answer finishes in the background (asked for on the first send), the
 *  app lock in Settings, no keyboard on a new chat, and sheets that stay clear of the status bar and
 *  the keyboard. In a browser none of the app's parts show or run. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { baseState, byText, click, done, goTo, settle, startPage, test, text } from "./_env.mjs";

const NOW = Date.now();
const state = baseState();
const chats = [{ id: "s1", title: "Trip plan", createdAt: NOW, updatedAt: NOW, running: false }];
const routes = {
  "GET /api/session": () => ({ version: "0.9.0", remote: true, signedIn: true, device: { id: "d1", name: "Sam's phone" }, host: ["mini.tail1234.ts.net"], computer: "Sam's Mac mini" }),
  "GET /api/state": () => state,
  "GET /api/prefs": () => state.prefs,
  "GET /api/recent": () => ({ items: [] }),
  "GET /api/chat/sessions": () => ({ sessions: chats }),
  "GET /api/chat/models": () => ({ groups: [] }),
};

const { document, window } = await startPage({ routes, hash: "#/chat", width: 390 });
const native = await import("../static/js/native.js");

/** Tauri's bridge, as the app puts it in the page. */
const bridged = [];
let saved = { lock: true };
let refuse = null;
const bridge = {
  invoke: async (command, args) => {
    bridged.push({ command, args });
    if (refuse && command === refuse.command) throw refuse.error;
    if (command === "saved") return saved;
    return null;
  },
};

/** The app's notification stand-in (tauri-plugin-notification gives the page window.Notification). */
const shown = [];
class FakeNotification {
  static permission = "default";
  static asked = 0;
  static async requestPermission() {
    FakeNotification.asked += 1;
    FakeNotification.permission = "granted";
    return "granted";
  }
  constructor(title, options) {
    shown.push({ title, ...options });
  }
}
globalThis.Notification = FakeNotification;
const setHidden = (hidden) => Object.defineProperty(document, "hidden", { value: hidden, configurable: true });

await test("in a browser nothing of the app runs, and Settings has no App lock", async () => {
  assert.equal(native.inApp(), false);
  native.tap();
  await native.askToNotify();
  setHidden(true);
  FakeNotification.permission = "granted";
  assert.equal(native.notify("Answer ready", "In Trip plan"), false);
  FakeNotification.permission = "default";
  setHidden(false);
  assert.equal(await native.lockOn(), false);
  assert.equal(FakeNotification.asked, 0);
  assert.equal(shown.length, 0);
  await goTo("#/settings");
  assert.ok(document.querySelector(".p-settings"));
  assert.equal(byText(".p-settings .p-row", "App lock"), null);
});

await test("a new chat on a phone leaves the keyboard down until the box is tapped", async () => {
  await goTo("#/chat/new");
  await settle(40);
  const box = document.querySelector(".composer [contenteditable], .composer textarea");
  assert.ok(box, "the chat box is there");
  assert.notEqual(document.activeElement, box);
});

window.__TAURI_INTERNALS__ = bridge;

await test("in the app a send gives a light tap", async () => {
  assert.equal(native.inApp(), true);
  native.tap();
  await settle();
  assert.deepEqual(bridged.at(-1), { command: "plugin:haptics|impact_feedback", args: { style: "light" } });
});

await test("notifications are asked for once, on the first send, and never again after an answer", async () => {
  await native.askToNotify();
  assert.equal(FakeNotification.asked, 1);
  assert.equal(FakeNotification.permission, "granted");
  await native.askToNotify();
  assert.equal(FakeNotification.asked, 1);
});

await test("an answer that finishes in the background shows a notification; in front it does not", async () => {
  setHidden(false);
  assert.equal(native.chatFinished({ id: "s1", running: false }, chats), false);
  setHidden(true);
  assert.equal(native.chatFinished({ id: "s1", running: true }, chats), false);
  assert.equal(native.chatFinished({ id: "s1", running: false }, chats), true);
  assert.deepEqual(shown.at(-1), { title: "Answer ready", body: "In Trip plan" });
  assert.equal(native.chatFinished({ id: "gone", running: false }, chats), true);
  assert.deepEqual(shown.at(-1), { title: "Answer ready", body: "Open Project Athena to read it." });
  FakeNotification.permission = "denied";
  assert.equal(native.chatFinished({ id: "s1", running: false }, chats), false);
  setHidden(false);
  assert.equal(shown.length, 2);
});

await test("Settings in the app has App lock, on as the app says", async () => {
  await goTo("#/chat");
  await goTo("#/settings");
  await settle();
  const row = byText(".p-settings .p-row", "App lock");
  assert.ok(row);
  assert.equal(text(row.querySelector(".p-s")), "Face ID or a fingerprint when the app opens");
  assert.equal(row.querySelector('[role="switch"]').getAttribute("aria-label"), "App lock");
  assert.equal(row.querySelector('[role="switch"]').getAttribute("aria-checked"), "true");
  assert.ok(bridged.some((c) => c.command === "saved"));
});

await test("turning the lock off needs no Face ID; turning it on asks first", async () => {
  const sw = () => byText(".p-settings .p-row", "App lock").querySelector('[role="switch"]');
  bridged.length = 0;
  click(sw());
  await settle();
  assert.deepEqual(bridged, [{ command: "set_lock", args: { on: false } }]);
  assert.equal(text(document.querySelector(".toast")), "The app lock is off.");
  bridged.length = 0;
  click(sw());
  await settle();
  assert.deepEqual(bridged.map((c) => c.command), ["plugin:biometric|authenticate", "set_lock"]);
  assert.deepEqual(bridged[0].args, { reason: "Turn on the app lock", allowDeviceCredential: true });
  assert.deepEqual(bridged[1].args, { on: true });
  assert.equal(text(document.querySelector(".toast")), "The app asks for Face ID or a fingerprint when it opens.");
});

await test("when Face ID says no, the lock stays off and the reason shows", async () => {
  const sw = () => byText(".p-settings .p-row", "App lock").querySelector('[role="switch"]');
  click(sw());
  await settle();
  assert.equal(sw().getAttribute("aria-checked"), "false");
  refuse = { command: "plugin:biometric|authenticate", error: { message: "Face ID was canceled." } };
  bridged.length = 0;
  click(sw());
  await settle();
  assert.equal(sw().getAttribute("aria-checked"), "false");
  assert.equal(bridged.some((c) => c.command === "set_lock"), false);
  assert.equal(text(document.querySelector(".toast")), "Face ID was canceled.");
  refuse = null;
  saved = { lock: false };
});

await test("sheets stay below the status bar and in the part of the screen the keyboard leaves", () => {
  const css = readFileSync(new URL("../static/css/phone.css", import.meta.url), "utf8");
  assert.match(css, /\.app\.phone \.p-sheet-layer \{ top: var\(--vvtop, 0px\); bottom: auto; height: var\(--vvh, 100%\); \}/);
  assert.match(css, /\.p-sheet \{[^}]*max-height: calc\(100% - 56px - env\(safe-area-inset-top\)\);/);
  assert.match(css, /\.p-sheet\.tall \{ top: calc\(56px \+ env\(safe-area-inset-top\)\); \}/);
});

done();
