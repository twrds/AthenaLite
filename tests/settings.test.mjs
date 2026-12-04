/** Settings: Models, Mail (IMAP and Outlook on this PC), Calendar, Privacy (network and the log) and General. Connections and Skills are in connections.test.mjs and skills.test.mjs. */

import assert from "node:assert/strict";
import { baseState, byText, calls, click, done, goTo, settle, sources, startPage, test, text } from "./_env.mjs";

const NOW = Date.now();
let state = baseState({ egress: { today: 2, blockedToday: 1, keep: "public", keepDays: 7 } });
let entries = [
  { id: 3, at: NOW - 1000, method: "", host: "www.google-analytics.com", path: "", scope: "blocked", purpose: "other", bytesOut: 0, bytesIn: 0, status: 0, ms: 0, result: "blocked", reason: "Blocked 'www.google-analytics.com'. It is a known tracker." },
  { id: 2, at: NOW - 2000, method: "POST", host: "api.anthropic.com", path: "/v1/messages", scope: "public", purpose: "chat", bytesOut: 12_400, bytesIn: 900, status: 200, ms: 800, result: "sent", reason: "" },
];

let mailAccounts = [];
let testFails = false;
let outlookStatus = { available: false, reason: "Outlook on this PC needs Windows and classic Outlook.", stores: [] };
let serverModels = { e1: [{ model: "box-a", display: "box-a" }, { model: "box-b", display: "box-b" }] };
let nextModels = [];
let serverCount = 1;
let servers = [{ id: "e1", label: "Box", provider: "openai-compatible", baseUrl: "http://box.local:8080/v1", kind: "server", host: "box.local", keySaved: true, keyHint: "wxyz" }];

let calendars = [];
let calendarAnswer = null;

let outlookCalendars = { available: false, reason: "Outlook on this PC needs Windows and classic Outlook.", calendars: [] };

const calendarRoutes = {
  "GET /api/calendar/outlook": () => outlookCalendars,
  "GET /api/calendar/calendars": () => ({ calendars }),
  "POST /api/calendar/calendars": (body) => calendarAnswer(body),
  "PATCH /api/calendar/calendars/c1": (body) => {
    calendars = calendars.map((c) => (c.id === "c1" ? { ...c, ...(body.name ? { name: body.name } : {}), username: body.username ?? c.username } : c));
    return { calendar: calendars.find((c) => c.id === "c1") };
  },
  "POST /api/calendar/calendars/c1/refresh": () => ({ ok: true, added: 0, updated: 1, removed: 0 }),
  "POST /api/calendar/calendars/c2/refresh": () => { throw { status: 502, kind: "calendar", message: "The calendar link answered 500." }; },
  "DELETE /api/calendar/calendars/c2": () => { calendars = calendars.filter((c) => c.id !== "c2"); return { ok: true, events: 2 }; },
};

let updateData = { status: "unknown", behind: 0, commits: [], checkedAt: null, error: null, busy: null, message: null, local: { git: false }, blocked: null, launcher: false };
let applyAnswer = null;

const routes = {
  ...calendarRoutes,
  "GET /api/updates": () => updateData,
  "POST /api/updates/check": () => { updateData = { ...updateData, checkedAt: NOW, status: updateData.status === "unknown" ? "current" : updateData.status }; return updateData; },
  "POST /api/updates/apply": () => applyAnswer(),
  "GET /api/state": () => state,
  "GET /api/egress/summary": () => state.egress,
  "GET /api/egress/log": () => ({ entries, ...state.egress }),
  "DELETE /api/egress/log": () => { entries = []; state.egress = { ...state.egress, today: 0, blockedToday: 0 }; return state.egress; },
  "PATCH /api/prefs": (body) => {
    if (body.allowedHosts?.includes("bad host")) throw { status: 400, kind: "bad-request", message: "'bad host' is not a host name." };
    state.prefs = { ...state.prefs, ...body };
    return state.prefs;
  },
  "GET /api/prefs": () => state.prefs,
  "GET /api/prefs/search-key": () => ({ saved: false }),
  "GET /api/vault/status": () => ({ index: { files: 3 }, graph: { state: "ready", nodes: 1234 }, graphModel: "links" }),
  "PATCH /api/vault/graph": (body) => ({ graphModel: body.model }),
  "POST /api/vault/graph/rebuild": () => ({ ok: true }),
  "POST /api/prefs/search-key": () => ({ saved: true }),
  "GET /api/chat/models": () => ({ groups: [{ label: "Ollama", kind: "local", models: [
    { kind: "local", provider: "ollama", baseUrl: "http://127.0.0.1:11434", label: "Ollama", model: "qwen3:14b", display: "qwen3:14b" },
    { kind: "local", provider: "ollama", baseUrl: "http://127.0.0.1:11434", label: "Ollama", model: "llama3:8b", display: "llama3:8b" }] },
  ...servers.map((e) => ({ label: e.label, kind: "server", endpointId: e.id, models: (serverModels[e.id] ?? []).map((m) => ({ kind: "server", endpointId: e.id, label: e.label, ...m })) }))] }),
  "POST /api/endpoints": (body) => {
    if (body.provider === "openai-compatible" && !body.baseUrl) throw { status: 400, kind: "bad-request", message: "Type the server's address, such as http://192.168.1.20:8080." };
    const id = `e${++serverCount}`;
    const endpoint = { id, label: body.label || "studio.local", provider: body.provider, baseUrl: body.baseUrl, kind: "server", host: "studio.local", keySaved: false, keyHint: "" };
    servers = [...servers, endpoint];
    serverModels[id] = nextModels;
    return { endpoint, models: nextModels };
  },
  "GET /api/endpoints": () => ({ endpoints: servers }),
  "GET /api/mail/accounts": () => ({ accounts: mailAccounts, settings: {} }),
  "GET /api/mail/guess": (_, url) => ({ imapHost: "imap.fastmail.example", imapPort: 993, imapTls: true, smtpHost: "smtp.fastmail.example", smtpPort: 465, smtpTls: true,
    note: url.searchParams.get("email").endsWith("@outlook.example") ? "Outlook needs a Microsoft sign-in." : "" }),
  "GET /api/mail/outlook/status": () => outlookStatus,
  "POST /api/mail/accounts/o1/sync": () => {
    mailAccounts = mailAccounts.map((a) => (a.id === "o1" ? { ...a, lastSyncAt: NOW } : a));
    return { ok: true, new: 8 };
  },
  "DELETE /api/mail/accounts/o1": () => { mailAccounts = mailAccounts.filter((a) => a.id !== "o1"); return { ok: true }; },
  "POST /api/mail/accounts": (body) => {
    if (body.provider === "outlook") {
      const account = { id: "o1", provider: "outlook", name: "morgan.lee@contoso.example", address: "morgan.lee@contoso.example", host: "", canSend: true, lastSyncAt: null };
      mailAccounts = [...mailAccounts, account];
      return { account };
    }
    const account = { id: "a1", name: body.address, address: body.address, host: body.host, port: body.port, useTls: body.useTls, smtpHost: body.smtpHost, smtpPort: body.smtpPort, smtpUseTls: body.smtpUseTls, passwordSaved: true };
    mailAccounts = [account];
    return { account };
  },
  "POST /api/mail/accounts/a1/test": () => {
    if (testFails) throw { status: 400, kind: "bad-request", message: "The server refused the password." };
    return { ok: true };
  },
  "DELETE /api/mail/accounts/a1": () => { mailAccounts = []; return { ok: true }; },
  "POST /api/setup/model": (body) => ({ model: body.endpointId
    ? { kind: "server", endpointId: body.endpointId, label: "Studio", host: "studio.local", model: body.model, display: body.model }
    : { kind: "local", provider: body.provider, label: "Ollama", baseUrl: body.baseUrl, model: body.model } }),
  "GET /api/setup/vaults": () => ({ vaults: [], current: state.vault, suggested: "~/Documents/Athena Vault" }),
  "GET /api/schedules/python": () => python,
  "POST /api/schedules/python/fetch": () => { python = { ...python, fetching: true }; return python; },
};

