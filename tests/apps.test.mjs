/** Apps: the gallery, the new-app flow (templates, and Describe your own, which opens the app with its chat), the frame
 *  and its messages (sandbox, data and data files in, save, list and delete out, checks on every message), the chat
 *  docked beside the app (its latest chat, New chat, Open in Chat, Close), page errors and Fix with the chat, changes
 *  the chat made, versions, and live updates from other windows. */

import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { baseState, byText, calls, click, done, goTo, settle, sources, startPage, test, text } from "./_env.mjs";

const JS = join(dirname(fileURLToPath(import.meta.url)), "..", "static", "js");
const NOW = Date.now();

const TEMPLATES = [
  { kind: "dashboard", label: "Dashboard", line: "Tiles and charts over your rows or a Vault file" },
  { kind: "tasks", label: "Tasks", line: "A to-do list with due dates" },
  { kind: "tracker", label: "Tracker", line: "Rows with your own fields and a chart" },
  { kind: "docs", label: "Docs", line: "Documents with markdown pages" },
];
const summary = (id, kind, kindLabel, extra = {}) => ({ id, name: id, kind, kindLabel, description: "", createdAt: NOW, updatedAt: NOW - 60_000, source: "",
  folder: `Apps/${id}`, display: `Vault/Apps/${id}`, ...extra });
let appList = [summary("Team tasks", "tasks", "Tasks", { fitsPhone: true }), summary("Reading list", "custom", "Made with AI", { updatedAt: NOW - 3 * 86_400_000, fitsPhone: false })];
let versions = [];
let appChats = [{ id: "c-app", title: "Weekly view", createdAt: NOW, updatedAt: NOW, model: null, folders: [], running: false, memory: true, app: "Team tasks" }];
const dataFiles = { weekly: { name: "weekly", path: "Apps/Team tasks/_data/weekly.json", columns: ["week", "done"], rows: [{ week: "W48", done: 4 }], total: 1 } };
const records = { tasks: [{ id: "Call Sam", data: { title: "Call Sam", done: false }, body: "", updatedAt: NOW }] };

const routes = {
  "GET /api/state": () => baseState(),
  "GET /api/egress/summary": () => baseState().egress,
  "GET /api/chat/sessions": (_, url) => ({ sessions: url.searchParams.get("app") === "Team tasks" ? appChats : [] }),
  "GET /api/chat/sessions/c-app": () => ({ session: appChats[0], messages: [
    { id: "u1", role: "user", text: "Add a weekly chart", at: NOW },
    { id: "a1", role: "assistant", text: "Added a weekly chart.", steps: [{ id: "s1", label: "Changed the page of Team tasks: 2 edits", status: "done", tool: "app_page_edit" }],
      files: [], sources: [], notices: [], error: null, at: NOW, memory: { used: [], saved: [] },
      apps: [{ app: "Team tasks", name: "Team tasks", change: "page", key: "u1", changes: ["page"] }] }] }),
  "POST /api/chat/sessions": (body) => ({ session: { id: "c-new", title: "New chat", createdAt: NOW, updatedAt: NOW, model: body.model ?? null, folders: [], running: false,
    memory: true, app: body.app ?? null } }),
  "POST /api/chat/sessions/c-new/messages": () => ({ sse: [{ type: "start", sessionId: "c-new", messageId: "u9", title: "Books with a rating",
    userMessage: { id: "u9", role: "user", text: "Books with a rating", attachments: [], references: [], at: NOW } }, { type: "text", text: "On it." }, { type: "done", messageId: "a9" }] }),
  "POST /api/apps/Team%20tasks/errors": (body) => ({ errors: body.errors }),
  "POST /api/apps/Reading%20list/errors": (body) => ({ errors: body.errors }),
  "POST /api/apps/Team%20tasks/undo-change": () => ({ app: { ...appList.find((a) => a.id === "Team tasks"), html: "", versions: [] } }),
  "GET /api/chat/models": () => ({ groups: [{ label: "LM Studio", models: [{ model: "qwen3-14b", display: "qwen3-14b", provider: "lmstudio", baseUrl: "http://127.0.0.1:1234/v1", kind: "local" }] }] }),
  "GET /api/apps": () => ({ apps: appList, templates: TEMPLATES, vault: true }),
  "POST /api/apps": (body) => {
    if (body.kind === "custom" && !body.describe) throw { status: 400, kind: "bad-request", message: "Say what the app should do." };
    const app = summary(body.name || "Tasks", body.kind, body.kind === "custom" ? "Made with AI" : "Tasks", { description: body.describe ?? "" });
    appList = [app, ...appList];
    return { app };
  },
  "GET /api/apps/Team%20tasks": () => ({ app: { ...appList.find((a) => a.id === "Team tasks"), html: "<main class='app'></main>", versions,
    dataFiles: [{ name: "weekly", file: "weekly.json", path: "Apps/Team tasks/_data/weekly.json", bytes: 40 }], errors: [] } }),
  "GET /api/apps/Tasks": () => ({ app: { ...summary("Tasks", "tasks", "Tasks"), html: "", versions: [], dataFiles: [], errors: [] } }),
  "GET /api/apps/Reading%20list": () => ({ app: { ...appList.find((a) => a.id === "Reading list"), html: "", versions: [], dataFiles: [], errors: [] } }),
  "GET /api/apps/Team%20tasks/data": () => ({ app: { id: "Team tasks", name: "Team tasks", kind: "tasks" }, records, data: dataFiles, source: null }),
  "GET /api/apps/Team%20tasks/records/tasks": () => ({ records: records.tasks }),
  "POST /api/apps/Team%20tasks/records/tasks": (body) => ({ record: { id: body.record.id || "Buy flour", ...body.record, updatedAt: NOW, path: "Apps/Team tasks/tasks/Buy flour.md" } }),
  "POST /api/apps/Team%20tasks/records/tasks/Call%20Sam/rename": (body) => ({ record: { id: body.to || "Call Sam today", data: { title: "Call Sam today" }, updatedAt: NOW } }),
  "DELETE /api/apps/Team%20tasks/records/tasks/Call%20Sam": () => ({ id: "Call Sam", trashed: [".trash/Call Sam.md"], paths: [] }),
  "POST /api/apps/Team%20tasks/undo": () => { versions = []; return { app: { ...appList.find((a) => a.id === "Team tasks"), html: "", versions: [] } }; },
  "POST /api/apps/Team%20tasks/versions/v1/restore": () => ({ app: { ...appList.find((a) => a.id === "Team tasks"), html: "", versions: [] } }),
  "PATCH /api/apps/Team%20tasks": (body) => ({ app: { ...summary("Team tasks", "tasks", "Tasks"), ...body } }),
  "DELETE /api/apps/Team%20tasks": () => ({ ok: true }),
};

