/** Updating the phone app (docs/PLAN-mobile.md, stage 7, static/js/phone/settings.js): About shows
 *  the app's version, and when the computer says a newer app is out, the way to it. On Android
 *  the app gets it from the computer and Android installs it; on iPhone TestFlight opens. In a
 *  browser there is no app row. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { baseState, click, done, goTo, settle, startPage, test, text } from "./_env.mjs";

const state = baseState();
let latest = { version: "0.9.2", android: true };
const routes = {
  "GET /api/session": () => ({ version: "0.9.2", remote: true, signedIn: true, device: { id: "d1", name: "Sam's phone" },
    host: ["mini.tail1234.ts.net"], computer: "Sam's Mac mini", app: latest }),
  "GET /api/state": () => state,
  "GET /api/prefs": () => state.prefs,
  "GET /api/recent": () => ({ items: [] }),
  "GET /api/chat/sessions": () => ({ sessions: [] }),
  "GET /api/chat/models": () => ({ groups: [] }),
};

const { document, window } = await startPage({ routes, hash: "#/chat", width: 390 });
const settings = await import("../static/js/phone/settings.js");
const store = await import("../static/js/store.js");

const rows = () => [...document.querySelectorAll(".p-settings .p-row .p-t")].map(text);
const updateRow = () => document.querySelector(".p-settings .p-update");
let platform = "android";
let testflight = false;
let answer = { started: true };
const bridged = [];
const open = async () => {
  await goTo("#/chat");
  store.setSession(routes["GET /api/session"]());
  await goTo("#/settings");
  await settle(40);
};

await test("versions compare as numbers", () => {
  assert.equal(settings.newer("0.10.0", "0.9.9"), true);
  assert.equal(settings.newer("0.9.2", "0.9.2"), false);
  assert.equal(settings.newer("v0.9.1", "0.9.2"), false);
  assert.equal(settings.newer("0.9.2", "0.9.2-beta"), false);
});

await test("in a browser About has no app row", async () => {
  await goTo("#/settings");
  await settle(40);
  assert.ok(rows().includes("About"));
  assert.equal(rows().some((t) => t === "Phone app" || t.startsWith("Update the app")), false);
});

window.__TAURI_INTERNALS__ = {
  invoke: async (command, args) => {
    bridged.push({ command, args });
    if (command === "saved") return { mobile: true, appVersion: "0.9.1", platform, testflight, lock: false };
    if (command === "update_app") {
      if (answer instanceof Error) throw answer;
      return answer;
    }
    return null;
  },
};

await test("on Android with a newer app on the computer: Update the app to 0.9.2", async () => {
  await open();
  const row = updateRow();
  assert.ok(row, rows().join(" | "));
  assert.equal(text(row.querySelector(".p-t")), "Update the app to 0.9.2");
  assert.equal(text(row.querySelector(".p-s")), "This phone has 0.9.1");
  assert.equal(row.previousElementSibling?.querySelector(".p-t") && text(row.previousElementSibling.querySelector(".p-t")), "About");
});

await test("tapping it asks the app to update, and says Android asks next", async () => {
  bridged.length = 0;
  click(updateRow());
  await settle();
  assert.deepEqual(bridged.filter((c) => c.command === "update_app").length, 1);
  assert.equal(text(updateRow().querySelector(".p-s")), "Android asks you to install it.");
  assert.equal(updateRow().disabled, false);
});

await test("the first time Android asks to let the app install apps; the page says to tap again", async () => {
  answer = { allow: true };
  click(updateRow());
  await settle();
  assert.equal(text(document.querySelector(".toast")), "Allow Project Athena to install apps, then tap Update again.");
  assert.equal(text(updateRow().querySelector(".p-s")), "This phone has 0.9.1");
});

await test("when the update fails the reason shows", async () => {
  answer = Object.assign(new Error("Can't reach the computer."), {});
  click(updateRow());
  await settle();
  assert.equal(text(document.querySelector(".toast")), "Can't reach the computer.");
  answer = { started: true };
});

await test("with the newest app, or none for Android in the release, About shows the app's version", async () => {
  latest = { version: "0.9.1", android: true };
  await open();
  assert.equal(updateRow(), null);
  assert.ok(rows().includes("Phone app"));
  latest = { version: "0.9.2", android: false };
  await open();
  assert.equal(updateRow(), null, "no Android app in the release, no button");
  latest = null;
  await open();
  assert.equal(updateRow(), null);
  assert.ok(rows().includes("Phone app"));
});

await test("on iPhone installed from Xcode there is no TestFlight row", async () => {
  platform = "ios";
  latest = { version: "0.9.2", android: false };
  await open();
  assert.equal(updateRow(), null);
  assert.ok(rows().includes("Phone app"));
});

await test("on iPhone from TestFlight the update is in TestFlight", async () => {
  testflight = true;
  await open();
  const row = updateRow();
  assert.ok(row);
  assert.equal(text(row.querySelector(".p-s")), "Install it from TestFlight");
  bridged.length = 0;
  click(row);
  await settle();
  assert.equal(bridged.filter((c) => c.command === "update_app").length, 1);
});

await test("the update row dims while it works", () => {
  const css = readFileSync(new URL("../static/css/phone.css", import.meta.url), "utf8");
  assert.match(css, /\.p-settings button\.p-update:disabled \{ opacity: \.5; \}/);
});

await goTo("#/chat");
done();
