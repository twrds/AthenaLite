/** The chat box: how much the model thinks (a pill per model), the model used last, and a new chat's draft kept until it is sent. */

import assert from "node:assert/strict";
import { baseState, byText, calls, click, done, goTo, settle, startPage, test, text } from "./_env.mjs";

const QWEN = { kind: "local", provider: "ollama", baseUrl: "http://127.0.0.1:11434", label: "Ollama", model: "qwen3:14b" };
const LLAMA = { kind: "local", provider: "ollama", baseUrl: "http://127.0.0.1:11434", label: "Ollama", model: "llama3:8b" };
const OPUS = { kind: "cloud", endpointId: "e1", provider: "anthropic", label: "Anthropic", model: "claude-opus-5-5" };
let choices = {};
let sessions = [];

const routes = {
  "GET /api/state": () => baseState({
    reasoning: { table: [["claude", "levels"], ["qwen3", "switch"]], choices, refused: ["ollama|refused-model"] },
  }),
  "GET /api/egress/summary": () => baseState().egress,
  "GET /api/chat/sessions": () => ({ sessions }),
  "GET /api/chat/models": () => ({ groups: [
    { label: "Ollama", kind: "local", models: [QWEN, LLAMA, { ...LLAMA, model: "refused-model" }] },
    { label: "Anthropic", kind: "cloud", endpointId: "e1", reachable: true, models: [OPUS] },
  ], default: QWEN }),
  "POST /api/chat/reasoning": (body) => {
    const key = `${body.model.endpointId || body.model.provider}|${body.model.model}`;
    choices = { ...choices, [key]: body.level };
    if (body.level === "auto") delete choices[key];
    return { choices };
  },
  "POST /api/chat/upload": () => ({ attachment: { path: "Attachments/rr.xlsx", name: "rr.xlsx", display: "Vault/Attachments/rr.xlsx" } }),
  "POST /api/chat/sessions": (body) => {
    const session = { id: "s-new", title: "New chat", createdAt: 3, updatedAt: 3, model: body.model ?? null, folders: [], running: false };
    sessions = [session];
    return { session };
  },
  "GET /api/chat/sessions/s-new": () => ({ session: sessions[0], messages: [] }),
  "POST /api/chat/sessions/s-new/messages": () => ({ sse: [
    { type: "start", sessionId: "s-new", messageId: "u1", userMessage: { id: "u1", role: "user", text: "Plan Q2", attachments: [] } },
    { type: "text", text: "Done." },
    { type: "done", messageId: "m1", title: "Plan Q2" },
  ] }),
};

const { document } = await startPage({ routes, hash: "#/chat" });
const composer = () => document.querySelector(".composer");
const pill = () => composer().querySelector(".reason-pill");
const chatBox = () => composer().querySelector(".composer-box").composerBox;

async function pickModel(name) {
  click(composer().querySelector(".model-pill"));
  await settle(40);
  const menu = composer().querySelector(".model-menu");
  const group = name.startsWith("claude") ? "Anthropic" : "Ollama";
  click(byText(".model-menu .mm-provider", group));
  await settle();
  click(byText('.model-menu [role="option"]', name, menu));
  await settle(40);
}

await test("a model that only switches thinking shows Auto, Off and On, and the choice is kept for it", async () => {
  assert.equal(text(composer().querySelector(".model-pill")), "qwen3:14b");
  assert.equal(pill().hidden, false);
  assert.equal(text(pill()), "Reasoning");
  assert.equal(pill().dataset.level, "auto");
  click(pill());
  await settle();
  const menu = composer().querySelector(".reason-menu");
  assert.equal(menu.hidden, false);
  assert.equal(text(menu.querySelector(".menu-label")), "Reasoning for qwen3:14b");
  assert.deepEqual([...menu.querySelectorAll(".rm-name")].map(text), ["Auto", "Off", "On"]);
  assert.equal(text(menu.querySelectorAll(".rm-note")[1]), "No thinking. Much faster, and the chat stays small.");
  assert.equal(menu.querySelector('[aria-selected="true"] .rm-name').textContent, "Auto");
  click(byText(".reason-menu .rm-row", "Off"));
  await settle(40);
  const sent = calls.filter((c) => c.path === "/api/chat/reasoning").at(-1);
  assert.deepEqual(sent.body, { model: QWEN, level: "off" });
  assert.equal(menu.hidden, true);
  assert.equal(text(pill()), "Off");
  assert.equal(pill().dataset.level, "off");
});

await test("a model that cannot be steered, or whose server refused the setting, shows no pill", async () => {
  await pickModel("llama3:8b");
  assert.equal(text(composer().querySelector(".model-pill")), "llama3:8b");
  assert.equal(pill().hidden, true);
  await pickModel("refused-model");
  assert.equal(pill().hidden, true, "its server refused the setting before");
});

await test("a model with levels shows five, and Claude Opus says Off is its least", async () => {
  await pickModel("claude-opus-5-5");
  assert.equal(pill().hidden, false);
  assert.equal(text(pill()), "Reasoning");
  click(pill());
  await settle();
  const menu = composer().querySelector(".reason-menu");
  assert.deepEqual([...menu.querySelectorAll(".rm-name")].map(text), ["Auto", "Off", "Low", "Medium", "High"]);
  assert.equal(text(menu.querySelector(".menu-note")), "This model cannot turn thinking off; Off gives it the least.");
  click(byText(".reason-menu .rm-row", "Low"));
  await settle(40);
  assert.equal(text(pill()), "Low");
  // Back on Qwen, its own choice is there.
  await pickModel("qwen3:14b");
  assert.equal(text(pill()), "Off");
});

await test("a new chat keeps what was written and attached until it is sent", async () => {
  const box = chatBox();
  box.value = "Plan the Q2 forecast for the two new models";
  box.view.dispatch(box.view.state.tr.insertText(""));
  const input = composer().querySelector('input[type="file"]');
  Object.defineProperty(input, "files", { value: [new window.File(["a"], "rr.xlsx")], configurable: true });
  input.dispatchEvent(new window.Event("change"));
  await settle(40);
  assert.ok(byText(".composer .chip", "rr.xlsx"));
  await pickModel("llama3:8b");
  // Away and back: the same new chat, not yet in the list.
  await goTo("#/settings");
  await goTo("#/chat");
  await settle(40);
  assert.equal(calls.filter((c) => c.method === "POST" && c.path === "/api/chat/sessions").length, 0, "nothing was made");
  assert.equal(chatBox().value, "Plan the Q2 forecast for the two new models");
  assert.ok(byText(".composer .chip", "rr.xlsx"));
  assert.equal(text(composer().querySelector(".model-pill")), "llama3:8b");
});

await test("sending clears the draft, and the next new chat starts on the model used last", async () => {
  click(composer().querySelector(".send"));
  await settle(80);
  const made = calls.filter((c) => c.method === "POST" && c.path === "/api/chat/sessions");
  assert.equal(made.length, 1);
  assert.deepEqual(made[0].body.model, LLAMA);
  assert.equal(window.localStorage.getItem("athena-lite-new-chat-draft"), null);
  await goTo("#/chat");
  await settle(40);
  assert.equal(chatBox().value, "");
  assert.equal(composer().querySelectorAll(".chip").length, 0);
  assert.equal(text(composer().querySelector(".model-pill")), "llama3:8b", "the model used last, not the Settings default");
});

done();