let python = { installed: true, docker: true, version: "29.1.0", image: false, imageName: "project-athena-python:1", wanted: true, mode: "contained", fetching: false, fetchError: "" };

const { document } = await startPage({ routes, hash: "#/settings" });
const pane = () => document.querySelector(".spane");
const patches = () => calls.filter((c) => c.method === "PATCH" && c.path === "/api/prefs").map((c) => c.body);

await test("Settings opens on Models with the current model", () => {
  const nav = [...document.querySelectorAll(".snav .nav")].map(text);
  assert.deepEqual(nav, ["Models", "Mail", "Calendar", "Connections", "Skills", "Memory", "Claude Desktop", "Other devices", "Privacy", "General"]);
  assert.equal(document.querySelector('.snav [aria-current="page"]').textContent, "Models");
  assert.match(text(pane()), /qwen3:14bOllama on this computer/);
  assert.equal(document.querySelector('.side [aria-current="page"]').dataset.area, "settings");
});

await test("changing the model shows the models found and saves a pick, with no form to add a server", async () => {
  click(byText(".spane button", "Change"));
  await settle();
  const picker = pane().querySelector('[aria-label="Model"]');
  const options = [...picker.querySelectorAll(".opt")].map(text);
  assert.deepEqual(options.slice(0, 2), ["qwen3:14bOllama", "llama3:8bOllama"]);
  assert.ok(!options.some((o) => o.startsWith("Add a model server")), "adding is under Model servers");
  assert.equal(picker.querySelector("form"), null);
  assert.match(text(picker), /Missing one\? Add its server under Model servers\./);
  click(byText('[aria-label="Model"] .opt', "llama3:8b"));
  await settle();
  assert.deepEqual(calls.filter((c) => c.path === "/api/setup/model").at(-1).body, { kind: "local", provider: "ollama", baseUrl: "http://127.0.0.1:11434", model: "llama3:8b" });
  assert.match(text(pane()), /llama3:8bOllama on this computer/);
});

const serverCard = () => byText(".spane .group", "Model servers");
const form = () => serverCard().querySelector(".server-form");
const startOf = () => form().querySelector('[aria-label="Address start"]');
const addressOf = () => form().querySelector('[aria-label="Address"]');
function typeAddress(value) {
  addressOf().value = value;
  addressOf().dispatchEvent(new window.Event("input"));
}
function submit() {
  form().dispatchEvent(new window.Event("submit", { cancelable: true }));
}
const sent = () => calls.filter((c) => c.method === "POST" && c.path === "/api/endpoints").at(-1)?.body;

await test("model servers are listed with how many models each has, and end with Add a model server", async () => {
  await settle(40);
  const row = byText(".spane .srow", "Box");
  assert.match(text(row), /http:\/\/box\.local:8080\/v1 · key ending wxyz/);
  assert.equal(text(row.querySelector(".count")), "2 models");
  const add = serverCard().querySelector(".add-row");
  assert.equal(text(add), "Add a model serverAn address on your network, or a cloud provider's key.");
  assert.equal(form(), null);
});

await test("Add a model server opens the form in the card: http:// is picked and you type the rest", async () => {
  click(serverCard().querySelector(".add-row"));
  await settle();
  assert.equal(serverCard().querySelector(".add-row"), null);
  assert.deepEqual([...form().querySelectorAll('[aria-label="Kind of server"] button')].map(text), ["By address", "Anthropic", "OpenAI", "Google Gemini"]);
  assert.deepEqual([...startOf().options].map((o) => o.textContent), ["http://", "https://", "Custom"]);
  assert.equal(startOf().value, "http://");
  assert.equal(addressOf().placeholder, "192.168.1.20:8080");
  assert.equal(document.activeElement, addressOf());
  assert.equal(text(form().querySelector(".addr-hint")), "Ollama uses port 11434, LM Studio 1234, llama.cpp 8080.");
});

await test("a pasted full address moves its start into the choice", () => {
  typeAddress("https://models.example.com/v1");
  assert.equal(startOf().value, "https://");
  assert.equal(addressOf().value, "models.example.com/v1");
  typeAddress("http://10.0.0.5:1234");
  assert.equal(startOf().value, "http://");
  assert.equal(addressOf().value, "10.0.0.5:1234");
});

await test("Custom takes the whole address as typed", async () => {
  startOf().value = "custom";
  startOf().dispatchEvent(new window.Event("change"));
  assert.equal(addressOf().placeholder, "https://models.example.com/v1");
  assert.equal(text(form().querySelector(".addr-hint")), "Type the whole address, with http:// or https:// at the start.");
  typeAddress("https://gateway.example.com/llm/v1");
  assert.equal(startOf().value, "custom", "Custom keeps the start you typed");
  assert.equal(addressOf().value, "https://gateway.example.com/llm/v1");
  nextModels = [];
  submit();
  await settle(60);
  assert.equal(sent().baseUrl, "https://gateway.example.com/llm/v1");
});

