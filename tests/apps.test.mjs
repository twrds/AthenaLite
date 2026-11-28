/** Apps: the gallery and the list beside it, the new-app flow (templates and Describe your own), the frame and its
 *  messages (sandbox, data in, save, list and delete out, checks on every message), page errors, Change this app with
 *  its progress, Stop and Undo, versions, and live updates from other windows. */

import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { baseState, byText, calls, click, done, goTo, settle, sources, startPage, test, text } from "./_env.mjs";

const JS = join(dirname(fileURLToPath(import.meta.url)), "..", "static", "js");
const NOW = Date.now();

const TEMPLATES = [
  { kind: "dashboard", label: "Dashboard", line: "Tiles and charts over your rows or a Vault file" },
  { kind: "tasks", label: "Tasks", line: "A to-do list with due dates" },
  { kind: "notes", label: "Notes", line: "Quick notes, saved as markdown" },
  { kind: "tracker", label: "Tracker", line: "Rows with your own fields and a chart" },
  { kind: "docs", label: "Docs", line: "Documents with markdown pages" },
];
const summary = (id, kind, kindLabel, extra = {}) => ({ id, name: id, kind, kindLabel, description: "", createdAt: NOW, updatedAt: NOW - 60_000, source: "",
  folder: `Apps/${id}`, display: `Vault/Apps/${id}`, working: false, ...extra });
let appList = [summary("Team tasks", "tasks", "Tasks"), summary("Reading list", "custom", "Made with AI", { updatedAt: NOW - 3 * 86_400_000 })];
let versions = [];
const records = { tasks: [{ id: "Call Sam", data: { title: "Call Sam", done: false }, body: "", updatedAt: NOW }] };

const routes = {
  "GET /api/state": () => baseState(),
  "GET /api/egress/summary": () => baseState().egress,
  "GET /api/chat/sessions": () => ({ sessions: [] }),
  "GET /api/chat/models": () => ({ groups: [{ label: "LM Studio", models: [{ model: "qwen3-14b", display: "qwen3-14b", provider: "lmstudio", baseUrl: "http://127.0.0.1:1234/v1", kind: "local" }] }] }),
  "GET /api/apps": () => ({ apps: appList, templates: TEMPLATES, vault: true }),
  "POST /api/apps": (body) => {
    if (body.kind === "custom" && !body.describe) throw { status: 400, kind: "bad-request", message: "Say what the app should do." };
    const app = summary(body.name || "Tasks", body.kind, body.kind === "custom" ? "Made with AI" : "Tasks");
    appList = [app, ...appList];
    return { app };
  },
  "GET /api/apps/Team%20tasks": () => ({ app: { ...appList.find((a) => a.id === "Team tasks"), html: "<main class='app'></main>", versions, job: null } }),
  "GET /api/apps/Tasks": () => ({ app: { ...summary("Tasks", "tasks", "Tasks"), html: "", versions: [], job: null } }),
  "GET /api/apps/Team%20tasks/data": () => ({ app: { id: "Team tasks", name: "Team tasks", kind: "tasks" }, records, source: null }),
  "GET /api/apps/Team%20tasks/records/tasks": () => ({ records: records.tasks }),
  "POST /api/apps/Team%20tasks/records/tasks": (body) => ({ record: { id: body.record.id || "Buy flour", ...body.record, updatedAt: NOW, path: "Apps/Team tasks/tasks/Buy flour.md" } }),
  "POST /api/apps/Team%20tasks/records/tasks/Call%20Sam/rename": (body) => ({ record: { id: body.to || "Call Sam today", data: { title: "Call Sam today" }, updatedAt: NOW } }),
  "DELETE /api/apps/Team%20tasks/records/tasks/Call%20Sam": () => ({ id: "Call Sam", trashed: [".trash/Call Sam.md"], paths: [] }),
  "POST /api/apps/Team%20tasks/change": (body) => ({ job: { id: "j1", app: "Team tasks", kind: "change", request: body.request, status: "working", phase: "waiting", chars: 0,
    startedAt: Date.now(), endedAt: null, error: "", notes: [], model: "qwen3-14b" } }),
  "POST /api/apps/Team%20tasks/job/stop": () => ({ job: { id: "j1", app: "Team tasks", kind: "change", request: "x", status: "stopped", phase: "writing", chars: 10,
    startedAt: NOW, endedAt: NOW, error: "", notes: [], model: "qwen3-14b" } }),
  "DELETE /api/apps/Team%20tasks/job": () => ({ job: null }),
  "POST /api/apps/Team%20tasks/undo": () => { versions = []; return { app: { ...appList.find((a) => a.id === "Team tasks"), html: "", versions: [], job: null } }; },
  "POST /api/apps/Team%20tasks/versions/v1/restore": () => ({ app: { ...appList.find((a) => a.id === "Team tasks"), html: "", versions: [], job: null } }),
  "PATCH /api/apps/Team%20tasks": (body) => ({ app: { ...summary("Team tasks", "tasks", "Tasks"), ...body } }),
  "DELETE /api/apps/Team%20tasks": () => ({ ok: true }),
};

