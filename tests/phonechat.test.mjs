/** Chat on a phone (docs/PLAN-mobile.md, stage 2): the chat box is one row (+, the text, the mic
 *  or send, stop while it answers) above the keyboard; + opens a sheet with Camera, Photos,
 *  Files, From the Vault, Search the web, Changes and Reasoning; the model opens a sheet grouped
 *  by where models run; answers have Copy, Ask again and More (Save as note, Share). */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { baseState, calls, click, done, goTo, settle, startPage, test, text } from "./_env.mjs";

const NOW = Date.now();
const state = baseState({ reasoning: { table: [["qwen3", "switch"]], choices: {}, refused: [] } });
const chats = [{ id: "s1", title: "Coast weekend", createdAt: NOW - 60_000, updatedAt: NOW - 60_000, running: false }];
const messages = [
  { id: "m1", role: "user", text: "Plan two days on the coast.", at: NOW - 60_000 },
  { id: "m2", role: "assistant", text: "Here is a plan.", at: NOW - 50_000, reasoning: "Short drives.",
    steps: [{ id: "t1", label: "Searched the web, read 3 pages", status: "done", tool: "web_search" }], files: [], sources: [], notices: [] },
];
const local = (model) => ({ kind: "local", provider: "ollama", label: "Ollama", baseUrl: "http://127.0.0.1:11434", model, display: model });
const cloud = Array.from({ length: 14 }, (_, i) => ({ kind: "cloud", provider: "openrouter", label: "OpenRouter", endpointId: "e1", model: `vendor/model-${i}`, display: `model-${i}` }));
let reasoningAsked = null;
let notePosted = null;
let retried = 0;
const routes = {
  "GET /api/session": () => ({ version: "0.1.0", remote: true, signedIn: true, device: { id: "d1", name: "Sam's phone" }, host: [], computer: "Sam's Mac mini" }),
  "GET /api/state": () => state,
  "GET /api/prefs": () => state.prefs,
  "GET /api/recent": () => ({ items: [] }),
  "GET /api/chat/sessions": () => ({ sessions: chats }),
  "GET /api/chat/sessions/s1": () => ({ session: { ...chats[0], folders: [] }, messages: structuredClone(messages) }),
  "GET /api/chat/models": () => ({ groups: [
    { label: "Ollama", kind: "local", models: [local("qwen3:14b"), local("gemma4:27b"), local("llama4:16x17b")] },
    { label: "OpenRouter", kind: "cloud", endpointId: "e1", reachable: true, models: cloud },
    { label: "Lab box", kind: "server", endpointId: "e2", reachable: false, models: [] },
  ] }),
  "PATCH /api/chat/sessions/s1": (body) => ({ session: { ...chats[0], folders: [], model: body.model } }),
  "POST /api/chat/reasoning": (body) => { reasoningAsked = body; return { choices: { [`ollama|${body.model.model}`]: body.level } }; },
  "POST /api/notes": (body) => { notePosted = body; return { note: { path: "Notes/Coast weekend.md", title: body.title } }; },
  "POST /api/chat/sessions/s1/retry": () => {
    retried += 1;
    return { sse: [{ type: "start", userMessage: messages[0] }, { type: "text", text: "A new plan." }, { type: "done" }] };
  },
};

const { document, window } = await startPage({ routes, hash: "#/chat", width: 390 });
const app = document.querySelector("#app");
const shell = await import("../static/js/phone/shell.js");
const sheets = await import("../static/js/phone/chatsheets.js");
const composer = () => document.querySelector(".chat .composer");
const sheet = () => document.querySelector(".p-sheet-layer:not(.closing) .p-sheet");

