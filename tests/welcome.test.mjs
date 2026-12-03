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
let serverGroups = [];

const routes = {
  "GET /api/state": () => state,
  "GET /api/setup/vaults": () => VAULTS,
  "GET /api/setup/models": () => ({ local: localModels, cloud: CLOUD }),
  "GET /api/chat/models": () => ({ groups: serverGroups }),
  "POST /api/endpoints": (body) => {
    if (body.provider === "openai-compatible" && !body.baseUrl) throw { status: 400, kind: "bad-request", message: "Type the server's address, such as http://192.168.1.20:8080." };
    const endpoint = { id: "e1", label: body.label || "box.local", provider: body.provider, baseUrl: "http://box.local:8080/v1", kind: "server", host: "box.local", keySaved: Boolean(body.apiKey), keyHint: "" };
    serverGroups = [{ label: endpoint.label, kind: "server", endpointId: "e1", models: [{ kind: "server", endpointId: "e1", provider: body.provider, baseUrl: endpoint.baseUrl, label: endpoint.label, host: "box.local", model: "/srv/models/qwen3-8b", display: "qwen3-8b" }] }];
    return { endpoint, models: [{ model: "/srv/models/qwen3-8b", display: "qwen3-8b" }] };
  },
  "POST /api/setup/vault": (body) => {
    if (body.path === "/bad") throw { status: 400, kind: "bad-request", message: "That folder does not exist." };
    const path = body.create ? "/home/example/Documents/Athena Vault" : body.path;
    if (body.create) VAULTS.suggested = "~/Documents/Athena Vault 2";
    const vault = { path, display: path.replace("/home/example", "~"), name: path.split("/").pop(), exists: true, obsidian: true };
    state = { ...state, vault };
    return { vault };
  },
  "POST /api/setup/model": (body) => {
    const model = body.kind === "local"
      ? { kind: "local", provider: body.provider, label: "Ollama", baseUrl: body.baseUrl, model: body.model, display: body.model }
      : { kind: "server", endpointId: body.endpointId, provider: "openai-compatible", label: "box.local", host: "box.local", baseUrl: "http://box.local:8080/v1", model: body.model, display: "qwen3-8b" };
    state = { ...state, model };
    return { model };
  },
  "POST /api/setup/done": () => { state = { ...state, setupDone: true }; return { ok: true }; },
  "GET /api/egress/summary": () => state.egress,
};

const { document } = await startPage({ routes });
const start = () => byText("button", "Start");

await test("first run shows the welcome and no rail", () => {
  assert.equal(text(document.querySelector("h1.title")), "Welcome to Project Athena");
  assert.ok(document.querySelector("#app").classList.contains("bare"));
  assert.equal(document.title, "Welcome · Project Athena");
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
  // The folder it made is taken, so the next one is offered.
  assert.equal(text(byText('[aria-label="Vault folder"] .opt', "Make a new Vault").querySelector(".meta")), "~/Documents/Athena Vault 2");
});

await test("no model yet: the page says so and links to Ollama", () => {
  const picker = document.querySelector('[aria-label="Model"]');
  assert.match(text(picker), /No model found yet\./);
  const link = picker.querySelector('a[href="https://ollama.com"]');
  assert.equal(link.getAttribute("rel"), "noopener noreferrer");
  assert.equal(link.getAttribute("target"), "_blank");
  assert.match(text(document.querySelector(".steps")), /You can also add one later in Settings\./);
});

await test("a cloud provider asks for a key and no address", async () => {
  click(byText('[aria-label="Model"] .opt', "Add a model server"));
  await settle();
  const form = document.querySelector(".cloud-form");
  const kinds = () => [...form.querySelectorAll('[aria-label="Kind of server"] button')];
  assert.deepEqual(kinds().map(text), ["By address", "Anthropic", "OpenAI", "Google Gemini"]);
  assert.equal(form.querySelector('[aria-label="Kind of server"] [aria-pressed="true"]').textContent, "By address");
  const address = form.querySelector('[aria-label="Address"]');
  assert.equal(address.closest(".field").hidden, false);
  assert.equal(form.querySelector('[aria-label="Address start"]').value, "http://");
  assert.equal(text(byText(".cloud-form .field", "API key")), "API key (optional)");
  click(byText('[aria-label="Kind of server"] button', "Anthropic"));
  assert.equal(address.closest(".field").hidden, true);
  assert.equal(text(byText(".cloud-form .field span", "API key")), "API key");
  click(byText('[aria-label="Kind of server"] button', "By address"));
  assert.equal(address.closest(".field").hidden, false);
});

await test("an empty address is refused in words", async () => {
  const form = document.querySelector(".cloud-form");
  form.dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle();
  assert.match(text(document.querySelector('[aria-label="Model"] .error')), /Type the server's address/);
});

await test("a server by address: http:// is put in front, no key needed, and with no model yet its only model is picked", async () => {
  const form = document.querySelector(".cloud-form");
  form.querySelector('[aria-label="Address"]').value = "box.local:8080";
  form.dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(60);
  const sent = calls.filter((c) => c.path === "/api/endpoints").at(-1).body;
  assert.deepEqual(sent, { provider: "openai-compatible", apiKey: "", baseUrl: "http://box.local:8080" });
  assert.deepEqual(calls.filter((c) => c.path === "/api/setup/model").at(-1).body, { endpointId: "e1", model: "/srv/models/qwen3-8b" });
  const chosen = document.querySelector('[aria-label="Model"] .opt[aria-checked="true"]');
  assert.equal(text(chosen), "qwen3-8bbox.local");
  assert.equal(document.querySelectorAll(".stepnum.done").length, 2);
  assert.equal(document.querySelector(".cloud-form"), null);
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