const { document, window } = await startPage({ routes, hash: "#/apps" });
await settle(60);
const A = await import(pathToFileURL(join(JS, "views", "apps.js")).href);
const lastCall = (method, path) => calls.filter((c) => c.method === method && c.path === path).at(-1);
const live = (topic, data) => { sources[0].emit(topic, data); };

await test("#/apps: the home is a card for each app, with name, kind and last changed, and no side list", () => {
  assert.equal(document.title, "Apps · Athena Lite");
  assert.equal(text(document.querySelector(".bar .faint")), "2 apps in Vault/Apps");
  assert.equal(document.querySelector(".bar").hidden, false);
  const cards = [...document.querySelectorAll(".app-gallery .app-card")];
  assert.deepEqual(cards.map((c) => text(c.querySelector(".app-card-name"))), ["Team tasks", "Reading list"]);
  assert.equal(cards[0].getAttribute("href"), "#/apps/Team%20tasks");
  assert.equal(text(cards[0].querySelector(".chip")), "Tasks");
  assert.match(text(cards[0].querySelector(".app-card-meta .faint")), /^Changed today \d/);
  assert.match(text(cards[1].querySelector(".app-card-meta .faint")), /^Changed \w{3}, \w{3} \d+$/);
  assert.equal(text(cards[1].querySelector(".chip")), "Made with AI");
  assert.ok(cards.every((a) => a.querySelector(".app-card-icon svg.i")), "each app has its kind's icon");
  assert.equal(byText(".apps-head a.btn", "New app").getAttribute("href"), "#/apps/new", "New app sits at the top right");
  assert.equal(document.querySelector(".app-gallery a[href='#/apps/new']"), null, "and not as a card at the end");
  assert.equal(document.querySelector(".applist"), null, "no list of apps beside the cards");
});

await test("New app: the five templates and Describe your own, then a name, then the app opens", async () => {
  await goTo("#/apps/new");
  assert.equal(document.querySelector(".apps-head a.icon-btn").getAttribute("href"), "#/apps", "New app has a back arrow to the home");
  assert.equal(document.querySelector(".view.apps-view > .bar").hidden, false);
  const choices = [...document.querySelectorAll(".app-template")];
  assert.deepEqual(choices.map((c) => text(c.querySelector(".app-card-name"))), ["Dashboard", "Tasks", "Notes", "Tracker", "Docs", "Describe your own"]);
  assert.equal(document.querySelector(".app-new-form"), null, "no form before a template is picked");
  click(choices[1]);
  await settle();
  assert.equal(document.querySelector(".app-template[data-kind='tasks']").getAttribute("aria-checked"), "true");
  const name = document.querySelector(".app-new-form input[aria-label='Name']");
  assert.equal(name.value, "Tasks");
  click(byText(".app-new-form button", "Make the app"));
  await settle(40);
  assert.deepEqual(lastCall("POST", "/api/apps").body, { kind: "tasks", name: "Tasks" });
  assert.equal(window.location.hash, "#/apps/Tasks");
});