await test("a server that lists no models asks for the model's name", async () => {
  const note = serverCard().querySelector(".server-note");
  assert.match(text(note), /studio\.local lists no models\. Type the model's name to use it\./);
  note.querySelector('[aria-label="Model name"]').value = "my-model";
  note.querySelector("form").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(40);
  assert.deepEqual(calls.filter((c) => c.path === "/api/setup/model").at(-1).body, { endpointId: "e2", model: "my-model" });
  assert.match(text(byText(".spane .group", "Default model")), /my-modelOn studio\.local/);
  assert.equal(serverCard().querySelector(".server-note"), null);
});

await test("a new server keeps the default model and offers Use as default", async () => {
  const before = calls.filter((c) => c.path === "/api/setup/model").length;
  click(serverCard().querySelector(".add-row"));
  await settle();
  assert.equal(startOf().value, "http://");
  typeAddress("192.168.1.31:1234");
  form().querySelector('[aria-label="Name"]').value = "Studio";
  nextModels = [{ model: "qwen3-coder:30b", display: "qwen3-coder:30b" }];
  submit();
  await settle(60);
  assert.deepEqual(sent(), { provider: "openai-compatible", apiKey: "", baseUrl: "http://192.168.1.31:1234", label: "Studio" });
  assert.equal(calls.filter((c) => c.path === "/api/setup/model").length, before, "the default stays");
  assert.match(text(byText(".spane .group", "Default model")), /my-model/);
  const row = serverCard().querySelector(".srow.fresh");
  assert.match(text(row), /Studio/);
  assert.equal(text(row.querySelector(".count")), "1 model");
  const note = serverCard().querySelector(".server-note");
  assert.match(text(note), /Connected\. qwen3-coder:30b is in the model list now\./);
  click(byText(".server-note button", "Use as default"));
  await settle(40);
  assert.deepEqual(calls.filter((c) => c.path === "/api/setup/model").at(-1).body, { endpointId: "e3", model: "qwen3-coder:30b" });
  assert.match(text(byText(".spane .group", "Default model")), /qwen3-coder:30b/);
});

await test("a server with several models offers Choose one, which opens the model list", async () => {
  click(serverCard().querySelector(".add-row"));
  await settle();
  typeAddress("192.168.1.40:8080");
  nextModels = [{ model: "a", display: "a" }, { model: "b", display: "b" }, { model: "c", display: "c" }];
  submit();
  await settle(60);
  assert.match(text(serverCard().querySelector(".server-note")), /Connected\. Its 3 models are in the model list now\./);
  click(byText(".server-note button", "Choose one"));
  await settle(40);
  assert.ok(pane().querySelector('[aria-label="Model"]'));
  click(byText(".spane button", "Done"));
});

await test("a cloud provider asks for its key only, an empty address is refused in words, Cancel closes", async () => {
  click(serverCard().querySelector(".add-row"));
  await settle();
  click(byText('[aria-label="Kind of server"] button', "Anthropic"));
  assert.equal(addressOf().closest(".field").hidden, true);
  assert.equal(form().querySelector('[aria-label="Name"]').closest(".field").hidden, true);
  assert.equal(text(byText(".server-form .field", "API key")).startsWith("API key"), true);
  assert.equal(form().querySelector('[aria-label="API key"]').placeholder, "API key");
  click(byText('[aria-label="Kind of server"] button', "By address"));
  assert.equal(addressOf().closest(".field").hidden, false);
  assert.equal(form().querySelector('[aria-label="API key"]').placeholder, "Only if the server needs one");
  submit();
  await settle(40);
  assert.match(text(form().querySelector(".error")), /Type the server's address/);
  click(byText(".server-form button", "Cancel"));
  assert.equal(form(), null);
  assert.ok(serverCard().querySelector(".add-row"));
});

await test("model servers can be removed", async () => {
  window.confirm = () => true;
  for (const id of ["e1", "e2", "e3", "e4"]) {
    routes[`DELETE /api/endpoints/${id}`] = () => { servers = servers.filter((e) => e.id !== id); return { ok: true }; };
  }
  for (const label of ["Box", "studio.local", "Studio", "studio.local"]) {
    click(byText(".spane .srow", label).querySelector(`[aria-label="Remove ${label}"]`));
    await settle(60);
  }
  assert.ok(calls.some((c) => c.method === "DELETE" && c.path === "/api/endpoints/e1"));
  assert.match(text(pane()), /None added\./);
});

await test("Mail: add an account with the servers guessed from the address", async () => {
  await goTo("#/settings/mail");
  await settle(40);
  assert.equal(document.querySelector('.snav [aria-current="page"]').textContent, "Mail");
  click(byText(".spane .add-row", "Add an account"));
  await settle();
  assert.equal(pane().querySelector('[aria-label="Account type"]'), null, "no Outlook choice where Outlook cannot be used");
  assert.ok(!text(pane()).includes("Outlook on this PC"));
  const form = pane().querySelector(".account-form");
  const email = form.querySelector('[aria-label="Email address"]');
  email.value = "sara@fastmail.example";
  email.dispatchEvent(new window.Event("change"));
  // The click lands while the guess is still on its way.
  click(byText(".account-form .more", "Server settings"));
  await settle(40);
  assert.ok(form.querySelector('[aria-label="Incoming server"]'), "server fields stay open after the guess");
  assert.equal(form.querySelector('[aria-label="Incoming server"]').value, "imap.fastmail.example");
  assert.equal(form.querySelector('[aria-label="Outgoing server"]').value, "smtp.fastmail.example");
  form.querySelector('[aria-label="Password"]').value = "test-app-password-1";
  form.dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(60);
  const sent = calls.filter((c) => c.path === "/api/mail/accounts" && c.method === "POST").at(-1).body;
  assert.equal(sent.address, "sara@fastmail.example");
  assert.equal(sent.host, "imap.fastmail.example");
  assert.equal(sent.password, "test-app-password-1");
  assert.equal(sent.smtpPassword, "test-app-password-1");
  assert.ok(calls.some((c) => c.path === "/api/mail/accounts/a1/test"));
  assert.match(text(pane()), /sara@fastmail\.example\s*imap\.fastmail\.example · Not synced yet/);
  assert.ok(!document.body.textContent.includes("test-app-password-1"));
});

await test("Mail: a refused sign-in is shown and the account opens for editing", async () => {
  testFails = true;
  click(byText(".spane .btn", "Edit"));
  await settle();
  const form = pane().querySelector(".account-form");
  assert.equal(form.querySelector('[aria-label="Email address"]').value, "sara@fastmail.example");
  assert.equal(form.querySelector('[aria-label="Password"]').getAttribute("placeholder"), "Leave empty to keep the saved one");
  form.dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(60);
  testFails = false;
});

await test("Mail: images, mark as read, and what Send does", async () => {
  await goTo("#/settings/general");
  await goTo("#/settings/mail");
  await settle(40);
  click(byText('.spane [aria-label="Images"] button', "On click"));
  await settle();
  assert.deepEqual(patches().at(-1), { mailRender: "blocked" });
  const select = pane().querySelector('[aria-label="When I press Send"]');
  assert.equal(select.value, "undo:300");
  select.value = "immediate:0";
  select.dispatchEvent(new window.Event("change"));
  await settle();
  assert.deepEqual(patches().at(-1), { mailSendMode: "immediate", mailSendDelay: 0 });
  click(pane().querySelector('[aria-label="Mark as read when opened"]'));
  await settle();
  assert.deepEqual(patches().at(-1), { mailMarkRead: false });
});

await test("Mail: attachments of new mail can be saved to a Vault folder, from everyone or some senders", async () => {
  const group = () => [...pane().querySelectorAll(".group")].find((g) => text(g.querySelector("h3")) === "Attachments");
  const choice = () => group().querySelector('[aria-label="Save attachments automatically"]');
  assert.deepEqual([...choice().querySelectorAll("button")].map(text), ["Off", "Everyone", "Some senders"]);
  assert.equal(choice().querySelector('[aria-pressed="true"]').textContent, "Off");
  assert.equal(text(group().querySelector(".srow .s")), "Attachments of new mail go into a Vault folder as they arrive.");
  assert.equal(group().querySelector('[aria-label="Attachments folder"]'), null, "no folder while it is off");
  click(byText('.spane [aria-label="Save attachments automatically"] button', "Everyone"));
  await settle(40);
  assert.deepEqual(patches().at(-1), { mailSaveAttachments: "all" });
  assert.equal(text(group().querySelector(".srow .s")),
    "Nothing saved yet. Programs, scripts, macro files and small pictures such as logos are left out.");
  const folder = group().querySelector('[aria-label="Attachments folder"]');
  assert.equal(folder.value, "Attachments");
  assert.equal(group().querySelector('[aria-label="Senders"]'), null, "senders only for Some senders");
  folder.value = "Invoices/2026";
  folder.dispatchEvent(new window.Event("change"));
  await settle(40);
  assert.deepEqual(patches().at(-1), { mailSaveFolder: "Invoices/2026" });
  click(byText('.spane [aria-label="Save attachments automatically"] button', "Some senders"));
  await settle(40);
  const senders = group().querySelector('[aria-label="Senders"]');
  assert.equal(text(senders.closest(".srow").querySelector(".s")), "One per line. An address, or @example.com for everyone there.");
  senders.value = "accounts@nordlicht-print.example\n@birchwood-studio.example, \n";
  senders.dispatchEvent(new window.Event("change"));
  await settle(40);
  assert.deepEqual(patches().at(-1), { mailSaveSenders: ["accounts@nordlicht-print.example", "@birchwood-studio.example"] });
  assert.equal(group().querySelector('[aria-label="Senders"]').value, "accounts@nordlicht-print.example\n@birchwood-studio.example");
});

await test("Mail: the attachments line says how much was saved", async () => {
  const { saveStatus } = await import("../static/js/views/settings.js");
  assert.equal(saveStatus("all", { saved: 1, lastAt: Date.UTC(2026, 11, 1, 12) }),
    "1 file saved so far, the last on Dec 1. Programs, scripts, macro files and small pictures such as logos are left out.");
  assert.match(saveStatus("senders", { saved: 14, lastAt: null }), /^14 files saved so far\. /);
});

await test("Mail: an account can be removed", async () => {
  window.confirm = () => true;
  click(pane().querySelector('[aria-label="Remove sara@fastmail.example"]'));
  await settle(60);
  assert.ok(calls.some((c) => c.method === "DELETE" && c.path === "/api/mail/accounts/a1"));
  assert.ok(byText(".spane .add-row", "Add an account"));
});

await test("Mail: Outlook on this PC is offered when Outlook answers, and adds a mailbox", async () => {
  outlookStatus = { available: true, reason: "", stores: [
    { id: "s1", name: "morgan.lee@contoso.example", address: "morgan.lee@contoso.example" },
    { id: "s2", name: "Personal Folders", address: "" }] };
  await goTo("#/settings/general");
  await goTo("#/settings/mail");
  await settle(40);
  click(byText(".spane .add-row", "Add an account"));
  await settle();
  const choice = pane().querySelector('[aria-label="Account type"]');
  assert.deepEqual([...choice.querySelectorAll("button")].map(text), ["Email (IMAP)", "Outlook on this PC"]);
  assert.equal(choice.querySelector('[aria-pressed="true"]').textContent, "Email (IMAP)");
  assert.ok(pane().querySelector('.account-form [aria-label="Email address"]'), "the IMAP form comes first");
  click(byText('.spane [aria-label="Account type"] button', "Outlook on this PC"));
  await settle();
  assert.equal(pane().querySelector('[aria-label="Email address"]'), null);
  const outlookForm = pane().querySelector(".outlook-form");
  assert.match(text(outlookForm), /Mail is read and sent through Outlook\. No password needed\./);
  assert.match(text(outlookForm), /Personal FoldersIn Outlook on this PC/);
  click(outlookForm.querySelector('[aria-label="Add morgan.lee@contoso.example"]'));
  await settle(60);
  assert.deepEqual(calls.filter((c) => c.path === "/api/mail/accounts" && c.method === "POST").at(-1).body, { provider: "outlook", store: "s1" });
  assert.deepEqual(calls.filter((c) => c.path === "/api/mail/accounts/o1/sync").at(-1).body, { folder: "INBOX" });
  assert.equal(text(document.querySelector(".toast")), "Account added. Fetching mail.");
  const row = byText(".spane .srow", "morgan.lee@contoso.example");
  assert.match(text(row), /Outlook on this PC · Synced /);
  assert.equal(byText(".spane .srow .btn", "Edit"), null, "an Outlook account has nothing to edit");
  let asked = "";
  window.confirm = (message) => { asked = message; return true; };
  click(row.querySelector('[aria-label="Remove morgan.lee@contoso.example"]'));
  await settle(60);
  assert.equal(asked, "Remove morgan.lee@contoso.example? Mail stays in Outlook; the copy here is deleted.");
  assert.ok(calls.some((c) => c.method === "DELETE" && c.path === "/api/mail/accounts/o1"));
});

await test("Calendar: CalDAV asks for a user name and app password, then adds what it finds", async () => {
  calendarAnswer = (body) => {
    if (!body.username) return { calendars: [], needsLogin: true };
    calendars = [
      { id: "c1", name: "Work", kind: "caldav", readOnly: false, host: "caldav.nordvik.example", username: body.username, passwordSaved: true, lastSyncAt: NOW - 60_000, enabled: true },
      { id: "c3", name: "Team", kind: "caldav", readOnly: true, host: "caldav.nordvik.example", username: body.username, passwordSaved: true, lastSyncAt: NOW - 60_000, enabled: true },
    ];
    return { calendars, needsLogin: false };
  };
  await goTo("#/settings/calendar");
  await settle(40);
  assert.equal(document.querySelector('.snav [aria-current="page"]').textContent, "Calendar");
  assert.match(text(pane()), /No calendars yet\. Add one below\./);
  const form = pane().querySelector('form[aria-label="Add a calendar"]');
  assert.equal(form.querySelector('[aria-label="Calendar address"]').getAttribute("placeholder"), "CalDAV address or a calendar link (.ics)");
  assert.match(text(form), /Or keep a calendar on this computer only\./);
  form.querySelector('[aria-label="Calendar address"]').value = "caldav.nordvik.example";
  form.dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(40);
  assert.match(text(form), /This server wants a user name and an app password/);
  form.querySelector('[aria-label="User name"]').value = "sara@nordvik.example";
  form.querySelector('[aria-label="App password"]').value = "test-cal-password-1";
  form.dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(60);
  const sent = calls.filter((c) => c.path === "/api/calendar/calendars" && c.method === "POST").map((c) => c.body);
  assert.deepEqual(sent, [{ address: "caldav.nordvik.example" },
    { address: "caldav.nordvik.example", username: "sara@nordvik.example", password: "test-cal-password-1" }]);
  assert.equal(text(document.querySelector(".toast")), "Added Work and Team.");
  const rows = [...pane().querySelectorAll(".card .srow")].map(text);
  assert.match(rows[0], /^Work\s*CalDAV · caldav\.nordvik\.example · can edit · updated 1 min ago/);
  assert.match(rows[1], /^Team\s*CalDAV · caldav\.nordvik\.example · read only/);
  assert.ok(pane().querySelector(".srow .sw.ro"), "a read-only calendar has the dashed mark");
  assert.ok(!document.body.textContent.includes("test-cal-password-1"));
});

await test("Calendar: a calendar link is added in one step, and a failing one says why", async () => {
  calendarAnswer = (body) => {
    const added = { id: "c2", name: "Holidays", kind: "ics", readOnly: true, host: "feeds.example", lastSyncAt: NOW - 5 * 60_000, enabled: true, lastError: null };
    calendars = [...calendars, added];
    return { calendars: [added], needsLogin: false, sent: body };
  };
  const form = pane().querySelector('form[aria-label="Add a calendar"]');
  form.querySelector('[aria-label="Calendar address"]').value = "webcal://feeds.example/holidays.ics";
  form.dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(60);
  assert.deepEqual(calls.filter((c) => c.path === "/api/calendar/calendars" && c.method === "POST").at(-1).body, { address: "webcal://feeds.example/holidays.ics" });
  assert.match(text(pane()), /Holidays\s*Calendar link · read only · updated 5 min ago/);
  click(pane().querySelector('[aria-label="Refresh Holidays"]'));
  await settle(60);
  assert.equal(text(document.querySelector(".toast")), "The calendar link answered 500.");
  calendars = calendars.map((c) => (c.id === "c2" ? { ...c, lastError: "The calendar link answered 500." } : c));
  click(pane().querySelector('[aria-label="Refresh Work"]'));
  await settle(60);
  assert.match(text(pane()), /Holidays\s*Calendar link · Could not refresh: The calendar link answered 500\./);
});

await test("Calendar: edit keeps the saved password unless a new one is typed, and remove asks first", async () => {
  click(pane().querySelector('[aria-label="Edit Work"]'));
  await settle();
  const form = pane().querySelector('form[aria-label="Edit Work"]');
  assert.equal(form.querySelector('[aria-label="User name"]').value, "sara@nordvik.example");
  assert.equal(form.querySelector('[aria-label="App password"]').getAttribute("placeholder"), "Leave empty to keep the saved one");
  form.querySelector('[aria-label="Name"]').value = "Work (Nordvik)";
  form.dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(60);
  const patched = calls.filter((c) => c.method === "PATCH" && c.path === "/api/calendar/calendars/c1").at(-1).body;
  assert.deepEqual(patched, { name: "Work (Nordvik)", username: "sara@nordvik.example" });
  assert.match(text(pane()), /Work \(Nordvik\)/);
  let asked = "";
  window.confirm = (message) => { asked = message; return true; };
  click(pane().querySelector('[aria-label="Remove Holidays"]'));
  await settle(60);
  assert.equal(asked, "Remove Holidays? Its events stay where they came from; the copy here is deleted.");
  assert.ok(!text(pane()).includes("Holidays"));
});

await test("Calendar: keep one on this computer, and how often calendars are read again", async () => {
  calendarAnswer = (body) => {
    const added = { id: "c4", name: body.name, kind: "local", readOnly: false, host: "", enabled: true };
    calendars = [...calendars, added];
    return { calendars: [added], needsLogin: false };
  };
  click(pane().querySelector(".cal-local"));
  await settle(60);
  assert.deepEqual(calls.filter((c) => c.path === "/api/calendar/calendars" && c.method === "POST").at(-1).body, { kind: "local", name: "My calendar" });
  assert.match(text(pane()), /My calendar\s*On this computer · can edit/);
  assert.equal(pane().querySelector('[aria-label="Refresh My calendar"]'), null);
  localStorage.setItem("athena-lite-advanced", "1");
  await goTo("#/settings/models");
  await goTo("#/settings/calendar");
  await settle(40);
  const select = pane().querySelector('[aria-label="Read calendars again every"]');
  assert.equal(select.value, "15");
  select.value = "60";
  select.dispatchEvent(new window.Event("change"));
  await settle();
  assert.deepEqual(patches().at(-1), { calendarRefreshMinutes: 60 });
  localStorage.setItem("athena-lite-advanced", "0");
});

await test("Calendar: only show weekdays", async () => {
  await goTo("#/settings/calendar");
  await settle(40);
  assert.match(text(pane()), /View\s*Only show weekdays\s*Week and month leave out the weekend\./);
  const toggle = pane().querySelector('[role="switch"][aria-label="Only show weekdays"]');
  assert.equal(toggle.getAttribute("aria-checked"), "false");
  click(toggle);
  await settle();
  assert.deepEqual(patches().at(-1), { calendarWeekdays: true });
});

await test("Privacy shows today and the log", async () => {
  await goTo("#/settings/privacy");
  assert.equal(text(pane().querySelector(".lede")), "2 requests left this computer today. 1 blocked.");
  const rows = [...pane().querySelectorAll("tbody tr")].map((tr) => [...tr.children].map(text));
  assert.equal(rows.length, 2);
  assert.deepEqual(rows[0].slice(1), ["www.google-analytics.com", "Other", "", "Blocked"]);
  assert.deepEqual(rows[1].slice(1), ["api.anthropic.com", "Chat", "12 KB", "Sent"]);
  const blocked = pane().querySelector("td.res-blocked");
  assert.match(blocked.getAttribute("title"), /known tracker/);
  assert.equal(pane().querySelector("td.host").getAttribute("title"), "www.google-analytics.com");
});

await test("Privacy names connection, helper program, skill, update and Docker traffic", async () => {
  const before = entries;
  entries = [
    { id: 7, at: NOW - 500, method: "POST", host: "mcp.tracker.example", path: "/mcp", scope: "public", purpose: "connection:Tracker", bytesOut: 300, bytesIn: 900, status: 200, ms: 40, result: "sent", reason: "" },
    { id: 6, at: NOW - 600, method: "CONNECT", host: "api.files.example", path: "", scope: "public", purpose: "helper:Files", bytesOut: 2000, bytesIn: 5000, status: 200, ms: 90, result: "sent", reason: "" },
    { id: 5, at: NOW - 700, method: "GET", host: "raw.githubusercontent.com", path: "/owner/repo/main/SKILL.md", scope: "public", purpose: "skill", bytesOut: 0, bytesIn: 900, status: 200, ms: 50, result: "sent", reason: "" },
    { id: 4, at: NOW - 800, method: "GET", host: "api.github.com", path: "/repos/owner/repo/compare", scope: "public", purpose: "update", bytesOut: 0, bytesIn: 900, status: 200, ms: 50, result: "sent", reason: "" },
    { id: 3, at: NOW - 900, method: "DOCKER RUN", host: "container node:22", path: "", scope: "public", purpose: "docker", bytesOut: 0, bytesIn: 0, status: 0, ms: 0, result: "sent", reason: "" },
  ];
  await goTo("#/settings/general");
  await goTo("#/settings/privacy");
  const why = [...pane().querySelectorAll("tbody tr td:nth-child(3)")].map(text);
  assert.deepEqual(why, ["Connection: Tracker", "Helper program: Files", "Skills", "Updates", "Docker"]);
  entries = before;
  await goTo("#/settings/general");
  await goTo("#/settings/privacy");
});

await test("turning on the allow list saves it and shows the hosts", async () => {
  const sw = pane().querySelector('[role="switch"][aria-label="Only allow places I turned on"]');
  assert.equal(sw.getAttribute("aria-checked"), "false");
  click(sw);
  await settle();
  assert.deepEqual(patches().at(-1), { networkPolicy: "allowed" });
  const input = pane().querySelector('[aria-label="Host name"]');
  assert.ok(input);
  input.value = "api.example.com";
  input.closest("form").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle();
  assert.deepEqual(patches().at(-1), { allowedHosts: ["api.example.com"] });
  assert.equal(text(pane().querySelector(".chips")), "api.example.com");
});

await test("a refused host is said in words and nothing is added", async () => {
  const input = pane().querySelector('[aria-label="Host name"]');
  input.value = "bad host";
  input.closest("form").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle();
  assert.equal(text(document.querySelector(".toast")), "'bad host' is not a host name.");
  assert.equal(text(pane().querySelector(".chips")), "api.example.com");
});

await test("removing a host saves the shorter list", async () => {
  click(pane().querySelector('[aria-label="Remove api.example.com"]'));
  await settle();
  assert.deepEqual(patches().at(-1), { allowedHosts: [] });
  assert.equal(pane().querySelectorAll(".chip").length, 0);
});

await test("advanced settings show the strict network and the log choice", async () => {
  assert.equal(byText(".spane .t", "This computer only"), null);
  click(document.querySelector('[aria-label="Show advanced settings"]'));
  await settle();
  assert.equal(window.localStorage.getItem("athena-lite-advanced"), "1");
  assert.ok(byText(".spane .t", "This computer only"));
  click(byText('.spane [aria-label="Log"] button', "Off"));
  await settle();
  assert.deepEqual(patches().at(-1), { egressLog: "off" });
});

await test("Clear empties the log", async () => {
  click(byText(".spane button", "Clear"));
  await settle();
  assert.ok(calls.some((c) => c.method === "DELETE" && c.path === "/api/egress/log"));
  const logCard = [...pane().querySelectorAll(".group")].find((g) => text(g).startsWith("Last 7 days")).querySelector(".card");
  assert.equal(text(logCard), "Nothing has left this computer.");
  assert.equal(text(document.querySelector(".egress-line")), "No requests out today");
});

await test("General shows the Vault and changes the theme", async () => {
  await goTo("#/settings/general");
  assert.match(text(pane()), /Vault~\/Documents\/Work notes/);
  click(byText('.spane [aria-label="Appearance"] button', "Dark"));
  await settle();
  assert.equal(document.documentElement.dataset.theme, "dark");
  assert.deepEqual(patches().at(-1), { theme: "dark" });
  assert.match(text(pane()), /0\.1\.0/);
});

await test("web search: DuckDuckGo by default, SearXNG asks for an address", async () => {
  assert.equal(pane().querySelector('[aria-label="Web search"] [aria-pressed="true"]').textContent, "DuckDuckGo");
  assert.match(text(pane()), /No setup needed\./);
  click(byText('.spane [aria-label="Web search"] button', "SearXNG"));
  await settle();
  assert.deepEqual(patches().at(-1), { searchEngine: "searxng" });
  const input = pane().querySelector('[aria-label="SearXNG address"]');
  input.value = "http://127.0.0.1:8888";
  input.closest("form").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle();
  assert.deepEqual(patches().at(-1), { searxngUrl: "http://127.0.0.1:8888" });
  click(byText('.spane [aria-label="Web search"] button', "Brave"));
  await settle();
  const key = pane().querySelector('[aria-label="Brave Search API key"]');
  key.value = "test-key-brave-1234";
  key.closest("form").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle();
  assert.deepEqual(calls.filter((c) => c.path === "/api/prefs/search-key" && c.method === "POST").at(-1).body, { key: "test-key-brave-1234" });
  assert.equal(key.value, "");
  assert.match(text(pane()), /A key is saved\./);
});

await test("knowledge graph: links only by default, can be turned off, can be rebuilt", async () => {
  await settle(40);
  assert.equal(pane().querySelector('[aria-label="Knowledge graph"] [aria-pressed="true"]').textContent, "Links only");
  assert.match(text(pane()), /No model, nothing leaves this computer\./);
  assert.match(text(pane()), /Ready, 1,234 nodes\./);
  click(byText('.spane [aria-label="Knowledge graph"] button', "Off"));
  await settle();
  assert.deepEqual(calls.filter((c) => c.path === "/api/vault/graph").at(-1).body, { model: "off" });
  assert.match(text(pane()), /No graph\. Search and links still work\./);
  click(byText(".spane button", "Rebuild"));
  await settle();
  assert.ok(calls.some((c) => c.path === "/api/vault/graph/rebuild"));
});

const reopenGeneral = async () => {
  await goTo("#/settings/models");
  await goTo("#/settings/general");
  await settle(40);
};
const pythonRow = () => pane().querySelector("[data-row='python']");

await test("Docker and Python: running without the image, Get the image builds it", async () => {
  const row = pythonRow();
  assert.equal(text(row.querySelector(".t")), "Python: contained");
  assert.equal(text(row.querySelector(".s")), "Docker 29.1.0 is running, so builds and tests can use it. Get the Python image to run Python in it too.");
  assert.equal(pane().querySelector("[data-row='python-docker']"), null, "the switch waits for the image");
  click(byText("button", "Get the image", row));
  await settle();
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/api/schedules/python/fetch"));
  assert.equal(byText("button", "Building...", pythonRow()).disabled, true);
  assert.equal(text(pythonRow().querySelector(".s")), "Docker 29.1.0 is running. Building the Python image...");
  assert.equal(text(document.querySelector(".toast")), "Building the Python image. It is listed in Privacy.");
});

await test("Docker and Python: ready, with a switch to keep Python contained", async () => {
  python = { ...python, image: true, mode: "docker", fetching: false };
  await reopenGeneral();
  assert.equal(text(pythonRow().querySelector(".t")), "Python: Docker");
  assert.equal(text(pythonRow().querySelector(".s")), "Docker 29.1.0 is running. Python, builds and tests run in it.");
  assert.equal(pythonRow().querySelector("button"), null);
  const switchRow = pane().querySelector("[data-row='python-docker']");
  assert.equal(text(switchRow.querySelector(".t")), "Run Python in Docker");
  const sw = switchRow.querySelector('[role="switch"]');
  assert.equal(sw.getAttribute("aria-checked"), "true");
  routes["GET /api/schedules/python"] = () => python;
  python = { ...python, wanted: false, mode: "contained" };
  click(sw);
  await settle(40);
  assert.deepEqual(patches().at(-1), { pythonDocker: false });
  assert.equal(text(pythonRow().querySelector(".s")), "Docker 29.1.0 is running. Builds and tests use it; Python runs contained.");
});

await test("Docker and Python: installed but not running, and not installed", async () => {
  python = { ...python, docker: false, image: false, version: "", mode: "contained", wanted: true };
  await reopenGeneral();
  assert.equal(text(pythonRow().querySelector(".s")), "Docker is installed but not running. Open Docker Desktop, then Check again.");
  const before = calls.filter((c) => c.path === "/api/schedules/python").length;
  click(byText("button", "Check again", pythonRow()));
  await settle(40);
  assert.equal(calls.filter((c) => c.path === "/api/schedules/python").length, before + 1);
  python = { ...python, installed: false };
  await reopenGeneral();
  assert.equal(text(pythonRow().querySelector(".s")),
    "Docker is not on this computer. Python runs contained, in a folder of its own, and builds and tests are off.");
  const link = byText("a", "Get Docker", pythonRow());
  assert.equal(link.getAttribute("href"), "https://www.docker.com/products/docker-desktop/");
  assert.equal(link.getAttribute("rel"), "noopener noreferrer");
  python = { ...python, installed: true, docker: true, version: "29.1.0", image: true, mode: "docker", wanted: true };
});

await test("a missing Vault folder is pointed out", async () => {
  const store = await import(new URL("../static/js/store.js", import.meta.url).href);
  store.state.boot.vault = { ...store.state.boot.vault, exists: false };
  await goTo("#/settings/models");
  await goTo("#/settings/general");
  assert.match(text(pane().querySelector(".error")), /This folder is missing/);
});

await test("Updates: the version, what is new, and the Update button", async () => {
  updateData = {
    status: "available", behind: 7, checkedAt: NOW, error: null, busy: null, message: null, blocked: null, launcher: true,
    commits: ["Mail: folders nest", "Outlook: odd text arrives", "Updates: one click", "Docs: Windows steps", "Tests: more", "Six"].map((title, i) => ({ sha: `abc000${i}`, title })),
    local: { git: true, branch: "main", short: "5b9f5d5", dateMs: new Date(2026, 10, 27, 12).getTime(), repo: "twrds/ProjectAthena" },
  };
  await goTo("#/settings/models");
  await goTo("#/settings/general");
  await settle(40);
  const group = () => byText(".spane .group h3", "Updates").closest(".group");
  assert.equal(text(group().querySelector(".update-version")), "main · 5b9f5d5 · Nov 27, 2026");
  assert.equal(text(group().querySelector(".update-state")), "7 updates available.");
  assert.deepEqual([...group().querySelectorAll(".update-list li")].map(text),
    ["Mail: folders nest", "Outlook: odd text arrives", "Updates: one click", "Docs: Windows steps", "Tests: more", "and 2 more"]);
  applyAnswer = () => ({ ...updateData, status: "current", behind: 0, commits: [], busy: "restarting", restarting: true });
  click(byText(".spane .group button", "Update"));
  await settle(40);
  assert.ok(calls.some((c) => c.path === "/api/updates/apply" && c.method === "POST"));
  assert.equal(text(group().querySelector(".update-state")), "Restarting with the new version...");
  assert.equal(byText(".spane .group button", "Updating...").disabled, true);
  await goTo("#/settings/models");
});

await test("Updates: hand changes block it, and without the launcher it says to start again", async () => {
  updateData = { ...updateData, status: "available", behind: 1, busy: null, commits: [{ sha: "a", title: "Mail: folders nest" }],
    blocked: "Files here were changed by hand (app.py). Updating would overwrite them." };
  await goTo("#/settings/general");
  await settle(40);
  const group = () => byText(".spane .group h3", "Updates").closest(".group");
  assert.equal(text(group().querySelector(".update-state")), "1 update available.");
  assert.equal(byText(".spane .group button", "Update").disabled, true);
  assert.match(text(group().querySelector(".error")), /changed by hand \(app\.py\)/);
  updateData = { ...updateData, blocked: null, launcher: false };
  applyAnswer = () => ({ ...updateData, status: "current", behind: 0, commits: [], busy: null, restarting: false,
    message: "Updated. Close Project Athena and start it again." });
  await goTo("#/settings/models");
  await goTo("#/settings/general");
  await settle(40);
  click(byText(".spane .group button", "Update"));
  await settle(40);
  assert.equal(text(group().querySelector(".update-message")), "Updated. Close Project Athena and start it again.");
  assert.match(text(group().querySelector(".update-state")), /^Up to date\./);
});

await test("Updates: check now, and the daily check can be turned off", async () => {
  updateData = { ...updateData, status: "unknown", checkedAt: null, message: null };
  await goTo("#/settings/models");
  await goTo("#/settings/general");
  await settle(40);
  const group = () => byText(".spane .group h3", "Updates").closest(".group");
  assert.equal(text(group().querySelector(".update-state")), "Not checked yet.");
  click(byText(".spane .group button", "Check now"));
  await settle(40);
  assert.match(text(group().querySelector(".update-state")), /^Up to date\. Checked today at /);
  assert.match(text(group()), /Asks GitHub once a day, and gets the phone app when a phone updates\. Each is listed in Privacy\./);
  click(group().querySelector('[aria-label="Check for updates"]'));
  await settle();
  assert.deepEqual(patches().at(-1), { updateCheck: false });
});

await test("Updates in a desktop copy that cannot update itself: a link to the new release, no Update button", async () => {
  updateData = { status: "available", behind: 0, commits: [], checkedAt: NOW, error: null, busy: null, message: null, blocked: null,
    launcher: false, packaged: true, local: { git: false },
    release: { version: "0.2.0", url: "https://github.com/twrds/ProjectAthena/releases/tag/v0.2.0" } };
  await goTo("#/settings/models");
  await goTo("#/settings/general");
  await settle(40);
  const group = () => byText(".spane .group h3", "Updates").closest(".group");
  assert.equal(text(group().querySelector(".update-version")), "0.1.0");
  assert.equal(text(group().querySelector(".update-state")), "Version 0.2.0 is available.");
  const link = group().querySelector("a.update-download");
  assert.equal(text(link), "Download the new version");
  assert.equal(link.getAttribute("href"), "https://github.com/twrds/ProjectAthena/releases/tag/v0.2.0");
  assert.equal(link.getAttribute("target"), "_blank");
  assert.equal(byText(".spane .group button", "Update"), null, "nothing installs itself");
  assert.equal(group().querySelector(".update-list"), null);
  updateData = { ...updateData, status: "current", release: null };
  click(byText(".spane .group button", "Check now"));
  await settle(40);
  assert.match(text(group().querySelector(".update-state")), /^Up to date\. Checked today at /);
  assert.equal(group().querySelector("a.update-download"), null);
  updateData = { ...updateData, packaged: false, release: undefined };
  await goTo("#/settings/models");
});

await test("Updates in the desktop app: Update installs the new version in place and shows how far it got", async () => {
  updateData = { status: "available", behind: 0, commits: [], checkedAt: NOW, error: null, busy: null, message: null, blocked: null,
    launcher: false, packaged: true, selfUpdate: true, local: { git: false }, percent: null,
    release: { version: "0.2.0", url: "https://github.com/twrds/ProjectAthena/releases/tag/v0.2.0" } };
  applyAnswer = () => { updateData = { ...updateData, busy: "downloading", percent: 0 }; return { ...updateData, restarting: false }; };
  await goTo("#/settings/models");
  await goTo("#/settings/general");
  await settle(40);
  const group = () => byText(".spane .group h3", "Updates").closest(".group");
  assert.equal(group().querySelector("a.update-download"), null, "no installer to download");
  const button = group().querySelector("button.update-apply");
  assert.equal(text(button), "Update");
  click(button);
  await settle(40);
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/api/updates/apply"));
  assert.equal(text(group().querySelector(".update-state")), "Downloading the new version...");
  assert.equal(group().querySelector("button.update-apply").disabled, true);
  sources[0].emit("updates", { status: "available", busy: "downloading", percent: 46 });
  await settle(40);
  assert.equal(text(group().querySelector(".update-state")), "Downloading the new version: 46%");
  updateData = { ...updateData, busy: "installing", percent: 100 };
  sources[0].emit("updates", { status: "available", busy: "installing", percent: 100 });
  await settle(40);
  assert.equal(text(group().querySelector(".update-state")), "Installing the new version. Project Athena starts again by itself.");
  updateData = { ...updateData, busy: null, percent: null, error: "The update did not install: the signature did not match" };
  sources[0].emit("updates", { status: "available", busy: null });
  await settle(40);
  assert.equal(text(group().querySelector(".error")), "The update did not install: the signature did not match");
  assert.equal(group().querySelector("button.update-apply").disabled, false, "it can be tried again");
  updateData = { ...updateData, packaged: false, selfUpdate: false, release: undefined, error: null, status: "unknown" };
  await goTo("#/settings/models");
});

await test("Calendar: Outlook on this PC lists its calendars and adds one, only where Outlook can be used", async () => {
  await goTo("#/settings/models");
  await goTo("#/settings/calendar");
  await settle(40);
  assert.equal(byText(".spane .group h3", "Outlook on this PC"), null, "hidden without Outlook");
  outlookCalendars = { available: true, reason: "", calendars: [
    { id: "f1", storeId: "s1", store: "morgan.lee@contoso.example", name: "Calendar", path: "Calendar", default: true, added: false },
    { id: "f2", storeId: "s1", store: "morgan.lee@contoso.example", name: "Team holidays", path: "Calendar/Team holidays", default: false, added: false },
  ] };
  calendarAnswer = (body) => {
    const added = { id: "o1", name: "morgan.lee@contoso.example", kind: "outlook", enabled: true, readOnly: false, host: "", url: "", lastSyncAt: NOW, lastError: null };
    calendars = [...calendars, added];
    outlookCalendars.calendars[0].added = true;
    return { calendars: [added], needsLogin: false, sent: body };
  };
  await goTo("#/settings/models");
  await goTo("#/settings/calendar");
  await settle(40);
  const group = () => byText(".spane .group h3", "Outlook on this PC").closest(".group");
  assert.match(text(group()), /Read and changed through Outlook\. Meetings you send go out from Outlook\./);
  assert.deepEqual([...group().querySelectorAll(".srow .t")].map(text), ["Calendar (main)", "Team holidays"]);
  click(group().querySelector('[aria-label="Add Calendar from Outlook"]'));
  await settle(40);
  assert.deepEqual(calls.filter((c) => c.path === "/api/calendar/calendars" && c.method === "POST").at(-1).body,
    { kind: "outlook", storeId: "s1", folderId: "f1" });
  assert.equal(text(document.querySelector(".toast")), "Added morgan.lee@contoso.example.");
  assert.equal(text(group().querySelector(".srow .faint")), "Added");
  assert.match(text(pane()), /morgan\.lee@contoso\.example\s*Outlook on this PC · can edit · updated just now/);
  outlookCalendars = { available: false, reason: "", calendars: [] };
});

done();