const { document, window } = await startPage({ routes, hash: "#/apps" });
await settle(60);
const A = await import(pathToFileURL(join(JS, "views", "apps.js")).href);
const lastCall = (method, path) => calls.filter((c) => c.method === method && c.path === path).at(-1);
const live = (topic, data) => { sources[0].emit(topic, data); };

await test("#/apps: the home is a card for each app, with name, kind and last changed, and no side list", () => {
  assert.equal(document.title, "Apps · Project Athena");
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

await test("an app whose page works on a phone says so on its card", () => {
  const cards = [...document.querySelectorAll(".app-gallery .app-card")];
  const fits = cards[0].querySelector(".app-fits");
  assert.equal(text(fits), "Fits a phone");
  assert.equal(fits.getAttribute("title"), "This page works on a phone too");
  assert.equal(cards[1].querySelector(".app-fits"), null);
});

await test("New app: the four templates and Describe your own (Notes has its own area), then a name, then the app opens", async () => {
  await goTo("#/apps/new");
  assert.equal(document.querySelector(".apps-head a.icon-btn").getAttribute("href"), "#/apps", "New app has a back arrow to the home");
  assert.equal(document.querySelector(".view.apps-view > .bar").hidden, false);
  const choices = [...document.querySelectorAll(".app-template")];
  assert.deepEqual(choices.map((c) => text(c.querySelector(".app-card-name"))), ["Dashboard", "Tasks", "Tracker", "Docs", "Describe your own"]);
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

await test("Describe your own: what it should do and a model, then the app opens with its chat and the description sent", async () => {
  await goTo("#/apps/new?custom");
  const form = document.querySelector(".app-new-form");
  assert.ok(form.querySelector("textarea[aria-label='What should it do?']"));
  const pill = form.querySelector(".app-new-model .model-pill");
  assert.match(text(pill), /^Default model/);
  click(byText(".app-new-form button", "Make it"));
  await settle(40);
  assert.equal(text(form.querySelector(".error")), "Say what the app should do.");
  click(pill);
  await settle(40);
  const provider = byText(".app-new-model .mm-provider", "LM Studio");
  assert.ok(provider, "the model menu lists providers");
  click(provider);
  await settle();
  click(byText(".app-new-model .mm-row", "qwen3-14b"));
  await settle();
  assert.equal(text(pill), "qwen3-14b");
  form.querySelector("input[aria-label='Name']").value = "Reading list";
  form.querySelector("textarea").value = "Books with a rating";
  click(byText(".app-new-form button", "Make it"));
  await settle(80);
  const body = lastCall("POST", "/api/apps").body;
  assert.deepEqual(body, { kind: "custom", name: "Reading list", describe: "Books with a rating" });
  assert.equal(window.location.hash, "#/apps/Reading%20list");
  await settle(80);
  const made = lastCall("POST", "/api/chat/sessions").body;
  assert.equal(made.app, "Reading list", "the chat belongs to the new app");
  assert.equal(made.model.model, "qwen3-14b", "on the model picked");
  assert.equal(lastCall("POST", "/api/chat/sessions/c-new/messages").body.text, "Books with a rating", "the description is the first message");
  assert.ok(document.querySelector(".app-body.with-chat .app-chat .chat.docked"));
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
  assert.equal(document.querySelector("form.askbar"), null, "no one-line bar: the chat is beside the app");
  frame.contentWindow.postMessage = (message) => posted.push(message);
});

await test("When the page is ready it gets the theme and its records", async () => {
  fromFrame({ type: "athena:ready" });
  await settle(40);
  assert.deepEqual(posted[0], { type: "athena:theme", theme: "light" });
  const data = posted.find((m) => m.type === "athena:data");
  assert.deepEqual(data.records, records);
  assert.deepEqual(data.data, dataFiles, "data files go in too");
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

await test("The theme follows Project Athena into the frame", async () => {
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

await test("The app's latest chat is docked beside it, with what it knows and what it changed", async () => {
  const panel = document.querySelector(".app-body.with-chat > .app-chat");
  assert.ok(panel, "the chat is open beside the app");
  assert.equal(calls.filter((c) => c.path === "/api/chat/sessions" && c.query === "?app=Team+tasks" || c.query === "?app=Team%20tasks").length > 0, true);
  assert.equal(text(panel.querySelector(".app-chat-title")), "Weekly view");
  assert.deepEqual([...panel.querySelectorAll(".app-chat-ctx .chip")].map(text), ["This app", "1 data file"]);
  assert.equal(text(panel.querySelector(".msg-user .bubble")), "Add a weekly chart");
  assert.equal(panel.querySelector(".bar"), null, "no top bar in the panel");
  const line = panel.querySelector(".ai .change-line");
  assert.equal(text(line.querySelector("span:not(.sp)")), "Changed the page of Team tasks");
  assert.equal(line.querySelector("a.linkbtn"), null, "no Open app beside the app itself");
  click(byText(".app-chat .change-line button", "Undo this change"));
  await settle(40);
  assert.deepEqual(lastCall("POST", "/api/apps/Team%20tasks/undo-change").body, { key: "u1" });
  assert.equal(text(panel.querySelector(".change-line span:not(.sp)")), "Changed the page of Team tasks. Undone.");
  assert.equal(byText(".app-top button", "Chat").getAttribute("aria-pressed"), "true");
});

await test("A page error shows as a chip, and Fix with the chat sends it to the chat", async () => {
  fromFrame({ type: "athena:error", message: "page script: rows is not defined" });
  await settle(40);
  assert.deepEqual(lastCall("POST", "/api/apps/Team%20tasks/errors").body.errors.map((e) => e.message), ["page script: rows is not defined"],
    "the chat is told what the page reported");
  const chip = document.querySelector(".app-chat-ctx .chip.warn");
  assert.equal(text(chip.querySelector("span")), "1 page error");
  const sent = calls.length;
  routes["POST /api/chat/sessions/c-app/messages"] = () => ({ sse: [{ type: "text", text: "Fixed." }, { type: "done", messageId: "a2" }] });
  click(byText(".app-chat-ctx button", "Fix with the chat"));
  await settle(60);
  assert.ok(calls.length > sent);
  assert.equal(lastCall("POST", "/api/chat/sessions/c-app/messages").body.text, "The page reported this error: page script: rows is not defined\nFind out why and fix it.");
});

await test("A change the chat made reloads the page, and a new data file is pushed in", async () => {
  const src = frame.getAttribute("src");
  await new Promise((resolve) => setTimeout(resolve, 5));
  live("apps", { app: "Team tasks", change: "page", client: "" });
  await settle(80);
  assert.notEqual(frame.getAttribute("src"), src, "the frame loaded the new page");
  assert.deepEqual(lastCall("POST", "/api/apps/Team%20tasks/errors").body.errors, [], "a new page starts without errors");
  const pushes = () => calls.filter((c) => c.path === "/api/apps/Team%20tasks/data").length;
  const before = pushes();
  live("apps", { app: "Team tasks", change: "data", client: "" });
  await settle(80);
  assert.equal(pushes(), before + 1);
});

await test("New chat, Open in Chat and Close", async () => {
  click(document.querySelector(".app-chat-head button[aria-label='New chat about this app']"));
  await settle(60);
  const panel = document.querySelector(".app-chat");
  assert.equal(text(panel.querySelector(".app-chat-title")), "New chat");
  assert.equal(text(panel.querySelector(".app-chat-empty h4")), "Team tasks");
  assert.ok(byText(".app-chat-idea", "Add a chart from weekly"), "ideas that fit this app");
  click(document.querySelector(".app-chat-head button[aria-label='Close the chat']"));
  await settle(40);
  assert.equal(document.querySelector(".app-body.with-chat"), null);
  assert.equal(byText(".app-top button", "Chat").getAttribute("aria-pressed"), "false");
  assert.equal(window.localStorage.getItem("athena-lite-app-chat-closed"), JSON.stringify(["team tasks"]), "closed is remembered for this app");
  click(byText(".app-top button", "Chat"));
  await settle(60);
  assert.ok(document.querySelector(".app-body.with-chat"));
  assert.equal(text(document.querySelector(".app-chat-title")), "Weekly view", "it opens on the app's latest chat");
  click(document.querySelector(".app-chat-head button[aria-label='Open in Chat']"));
  await settle(60);
  assert.equal(window.location.hash, "#/chat/c-app");
  await goTo("#/apps/Team%20tasks");
  await settle(60);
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
  assert.equal(document.querySelectorAll(".app-template").length, 5);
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