await test("New app: a dashboard asks for an optional Vault file", async () => {
  await goTo("#/apps/new?dashboard");
  assert.ok(document.querySelector(".app-new-form input[aria-label='Data file']"));
  assert.equal(document.querySelector(".app-new-form textarea"), null);
});

await test("Describe your own: what it should do and a model, and a clear error without words", async () => {
  await goTo("#/apps/new?custom");
  const form = document.querySelector(".app-new-form");
  assert.ok(form.querySelector("textarea[aria-label='What should it do?']"));
  const select = form.querySelector("select[aria-label='Model']");
  assert.ok(select, "a model choice");
  await settle(40);
  assert.deepEqual([...form.querySelectorAll("select[aria-label='Model'] option")].map(text), ["Default model", "qwen3-14b"]);
  click(byText(".app-new-form button", "Make it"));
  await settle(40);
  assert.equal(text(form.querySelector(".error")), "Say what the app should do.");
  form.querySelector("input[aria-label='Name']").value = "Reading list";
  form.querySelector("textarea").value = "Books with a rating";
  const picked = form.querySelector("select[aria-label='Model']");
  picked.value = "0";
  picked.dispatchEvent(new window.Event("change"));
  click(byText(".app-new-form button", "Make it"));
  await settle(40);
  const body = lastCall("POST", "/api/apps").body;
  assert.equal(body.kind, "custom");
  assert.equal(body.describe, "Books with a rating");
  assert.equal(body.model.model, "qwen3-14b");
});

let frame;
const posted = [];
const fromFrame = (data, source = frame.contentWindow) => window.dispatchEvent(new window.MessageEvent("message", { data, source }));

await test("An app opens full size in a sandboxed frame: scripts only, nothing else", async () => {
  await goTo("#/apps/Team%20tasks");
  await settle(40);
  frame = document.querySelector("iframe.app-frame");
  assert.ok(frame);
  assert.equal(frame.getAttribute("sandbox"), "allow-scripts");
  assert.equal(frame.getAttribute("referrerpolicy"), "no-referrer");
  assert.match(frame.getAttribute("src"), /^\/api\/apps\/Team%20tasks\/page\?theme=light&v=\d+$/);
  assert.equal(text(document.querySelector(".app-title")), "Team tasks");
  assert.equal(byText(".app-lede a", "Vault/Apps/Team tasks").getAttribute("href"), "#/vault/Apps/Team%20tasks");
  // The app has the whole width: its own top row, back arrow first, in place of the Apps bar.
  assert.equal(document.querySelector(".view.apps-view > .bar").hidden, true);
  const back = document.querySelector(".app-top > .apps-back");
  assert.ok(back && back === document.querySelector(".app-top").firstElementChild);
  assert.equal(back.getAttribute("href"), "#/apps");
  assert.equal(back.getAttribute("aria-label"), "Back to Apps");
  assert.equal(byText(".app-top button", "Undo").disabled, true, "nothing to undo yet");
  assert.ok(document.querySelector("form.askbar input[aria-label='Change this app']"));
  frame.contentWindow.postMessage = (message) => posted.push(message);
});

await test("When the page is ready it gets the theme and its records", async () => {
  fromFrame({ type: "athena:ready" });
  await settle(40);
  assert.deepEqual(posted[0], { type: "athena:theme", theme: "light" });
  const data = posted.find((m) => m.type === "athena:data");
  assert.deepEqual(data.records, records);
  assert.equal(data.app.name, "Team tasks");
});

