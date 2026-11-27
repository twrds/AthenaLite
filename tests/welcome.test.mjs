/** First run: the two steps, what they send, and the hand-over to the app. */

import assert from "node:assert/strict";
import { baseState, byText, calls, click, done, settle, startPage, test, text } from "./_env.mjs";

const VAULTS = {
  vaults: [
    { path: "/home/example/Documents/Work notes", display: "~/Documents/Work notes", name: "Work notes", source: "obsidian" },
    { path: "/home/example/Documents/Recipes", display: "~/Documents/Recipes", name: "Recipes", source: "found" },
  ],
  current: null,
  suggested: "~/Documents/Athena Vault",
};
const CLOUD = [
  { provider: "anthropic", label: "Anthropic", baseUrl: "https://api.anthropic.com" },
  { provider: "openai-compatible", label: "Other (OpenAI-compatible)", baseUrl: "" },
];

let state = baseState({ setupDone: false, vault: null, model: null });
let localModels = [];

const routes = {
  "GET /api/state": () => state,
  "GET /api/setup/vaults": () => VAULTS,
  "GET /api/setup/models": () => ({ local: localModels, cloud: CLOUD }),
  "POST /api/setup/vault": (body) => {
    if (body.path === "/bad") throw { status: 400, kind: "bad-request", message: "That folder does not exist." };
    const path = body.create ? "/home/example/Documents/Athena Vault" : body.path;
    const vault = { path, display: path.replace("/home/example", "~"), name: path.split("/").pop(), exists: true, obsidian: true };
    state = { ...state, vault };
    return { vault };
  },
  "POST /api/setup/model": (body) => {
    const model = body.kind === "local"
      ? { kind: "local", provider: body.provider, label: "Ollama", baseUrl: body.baseUrl, model: body.model }
      : { kind: "cloud", provider: body.provider, label: "Anthropic", baseUrl: "https://api.anthropic.com", model: body.model, keySaved: true, keyHint: "abcd" };
    state = { ...state, model };
    return { model };
  },
  "POST /api/setup/done": () => { state = { ...state, setupDone: true }; return { ok: true }; },
  "GET /api/egress/summary": () => state.egress,
};

const { document } = await startPage({ routes });
const start = () => byText("button", "Start");

await test("first run shows the welcome and no rail", () => {
  assert.equal(text(document.querySelector("h1.title")), "Welcome to Athena Lite");
  assert.ok(document.querySelector("#app").classList.contains("bare"));
  assert.equal(document.title, "Welcome · Athena Lite");
  assert.equal(start().disabled, true);
});

await test("found vaults are listed with their short paths", () => {
  const options = [...document.querySelectorAll('[aria-label="Vault folder"] .opt')].map(text);
  assert.deepEqual(options, ["Work notes~/Documents/Work notes", "Recipes~/Documents/Recipes", "Make a new Vault~/Documents/Athena Vault", "Use another folder"]);
  const first = document.querySelector('[aria-label="Vault folder"] .opt');
  assert.equal(first.getAttribute("role"), "radio");
  assert.equal(first.getAttribute("aria-label"), "Work notes, ~/Documents/Work notes");
});

await test("picking a vault saves it and allows Start", async () => {
  click(byText('[aria-label="Vault folder"] .opt', "Work notes"));
  await settle();
  const sent = calls.filter((c) => c.path === "/api/setup/vault").at(-1);
  assert.deepEqual(sent.body, { path: "/home/example/Documents/Work notes" });
  assert.equal(byText('[aria-label="Vault folder"] .opt', "Work notes").getAttribute("aria-checked"), "true");
  assert.ok(document.querySelector(".stepnum").classList.contains("done"));
  assert.equal(start().disabled, false);
});

await test("another folder: a refusal is shown in words", async () => {
  click(byText('[aria-label="Vault folder"] .opt', "Use another folder"));
  await settle();
  const input = document.querySelector('[aria-label="Folder path"]');
  assert.ok(input);
  input.value = "/bad";
  input.closest("form").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle();
  assert.equal(text(document.querySelector('[aria-label="Vault folder"] .error')), "That folder does not exist.");
});

await test("make a new vault sends create", async () => {
  click(byText('[aria-label="Vault folder"] .opt', "Make a new Vault"));
  await settle();
  assert.deepEqual(calls.filter((c) => c.path === "/api/setup/vault").at(-1).body, { create: true });
  assert.ok(byText('[aria-label="Vault folder"] .opt[aria-checked="true"]', "Athena Vault"));
});

await test("no local model: the page says so and links to Ollama", () => {
  const picker = document.querySelector('[aria-label="Model"]');
  assert.match(text(picker), /No model found on this computer/);
  const link = picker.querySelector('a[href="https://ollama.com"]');
  assert.equal(link.getAttribute("rel"), "noopener noreferrer");
  assert.equal(link.getAttribute("target"), "_blank");
  assert.match(text(document.querySelector(".steps")), /You can also add one later in Settings\./);
});

await test("an API key is sent once and shown only by its last characters", async () => {
  click(byText('[aria-label="Model"] .opt', "Use an API key"));
  await settle();
  const form = document.querySelector(".cloud-form");
  assert.ok(form, "the key form opens");
  assert.equal(form.querySelector('[aria-label="Server address"]'), null);
  form.querySelector('[aria-label="API key"]').value = "test-key-0000-abcd";
  form.querySelector('[aria-label="Model name"]').value = "claude-sonnet-5-5";
  form.dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle();
  const sent = calls.filter((c) => c.path === "/api/setup/model").at(-1).body;
  assert.deepEqual(sent, { kind: "cloud", provider: "anthropic", apiKey: "test-key-0000-abcd", model: "claude-sonnet-5-5" });
  const chosen = document.querySelector('[aria-label="Model"] .opt[aria-checked="true"]');
  assert.equal(text(chosen), "Anthropic · claude-sonnet-5-5key ending abcd");
  assert.ok(!document.body.textContent.includes("test-key-0000"));
  assert.equal(document.querySelectorAll(".stepnum.done").length, 2);
});

await test("the other-provider form asks for a server address", async () => {
  click(byText('[aria-label="Model"] .opt', "Anthropic"));
  await settle();
  const select = document.querySelector('.cloud-form [aria-label="Provider"]');
  select.value = "openai-compatible";
  select.dispatchEvent(new window.Event("change"));
  await settle();
  assert.ok(document.querySelector('.cloud-form [aria-label="Server address"]'));
});

await test("Start finishes first run and opens the app on Chat", async () => {
  click(start());
  await settle(60);
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/api/setup/done"));
  assert.ok(!document.querySelector("#app").classList.contains("bare"));
  assert.equal(window.location.hash, "#/chat");
  assert.equal(text(document.querySelector(".bar h1")), "New chat");
  assert.equal(text(document.querySelector(".hello h2")), "What can I help with?");
  assert.equal(document.querySelector('.side a[aria-current="page"]').dataset.area, "chat");
});

done();