await test("the chat box is one row: +, the text, and the mic while it is empty", () => {
  assert.ok(composer().querySelector(":scope > .p-plus"));
  assert.ok(composer().querySelector(":scope > .composer-box"));
  assert.ok(composer().querySelector(":scope > .p-mic"));
  assert.ok(composer().classList.contains("is-empty"), "empty: the mic shows where send is");
  assert.equal(composer().querySelector(".p-plus").getAttribute("aria-label"), "Add");
  assert.equal(composer().querySelector(".p-mic").getAttribute("aria-label"), "Dictate");
  assert.match(composer().querySelector(".composer-box").outerHTML, /Ask anything"/, "no dropping files on a phone");
});

await test("the mic opens the keyboard, whose own mic dictates", async () => {
  click(composer().querySelector(".p-mic"));
  await settle();
  assert.match(text(document.querySelector(".toast, #toast, [role='status']") ?? document.body), /Tap the mic on your keyboard to dictate\./);
});

await test("+ opens a sheet: Camera, Photos, Files, From the Vault, Search the web, Changes, Reasoning", async () => {
  click(composer().querySelector(".p-plus"));
  await settle();
  assert.ok(sheet());
  assert.deepEqual([...sheet().querySelectorAll(".p-tile")].map(text), ["Camera", "Photos", "Files"]);
  assert.deepEqual([...sheet().querySelectorAll(".p-t")].map(text), ["From the Vault", "Search the web", "Changes", "Reasoning"]);
  const web = sheet().querySelector(".p-sw");
  assert.equal(web.getAttribute("aria-checked"), "true");
  const segs = [...sheet().querySelectorAll(".p-segs")];
  assert.deepEqual([...segs[0].querySelectorAll("button")].map(text), ["Ask first", "Auto"]);
  assert.deepEqual([...segs[1].querySelectorAll("button")].map(text), ["Auto", "Off", "On"], "the levels this model has");
});

await test("the sheet's choices change the chat: web off, Ask first, reasoning Off", async () => {
  click(sheet().querySelector(".p-sw"));
  const changes = sheet().querySelectorAll(".p-segs")[0];
  click(changes.querySelector("[data-key='ask']"));
  assert.equal(changes.style.getPropertyValue("--at"), "0", "the highlight slides to Ask first");
  click(sheet().querySelectorAll(".p-segs")[1].querySelector("[data-key='off']"));
  await settle();
  assert.equal(reasoningAsked.level, "off");
  const pills = document.querySelector(".chat .crow");
  assert.equal(pills.querySelector(".pill").getAttribute("aria-pressed"), "false", "web is off");
  assert.equal(text(pills.querySelectorAll(".pill")[1]), "Ask first");
});

await test("Camera asks for a picture from the camera; Files for any file", async () => {
  const input = document.querySelector(".chat input[type='file']");
  let opened = 0;
  input.click = () => { opened += 1; };
  click(sheet().querySelector(".p-tile"));
  await settle(300);
  assert.equal(opened, 1);
  assert.equal(input.getAttribute("accept"), "image/*");
  assert.equal(input.getAttribute("capture"), "environment");
  click(composer().querySelector(".p-plus"));
  await settle();
  click(sheet().querySelectorAll(".p-tile")[2]);
  await settle(300);
  assert.equal(input.getAttribute("accept"), null);
  assert.equal(input.getAttribute("capture"), null);
});

await test("From the Vault opens the search over files, mail, chats and workflows", async () => {
  click(composer().querySelector(".p-plus"));
  await settle();
  click(sheet().querySelector(".p-row"));
  await settle(300);
  assert.ok(!document.querySelector(".chat .mention").hidden);
});

await test("the model opens a sheet grouped by where models run, the current one checked", async () => {
  document.querySelector(".chat .mention").hidden = true;
  click(document.querySelector(".chat .p-model"));
  await settle();
  assert.equal(text(sheet().querySelector(".p-sheet-title h2")), "Model");
  assert.deepEqual([...sheet().querySelectorAll(".p-glabel")].map(text), ["Sam's Mac mini · Ollama", "Cloud · OpenRouter", "Lab box"]);
  const rows = [...sheet().querySelectorAll(".p-row.plain")];
  assert.deepEqual(rows.map((r) => text(r.querySelector(".p-t"))), ["qwen3:14b", "gemma4:27b", "llama4:16x17b"]);
  assert.deepEqual(rows.map((r) => text(r.querySelector(".p-s") ?? r)), ["14B · thinks", "27B", "llama4:16x17b"]);
  assert.equal(rows[0].getAttribute("aria-selected"), "true");
  assert.match(text(sheet()), /14 models/, "a long group is one row until it is opened");
  assert.match(text(sheet()), /Not reachable/);
  assert.equal(text(sheet().querySelector(".p-sheet-foot")), "Local models run on Sam's Mac mini. The phone only shows the answers.");
});

await test("searching finds models in every group; picking one sets it", async () => {
  const input = sheet().querySelector("input[type='search']");
  input.value = "model-1";
  input.dispatchEvent(new window.Event("input"));
  const names = [...sheet().querySelectorAll(".p-row.plain .p-t")].map(text);
  assert.deepEqual(names, ["model-1", "model-10", "model-11", "model-12", "model-13"]);
  click(sheet().querySelector(".p-row.plain"));
  await settle();
  assert.equal(text(document.querySelector(".chat .p-model-n")), "model-1");
  assert.equal(text(document.querySelector(".chat .p-model-w")), "at OpenRouter");
});

await test("in a chat: your message in a bubble, steps one line each, Copy, Ask again and More", async () => {
  await goTo("#/chat/s1");
  await settle();
  assert.equal(text(document.querySelector(".msg-user .bubble")), "Plan two days on the coast.");
  assert.equal(text(document.querySelector(".ai .step")), "Searched the web, read 3 pages");
  assert.ok(document.querySelector(".ai details.reasoning"));
  const tools = [...document.querySelectorAll(".ai .msg-tools button")].map((b) => b.getAttribute("aria-label"));
  assert.deepEqual(tools, ["Copy answer", "Ask again", "More for this answer"]);
});

await test("More saves the answer as a note", async () => {
  click(document.querySelector("[aria-label='More for this answer']"));
  await settle();
  assert.deepEqual([...sheet().querySelectorAll(".p-t")].map(text), ["Save as note"], "Share only where the phone can share");
  click(sheet().querySelector(".p-row"));
  await settle();
  assert.deepEqual(notePosted, { title: "Coast weekend", body: "Here is a plan." });
});

await test("Ask again answers the last message again", async () => {
  click(document.querySelector("[aria-label='Ask again']"));
  await settle(100);
  assert.equal(retried, 1);
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/api/chat/sessions/s1/retry"));
  assert.match(text(document.querySelector(".ai:last-child")), /A new plan\./);
});

await test("the page follows the keyboard: the visible height, and a class while it is up", () => {
  const listeners = {};
  window.visualViewport = { height: 844, offsetTop: 0, addEventListener: (k, fn) => { listeners[k] = fn; }, removeEventListener: (k) => { delete listeners[k]; } };
  Object.defineProperty(window, "innerHeight", { value: 844, configurable: true });
  const box = document.createElement("div");
  const stop = shell.followKeyboard(box);
  assert.equal(box.style.getPropertyValue("--vvh"), "844px");
  window.visualViewport.height = 500;
  window.visualViewport.offsetTop = 40;
  listeners.resize();
  assert.equal(box.style.getPropertyValue("--vvh"), "500px");
  assert.equal(box.style.getPropertyValue("--vvtop"), "40px");
  assert.ok(box.classList.contains("p-kb"));
  stop();
  assert.equal(box.style.getPropertyValue("--vvh"), "");
  assert.ok(!listeners.resize);
  assert.ok(app.classList.contains("phone"));
});

await test("in the phone app the keyboard is seen even though the web view's innerHeight shrinks with it", () => {
  const listeners = {};
  window.visualViewport = { width: 402, height: 874, offsetTop: 0, addEventListener: (k, fn) => { listeners[k] = fn; }, removeEventListener: (k) => { delete listeners[k]; } };
  Object.defineProperty(window, "innerHeight", { value: 874, configurable: true });
  const box = document.createElement("div");
  const stop = shell.followKeyboard(box);
  assert.ok(!box.classList.contains("p-kb"));
  window.visualViewport.height = 538;
  Object.defineProperty(window, "innerHeight", { value: 538, configurable: true });
  listeners.resize();
  assert.ok(box.classList.contains("p-kb"));
  window.visualViewport.height = 874;
  Object.defineProperty(window, "innerHeight", { value: 874, configurable: true });
  listeners.resize();
  assert.ok(!box.classList.contains("p-kb"));
  window.visualViewport.width = 874;
  window.visualViewport.height = 402;
  Object.defineProperty(window, "innerHeight", { value: 402, configurable: true });
  listeners.resize();
  assert.ok(!box.classList.contains("p-kb"), "turning the phone is not the keyboard");
  stop();
});

await test("with the keyboard up the tabs go and no room is kept for them", () => {
  const css = readFileSync(new URL("../static/css/phone.css", import.meta.url), "utf8");
  assert.match(css, /^\.app\.phone\.p-kb > \.p-tabs \{ display: none; \}/m);
  assert.match(css, /^\.app\.phone\.p-kb\.p-with-tabs > main \{ padding-bottom: 0; \}/m);
  assert.match(css, /^\.app\.phone\.p-kb \.composer-wrap \{ padding-bottom: 8px; \}/m);
});

await test("model notes: a plain size and thinking, nothing guessed", () => {
  assert.equal(sheets.sizeOf("qwen3.8:27b"), "27B");
  assert.equal(sheets.sizeOf("gpt-oss:20b"), "20B");
  assert.equal(sheets.sizeOf("llama4:16x17b"), "");
  assert.equal(sheets.sizeOf("mistral-small-4"), "");
});

await test("phone-only controls are hidden on the desktop, and the box is styled for a thumb", () => {
  const css = readFileSync(new URL("../static/css/phone.css", import.meta.url), "utf8");
  assert.match(css, /^\.p-only \{ display: none; \}/m);
  assert.match(css, /\.phone \.composer \{ display: flex;[^}]*border-radius: 27px; \}/);
  assert.match(css, /\.phone \.composer\.is-empty \.send, \.phone \.composer:not\(\.is-empty\) \.p-mic \{ display: none; \}/);
  assert.match(css, /\.app\.phone \{ top: var\(--vvtop, 0px\); bottom: auto; height: var\(--vvh, 100%\); \}/);
  assert.match(css, /\.phone \.msg-user \.bubble \{[^}]*border-radius: 22px; background: var\(--press\);/);
});

done();