await test("athena:save, athena:list and athena:delete reach the app's own records and are answered", async () => {
  posted.length = 0;
  fromFrame({ type: "athena:save", id: "r1", collection: "tasks", record: { data: { title: "Buy flour" }, body: "" } });
  await settle(40);
  const save = lastCall("POST", "/api/apps/Team%20tasks/records/tasks");
  assert.deepEqual(save.body.record, { data: { title: "Buy flour" }, body: "" });
  assert.match(save.body.client, /^w[a-z0-9]+$/);
  assert.deepEqual(posted.at(-1), { type: "athena:reply", id: "r1", ok: true, result: { id: "Buy flour", data: { title: "Buy flour" }, body: "", updatedAt: NOW, path: "Apps/Team tasks/tasks/Buy flour.md" } });
  fromFrame({ type: "athena:list", id: "r2", collection: "tasks" });
  await settle(40);
  assert.deepEqual(posted.at(-1).result, records.tasks);
  fromFrame({ type: "athena:rename", id: "r2b", collection: "tasks", recordId: "Call Sam", to: "" });
  await settle(40);
  assert.deepEqual(lastCall("POST", "/api/apps/Team%20tasks/records/tasks/Call%20Sam/rename").body.to, "");
  assert.equal(posted.at(-1).result.id, "Call Sam today");
  fromFrame({ type: "athena:delete", id: "r3", collection: "tasks", recordId: "Call Sam" });
  await settle(40);
  assert.ok(lastCall("DELETE", "/api/apps/Team%20tasks/records/tasks/Call%20Sam"));
  assert.deepEqual(posted.at(-1), { type: "athena:reply", id: "r3", ok: true, result: { id: "Call Sam" } });
});

await test("Messages with a bad shape are refused before anything is sent, and other windows are not heard", async () => {
  const before = calls.length;
  posted.length = 0;
  fromFrame({ type: "athena:save", id: "r4", collection: "../Other", record: { data: {} } });
  fromFrame({ type: "athena:save", id: "r5", collection: "tasks", record: { data: {}, evil: true } });
  fromFrame({ type: "athena:save", id: "r6", collection: "tasks", record: { data: { big: "x".repeat(260_000) } } });
  fromFrame({ type: "athena:delete", id: "r7", collection: "tasks", recordId: "../../app" });
  fromFrame({ type: "athena:save", id: "r8", collection: "tasks", record: { id: "a/b", data: {} } });
  fromFrame({ type: "athena:rename", id: "r8b", collection: "tasks", recordId: "Call Sam", to: "../x" });
  fromFrame({ type: "athena:fetch", id: "r9", url: "https://evil.example/" });
  fromFrame({ type: "athena:save", id: "r10", collection: "tasks", record: { data: {} } }, window);
  await settle(40);
  assert.equal(calls.length, before, "nothing reached the server");
  assert.deepEqual(posted.map((m) => [m.id, m.ok]), [["r4", false], ["r5", false], ["r6", false], ["r7", false], ["r8", false], ["r8b", false], ["r9", false]]);
  assert.equal(posted[0].error, "A collection name is 1 to 40 letters, digits, - or _.");
  assert.equal(posted[2].error, "That record is too large.");
});

await test("checkMessage: the shapes a page may send", () => {
  assert.equal(A.checkMessage(null).ok, false);
  assert.equal(A.checkMessage({ type: "athena:ready" }).ok, true);
  assert.equal(A.checkMessage({ type: "athena:list", id: "x y", collection: "tasks" }).ok, false);
  assert.equal(A.checkMessage({ type: "athena:save", id: "a", collection: "tasks", record: { data: [] } }).ok, false);
  assert.equal(A.checkMessage({ type: "athena:save", id: "a", collection: "tasks", record: { body: 5 } }).ok, false);
  assert.equal(A.checkMessage({ type: "athena:save", id: "a", collection: "tasks", record: { id: "Plan 2", data: { a: 1 }, body: "x" } }).ok, true);
});

await test("A page that reports an error shows it, with a way to ask for a fix", async () => {
  fromFrame({ type: "athena:error", message: "page script: rows is not defined" });
  await settle();
  assert.equal(text(document.querySelector(".app-errors-text")), "The page reported: page script: rows is not defined");
  click(byText(".app-errors button", "Ask to fix it"));
  assert.equal(document.querySelector(".app-ask-input").value, "Fix this error: page script: rows is not defined");
  document.querySelector(".app-errors button[aria-label='Hide']").click();
  assert.equal(document.querySelector(".app-errors"), null);
});

await test("The theme follows Athena Lite into the frame", async () => {
  posted.length = 0;
  document.documentElement.dataset.theme = "dark";
  await settle();
  assert.deepEqual(posted.at(-1), { type: "athena:theme", theme: "dark" });
  document.documentElement.dataset.theme = "light";
  await settle();
});

await test("Records changed elsewhere are pushed in; this window's own saves are not sent back", async () => {
  const { client } = { client: lastCall("POST", "/api/apps/Team%20tasks/records/tasks").body.client };
  const count = () => calls.filter((c) => c.path === "/api/apps/Team%20tasks/data").length;
  const before = count();
  live("apps", { app: "Team tasks", change: "records", client });
  await settle(300);
  assert.equal(count(), before, "its own save");
  live("apps", { app: "Team tasks", change: "records", client: "" });
  await settle(320);
  assert.equal(count(), before + 1, "a save from chat");
  live("apps", { app: "Another app", change: "records", client: "" });
  await settle(320);
  assert.equal(count(), before + 1);
});

await test("Change this app: the request goes to the model, progress shows, Stop works", async () => {
  const input = document.querySelector(".app-ask-input");
  input.value = "add a chart of tasks per week";
  document.querySelector("form.askbar").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(40);
  const asked = lastCall("POST", "/api/apps/Team%20tasks/change").body;
  assert.equal(asked.request, "add a chart of tasks per week");
  assert.equal(asked.model.model, "qwen3-14b", "the model picked for the last app is remembered");
  assert.equal(input.value, "");
  assert.equal(input.disabled, true);
  assert.match(text(document.querySelector(".app-status-line")), /^Waiting for qwen3-14b, 0:0\d$/);
  live("apps", { app: "Team tasks", job: { id: "j1", app: "Team tasks", kind: "change", request: "add a chart", status: "working", phase: "thinking", chars: 0, thought: 5400,
    startedAt: Date.now() - 5_000, endedAt: null, error: "", notes: [], model: "qwen3-14b" } });
  await settle();
  assert.match(text(document.querySelector(".app-status-line")), /^qwen3-14b is thinking \(5,400 characters\), 0:0\d$/);
  live("apps", { app: "Team tasks", job: { id: "j1", app: "Team tasks", kind: "change", request: "add a chart", status: "working", phase: "writing", chars: 1200,
    startedAt: Date.now() - 65_000, endedAt: null, error: "", notes: [], model: "qwen3-14b" } });
  await settle();
  assert.match(text(document.querySelector(".app-status-line")), /^Writing the page, 1,200 characters, 1:0\d$/);
  click(byText(".app-status button", "Stop"));
  await settle(40);
  assert.ok(lastCall("POST", "/api/apps/Team%20tasks/job/stop"));
  assert.equal(text(document.querySelector(".app-status-line")), "Stopped. The page is as it was.");
  assert.equal(input.disabled, false);
  click(document.querySelector(".app-status button[aria-label='Close']"));
  await settle(40);
  assert.equal(document.querySelector(".app-status").childElementCount, 0);
});

await test("A finished change reloads the page and offers Undo, which puts the old page back", async () => {
  const src = frame.getAttribute("src");
  versions = [{ id: "v1", at: NOW, note: "Before: add a chart" }];
  live("apps", { app: "Team tasks", job: { id: "j2", app: "Team tasks", kind: "change", request: "add a chart", status: "working", phase: "writing", chars: 90,
    startedAt: NOW, endedAt: null, error: "", notes: [], model: "qwen3-14b" } });
  await settle();
  await new Promise((resolve) => setTimeout(resolve, 5));
  live("apps", { app: "Team tasks", job: { id: "j2", app: "Team tasks", kind: "change", request: "add a chart", status: "done", phase: "done", chars: 90,
    startedAt: NOW, endedAt: NOW + 61_000, error: "", notes: ["Took out a network call."], model: "qwen3-14b" } });
  await settle(60);
  assert.notEqual(frame.getAttribute("src"), src, "the frame loaded the new page");
  assert.equal(text(document.querySelector(".app-status-line")), "Changed in 1:01.");
  assert.equal(text(document.querySelector(".app-status .faint")), "Took out a network call.");
  const undoTop = byText(".app-top button", "Undo");
  assert.equal(undoTop.disabled, false);
  assert.equal(undoTop.getAttribute("title"), "Before: add a chart");
  click(byText(".app-status button", "Undo"));
  await settle(40);
  assert.ok(lastCall("POST", "/api/apps/Team%20tasks/undo"));
  assert.equal(byText(".app-top button", "Undo").disabled, true);
});

await test("A failed change says why and offers Try again", async () => {
  live("apps", { app: "Team tasks", job: { id: "j3", app: "Team tasks", kind: "change", request: "make it purple", status: "failed", phase: "writing", chars: 0,
    startedAt: NOW, endedAt: NOW, error: "The page does not use the app kit, so it was not saved. Try again.", notes: [], model: "qwen3-14b" } });
  await settle();
  assert.equal(document.querySelector(".app-status").dataset.status, "failed");
  assert.equal(text(document.querySelector(".app-status-line")), "The page does not use the app kit, so it was not saved. Try again.");
  click(byText(".app-status button", "Try again"));
  await settle(40);
  assert.equal(lastCall("POST", "/api/apps/Team%20tasks/change").body.request, "make it purple");
});

await test("Versions lists earlier pages and restores one; More has rename and a careful delete", async () => {
  versions = [{ id: "v1", at: NOW, note: "Before: add a chart" }];
  await goTo("#/apps");
  await goTo("#/apps/Team%20tasks");
  await settle(40);
  click(byText(".app-top button", "Versions"));
  await settle();
  const item = byText(".app-versions .menu-item", "Before: add a chart");
  assert.ok(item);
  click(item);
  await settle(40);
  assert.ok(lastCall("POST", "/api/apps/Team%20tasks/versions/v1/restore"));
  click(document.querySelector(".app-top button[aria-label='More']"));
  await settle();
  assert.deepEqual([...document.querySelectorAll(".app-menu .menu-item")].map(text), ["Rename", "Reload the page", "Delete app"]);
  click(byText(".app-menu .menu-item", "Delete app"));
  await settle();
  assert.equal(text(document.querySelector(".app-menu .menu-note")), "Move Team tasks and its records to the Vault's trash?");
  click(byText(".app-menu button", "Delete"));
  await settle(40);
  assert.ok(lastCall("DELETE", "/api/apps/Team%20tasks"));
  assert.equal(window.location.hash, "#/apps");
});

await test("With no apps the gallery offers the templates, and without a Vault it says where to choose one", async () => {
  appList = [];
  live("apps", { app: "x", change: "deleted" });
  await settle(400);
  assert.equal(text(document.querySelector(".apps-head .title")), "Make your first app");
  assert.equal(document.querySelectorAll(".app-template").length, 6);
  routes["GET /api/apps"] = () => ({ apps: [], templates: TEMPLATES, vault: false });
  await goTo("#/chat");
  await goTo("#/apps");
  await settle(40);
  assert.match(text(document.querySelector(".apps-main .empty")), /Choose one first/);
});

await test("the Notes template's list line drops task boxes whole, with no lone x", async () => {
  const { readFile } = await import("node:fs/promises");
  const page = await readFile(join(dirname(fileURLToPath(import.meta.url)), "..", "src", "appkit", "templates", "notes.html"), "utf8");
  const preview = new Function(`${page.match(/function preview\(note\) \{[\s\S]*?\n\}/)[0]}; return preview;`)();
  assert.equal(preview({ body: "- [x] Pick a venue\n- [ ] Send the press note" }), "Pick a venue Send the press note");
  assert.equal(preview({ body: "- \\[x\\] Escaped box\n- [/] Half done" }), "Escaped box Half done");
  assert.equal(preview({ body: "## Ideas\n\nA [[Harbor launch]] party" }), "Ideas A Harbor launch party");
});

done();
