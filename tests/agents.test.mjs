/** Agents: the library (Needs you is on Home, see home.test.mjs), New agent, the editor, and a run shown live with its OK card. */

import assert from "node:assert/strict";
import { baseState, byText, calls, click, done, goTo, settle, sources, startPage, test, text } from "./_env.mjs";

const NOW = Date.now();

function agentOf(fields) {
  return {
    description: "", instructions: "", model: null, abilities: { vault_read: true }, mode: "auto", folders: [],
    output: { kind: "none", folder: "", to: [] }, starred: false, enabled: true, template: "", createdAt: NOW, updatedAt: NOW,
    lastRunAt: null, running: false, uses: ["Reads notes and files in the Vault"], results: "Shown in the run", ...fields,
  };
}

let agents = [
  agentOf({ id: "a1", name: "Weekly summary", description: "Sums up the project notes.", starred: true, running: true,
    output: { kind: "note", folder: "", to: [] }, results: "A note in Vault/Agents/Weekly summary" }),
  agentOf({ id: "a2", name: "Inbox helper", description: "Reads new mail.", enabled: false,
    abilities: { mail: true }, uses: ["Reads your mail and writes drafts"] }),
];
let needs = [
  { kind: "ok", runId: "r9", agentId: "a1", agentName: "Weekly summary", task: "Sum up the week", title: "Change files outside your Vault?",
    detail: "~/Elsewhere/x.md", at: NOW },
  { kind: "interrupted", runId: "r8", agentId: "a2", agentName: "Inbox helper", task: "Digest", title: "Stopped when Project Athena closed",
    detail: "Digest", at: NOW },
];
const runs = {
  a1: [
    { id: "r1", agentId: "a1", agentName: "Weekly summary", sessionId: "s1", task: "Last week", status: "done", createdAt: NOW - 120_000, endedAt: NOW - 60_000,
      error: "", pending: null, result: { files: [], note: { rel: "Agents/Weekly summary/2026-11-20 Last week.md", display: "Vault/Agents/Weekly summary/2026-11-20 Last week.md" } } },
    { id: "r2", agentId: "a1", agentName: "Weekly summary", sessionId: "s2", task: "Broken one", status: "failed", createdAt: NOW - 300_000, endedAt: NOW - 290_000,
      error: "Choose a model first, in Settings, Models.", pending: null, result: { files: [] } },
  ],
  a2: [],
};
const ABILITIES = [
  { key: "vault_read", label: "Read the Vault", words: "Reads notes and files in the Vault", needs: [], service: "" },
  { key: "vault_write", label: "Write in the Vault", words: "Writes and edits notes and files in the Vault", needs: ["vault_read"], service: "" },
  { key: "folders", label: "Work in its folders", words: "Reads and writes in its folders", needs: [], service: "" },
  { key: "web", label: "Search the web", words: "Searches the web, reads pages and downloads files", needs: ["download"], service: "" },
  { key: "download", label: "Download files", words: "Downloads files from links into the Vault, such as a link a connection gives it", needs: [], service: "" },
  { key: "mail", label: "Read mail and write drafts", words: "Reads your mail and writes drafts", needs: [], service: "mail" },
  { key: "mail_send", label: "Send mail", words: "Sends mail, always after your OK", needs: ["mail"], service: "mail" },
  { key: "skills", label: "Use skills", words: "Follows the skills you turned on", needs: [], service: "skills" },
  { key: "connections", label: "Use connections", words: "Uses the connections you pick for it", needs: [], service: "connections" },
  { key: "docker", label: "Run code in Docker", words: "Builds and tests code in a container, on a folder it works in", needs: [], service: "docker" },
];
let dockerUp = false;
let skillList = [];
const CONNECTIONS = [
  { id: "k1", name: "Tracker", kindLabel: "MCP link", enabled: true, toolCount: 6 },
  { id: "k2", name: "Weather", kindLabel: "API", enabled: false, toolCount: 1 },
];
const TEMPLATES = [
  { slug: "weekly-summary", name: "Weekly summary", description: "Sums up the Vault notes you name.", ready: true, setup: "" },
  { slug: "inbox-digest", name: "Inbox digest", description: "Reads new mail.", ready: false, setup: "Add a mail account in Settings, Mail." },
];

let runDetail = null;
let runStream = null;

function gate() {
  let open;
  const promise = new Promise((resolve) => { open = resolve; });
  return { promise, open };
}

async function* scripted(events, holdAt = -1, held = null) {
  for (let i = 0; i < events.length; i++) {
    if (i === holdAt) await held.promise;
    yield events[i];
  }
}

const routes = {
  "GET /api/state": () => baseState(),
  "GET /api/egress/summary": () => baseState().egress,
  "GET /api/chat/sessions": () => ({ sessions: [] }),
  "GET /api/agents": () => ({ agents, needs, templates: TEMPLATES, abilities: ABILITIES, services: { vault: true, mail: false, calendar: false, skills: skillList.length > 0, connections: true, docker: dockerUp },
    skills: skillList, connections: CONNECTIONS }),
  "GET /api/agents/a1": () => ({ agent: agents.find((a) => a.id === "a1"), runs: runs.a1 }),
  "GET /api/agents/a2": () => ({ agent: agents.find((a) => a.id === "a2"), runs: runs.a2 }),
  "GET /api/agents/a3": () => ({ agent: agents.find((a) => a.id === "a3"), runs: [] }),
  "GET /api/agents/a5": () => ({ agent: agents.find((a) => a.id === "a5"), runs: [] }),
  "PATCH /api/agents/a1": (body) => {
    agents = agents.map((a) => (a.id === "a1" ? { ...a, ...body } : a));
    return { agent: agents.find((a) => a.id === "a1") };
  },
  "PATCH /api/agents/a3": (body) => {
    agents = agents.map((a) => (a.id === "a3" ? { ...a, ...body } : a));
    return { agent: agents.find((a) => a.id === "a3") };
  },
  "POST /api/agents": (body) => {
    if (body.fromSkill) {
      const made = agentOf({ id: "a5", name: "Contract review", abilities: { skills: true, vault_read: true } });
      agents = [...agents, made];
      return { agent: made };
    }
    const made = agentOf({ id: "a3", name: body.template ? "Weekly summary 2" : "New agent" });
    agents = [...agents, made];
    return { agent: made };
  },
  "POST /api/agents/runs/r9/answer": () => ({ ok: true }),
  "POST /api/agents/runs/r8/again": () => ({ run: { id: "r10", agentId: "a2" } }),
  "GET /api/agents/runs/r10": () => ({ run: { ...runs.a1[0], id: "r10", agentId: "a2", agentName: "Inbox helper", task: "Digest" }, messages: [], live: false }),
  "POST /api/agents/a1/run": () => ({ run: { id: "r5", agentId: "a1", agentName: "Weekly summary", sessionId: "s5", task: "Sum up this week", status: "working",
    createdAt: NOW, endedAt: null, error: "", pending: null, result: {} } }),
  "GET /api/agents/runs/r5": () => runDetail,
  "GET /api/agents/runs/r5/events": () => ({ sse: runStream }),
  "POST /api/agents/runs/r5/answer": () => ({ ok: true }),
  "POST /api/agents/runs/r5/stop": () => ({ run: runDetail.run }),
  "GET /api/chat/models": () => ({ groups: [
    { label: "Ollama", kind: "local", models: [{ kind: "local", provider: "ollama", baseUrl: "http://127.0.0.1:11434", label: "Ollama", model: "llama3:8b" }] },
  ], default: baseState().model }),
};

const { document } = await startPage({ routes, hash: "#/agents/library" });
await settle(60);

await test("the library lists agents, selects the first and says what is working", () => {
  assert.equal(text(document.querySelector(".bar h1")), "Agents");
  assert.equal(text(document.querySelector(".ag-lede")), "1 working now. 1 needs you.");
  const items = [...document.querySelectorAll(".ag-list .ag-item")];
  assert.deepEqual(items.map((i) => text(i.querySelector(".ag-item-name"))), ["Weekly summary", "Inbox helper"]);
  assert.ok(items[0].querySelector("[aria-label='Starred']"));
  assert.ok(items[0].querySelector("[aria-label='Running now']"));
  assert.equal(text(items[1].querySelector(".chip")), "Off");
  assert.equal(window.location.hash, "#/agents/a1");
  assert.equal(items[0].getAttribute("aria-current"), "page");
  assert.equal(document.title, "Agents · Project Athena");
});

await test("the selected agent shows what it can use and its recent runs", () => {
  const detail = document.querySelector(".ag-detail");
  assert.equal(text(detail.querySelector("h2")), "Weekly summary");
  assert.equal(text(detail.querySelector(".lede")), "Sums up the project notes.");
  const facts = Object.fromEntries([...detail.querySelectorAll(".ag-fact")].map((f) => [text(f.querySelector("dt")), text(f.querySelector("dd"))]));
  assert.equal(facts["Can use"], "Reads notes and files in the Vault");
  assert.equal(facts.Permission, "Auto. Works without asking, except for important steps.");
  assert.equal(facts.Model, "The default model");
  assert.equal(facts.Results, "A note in Vault/Agents/Weekly summary");
  const rows = [...detail.querySelectorAll(".ag-run")];
  assert.equal(rows.length, 2);
  assert.equal(text(rows[0].querySelector(".ag-status")), "Done");
  assert.equal(text(rows[0].querySelector(".ag-run-task")), "Last week");
  assert.match(text(rows[0].querySelector(".ag-run-when")), /\d{1,2}:\d{2}.* · 1 min$/);
  assert.equal(rows[0].querySelector(".ag-run-task").getAttribute("href"), "#/agents/a1/run/r1");
  assert.equal(byText("a", "Open the note", rows[0]).getAttribute("href"), "#/vault/Agents/Weekly%20summary/2026-11-20%20Last%20week.md");
  assert.equal(text(rows[1].querySelector(".ag-status")), "Failed");
  assert.equal(byText(".ag-acts a", "Edit").getAttribute("href"), "#/agents/a1/edit");
});

await test("Needs you is on Home, not in the library", async () => {
  assert.equal(document.querySelector(".ag-needs"), null);
  assert.equal(document.querySelector(".ag-kind-btn[aria-current='page']").getAttribute("href"), "#/agents/library");
  needs = [];
});

await test("search narrows the list", async () => {
  const input = document.querySelector(".ag-search");
  input.value = "inbox";
  input.dispatchEvent(new window.Event("input"));
  assert.deepEqual([...document.querySelectorAll(".ag-item-name")].map(text), ["Inbox helper"]);
  input.value = "nothing like it";
  input.dispatchEvent(new window.Event("input"));
  assert.equal(text(document.querySelector(".ag-none")), "Nothing matches that search.");
  input.value = "";
  input.dispatchEvent(new window.Event("input"));
});

await test("More stars, turns off and exports", async () => {
  click(document.querySelector("[aria-label='More for Weekly summary']"));
  const menu = document.querySelector(".ag-acts .menu");
  assert.deepEqual([...menu.querySelectorAll(".menu-item")].map(text), ["Remove star", "Duplicate", "Turn off", "Export", "Delete"]);
  assert.equal(byText(".menu-item", "Export", menu).getAttribute("href"), "/api/agents/a1/export");
  click(byText(".menu-item", "Turn off", menu));
  await settle(60);
  assert.deepEqual(calls.filter((c) => c.method === "PATCH" && c.path === "/api/agents/a1").at(-1).body, { enabled: false });
  const run = byText(".ag-acts button", "Run");
  assert.equal(run.disabled, true);
  assert.equal(run.getAttribute("title"), "Turn it on to run it");
  agents = agents.map((a) => (a.id === "a1" ? { ...a, enabled: true } : a));
  sources[0].emit("agents", { count: 1 });
  await settle(300);
  assert.equal(byText(".ag-acts button", "Run").disabled, false);
});

let runHeld = null;

await test("Run asks what to work on and opens the run, which streams live", async () => {
  const held = gate();
  runHeld = held;
  runDetail = { run: { id: "r5", agentId: "a1", agentName: "Weekly summary", sessionId: "s5", task: "Sum up this week", status: "working", createdAt: NOW,
    endedAt: null, error: "", pending: null, result: {} }, messages: [], live: true };
  runStream = scripted([
    { type: "start", sessionId: "s5", messageId: "u1", userMessage: { id: "u1", role: "user", text: "Sum up this week", at: NOW } },
    { type: "step", id: "a", label: "Reading plan.md", status: "running" },
    { type: "step", id: "a", label: "Read plan.md", status: "done" },
    { type: "step", id: "h", label: "Helper: Read the week's notes", status: "running", tool: "helper" },
    { type: "step", id: "h1", label: "Read Monday.md", status: "done", tool: "read_file", parent: "h" },
    { type: "step", id: "h", label: "Helper: Read the week's notes", status: "done", tool: "helper", count: 1 },
    { type: "text", text: "Working on the **summary**." },
    { type: "confirm", id: "c1", title: "Change files outside your Vault?", detail: "~/Elsewhere/x.md", tool: "write_file" },
    { type: "confirmed", id: "c1", allow: true },
    { type: "text", text: "All done." },
    { type: "done", messageId: "m2" },
    { type: "end", status: "done" },
  ], 8, held);
  click(byText(".ag-acts button", "Run"));
  const pop = document.querySelector(".ag-pop");
  assert.equal(text(pop.querySelector(".ag-pop-title")), "What should it work on?");
  const start = byText("button", "Start", pop);
  assert.equal(start.disabled, true);
  const area = pop.querySelector("textarea");
  area.value = "Sum up this week";
  area.dispatchEvent(new window.Event("input"));
  assert.equal(start.disabled, false);
  click(start);
  await settle(120);
  assert.deepEqual(calls.find((c) => c.path === "/api/agents/a1/run").body, { task: "Sum up this week" });
  assert.equal(window.location.hash, "#/agents/a1/run/r5");
  assert.equal(text(document.querySelector(".bar h1")), "Weekly summary");
  assert.equal(text(document.querySelector(".msg-user .bubble")), "Sum up this week");
  const answer = document.querySelector(".thread .ai");
  assert.match(text(answer.querySelector(".steps")), /Read plan\.md/);
  // A helper's steps sit beneath it, folded once it is done.
  const helper = answer.querySelector(".step-helper");
  assert.equal(text(helper.querySelector(".helper-head")), "Helper: Read the week's notes · 1 step");
  assert.equal(helper.dataset.open, "false");
  assert.equal(text(helper.querySelector(".helper-steps")), "Read Monday.md");
  assert.match(text(answer), /Working on the summary\./);
  const card = answer.querySelector(".guard");
  assert.equal(text(card.querySelector(".guard-title")), "Change files outside your Vault?");
  assert.equal(text(document.querySelector(".bar .ag-status")), "Needs you");
  assert.ok(byText(".bar button", "Stop"));
  const events = calls.find((c) => c.path === "/api/agents/runs/r5/events");
  assert.equal(events.method, "GET");
  assert.equal(events.body, undefined);
});

await test("Stop asks the server to stop the run", async () => {
  click(byText(".bar button", "Stop"));
  await settle();
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/api/agents/runs/r5/stop"));
});

await test("Allow in the run answers through the agent run, and the ended run shows where its result went", async () => {
  click(byText(".guard button", "Allow"));
  await settle();
  assert.deepEqual(calls.find((c) => c.path === "/api/agents/runs/r5/answer").body, { allow: true });
  runDetail = {
    run: { ...runDetail.run, status: "done", endedAt: NOW + 60_000,
      result: { files: [], note: { rel: "Agents/Weekly summary/2026-11-27 Sum up this week.md", display: "Vault/Agents/Weekly summary/2026-11-27 Sum up this week.md" } } },
    messages: [
      { id: "u1", role: "user", text: "Sum up this week", attachments: [], references: [] },
      { id: "m1", role: "assistant", text: "Working on the summary.\n\nAll done.", steps: [{ id: "a", label: "Read plan.md", status: "done" }], files: [], sources: [],
        notices: [], error: null },
    ],
    live: false,
  };
  runHeld.open();
  await settle(200);
  assert.equal(text(document.querySelector(".bar .ag-status")), "Done");
  assert.match(text(document.querySelector(".thread .ai")), /All done\./);
  assert.equal(document.querySelector(".thread .ai .guard"), null);
  const result = document.querySelector(".ag-result");
  assert.equal(text(result.querySelector(".file-name")), "Saved as a note");
  assert.equal(byText("a", "Open the note", result).getAttribute("href"), "#/vault/Agents/Weekly%20summary/2026-11-27%20Sum%20up%20this%20week.md");
  assert.ok(byText(".bar button", "Run again"));
});

await test("New offers Blank, ready templates and Import", async () => {
  await goTo("#/agents/a1");
  await settle(60);
  click(document.querySelector("[aria-label='New agent']"));
  const menu = document.querySelector(".ag-new");
  assert.equal(menu.hidden, false);
  const names = [...menu.querySelectorAll(".ag-new-name")].map(text);
  assert.deepEqual(names, ["Blank", "Weekly summary", "Inbox digest", "Import from a file"]);
  const inbox = byText(".ag-new-item", "Inbox digest", menu);
  assert.equal(inbox.getAttribute("aria-disabled"), "true");
  assert.match(text(inbox), /Add a mail account in Settings, Mail\./);
  click(inbox);
  assert.equal(calls.filter((c) => c.method === "POST" && c.path === "/api/agents").length, 0);
  click(byText(".ag-new-item", "Blank", menu));
  await settle(80);
  assert.deepEqual(calls.find((c) => c.method === "POST" && c.path === "/api/agents").body, {});
  assert.equal(window.location.hash, "#/agents/a3/edit");
});

await test("the editor has Identity and Abilities, and Save sends the whole agent", async () => {
  await settle(80);
  assert.equal(text(document.querySelector(".bar h1")), "New agent");
  const tabs = [...document.querySelectorAll(".ag-tab")];
  assert.deepEqual(tabs.map(text), ["Identity", "Abilities"]);
  assert.equal(tabs[0].getAttribute("aria-selected"), "true");
  const save = byText(".bar button", "Saved");
  assert.equal(save.disabled, true);
  const labels = [...document.querySelectorAll(".ag-form .field > span:first-child")].map(text);
  assert.deepEqual(labels, ["Name", "Description", "Instructions", "Model"]);
  const name = document.querySelector(".ag-form input[type='text']");
  name.value = "Report writer";
  name.dispatchEvent(new window.Event("input"));
  assert.equal(text(document.querySelector(".bar h1")), "Report writer");
  assert.equal(text(save), "Save");
  assert.equal(save.disabled, false);
  const model = document.querySelector(".ag-model .model-btn");
  assert.equal(text(model), "The default model (qwen3:14b)");
  click(model);
  await settle();
  const first = [...document.querySelectorAll(".ag-model .mm-row")];
  assert.equal(text(first[0].querySelector(".name")), "The default model (qwen3:14b)", "the default model comes first");
  assert.equal(first[0].getAttribute("aria-selected"), "true");
  click(document.querySelector(".ag-model .mm-provider"));
  await settle();
  click(byText(".ag-model [role='option']", "llama3:8b"));
  await settle();
  assert.equal(text(model), "llama3:8b");

  click(tabs[1]);
  const rows = Object.fromEntries([...document.querySelectorAll(".srow[data-ability]")].map((r) => [r.dataset.ability, r]));
  assert.equal(text(rows.vault_read.querySelector(".t")), "Read the Vault");
  assert.equal(rows.vault_read.querySelector(".switch").getAttribute("aria-checked"), "true");
  assert.equal(text(rows.mail.querySelector(".s")), "Mail is not set up yet.");
  click(rows.mail_send.querySelector(".switch"));
  await settle();
  const after = Object.fromEntries([...document.querySelectorAll(".srow[data-ability]")].map((r) => [r.dataset.ability, r]));
  assert.equal(after.mail.querySelector(".switch").getAttribute("aria-checked"), "true");
  assert.equal(after.mail.querySelector(".switch").disabled, true);
  // Web brings Download with it, greyed out while Web is on; Download stays on its own when Web goes off.
  assert.equal(after.download.querySelector(".switch").getAttribute("aria-checked"), "false");
  assert.equal(after.download.querySelector(".switch").disabled, false);
  click(after.web.querySelector(".switch"));
  await settle();
  const webOn = Object.fromEntries([...document.querySelectorAll(".srow[data-ability]")].map((r) => [r.dataset.ability, r]));
  assert.equal(webOn.download.querySelector(".switch").getAttribute("aria-checked"), "true");
  assert.equal(webOn.download.querySelector(".switch").disabled, true);
  assert.equal(text(webOn.web.querySelector(".s")), "Searches the web, reads pages and downloads files");
  click(webOn.web.querySelector(".switch"));
  await settle();
  const webOff = Object.fromEntries([...document.querySelectorAll(".srow[data-ability]")].map((r) => [r.dataset.ability, r]));
  assert.equal(webOff.web.querySelector(".switch").getAttribute("aria-checked"), "false");
  assert.equal(webOff.download.querySelector(".switch").getAttribute("aria-checked"), "true");
  assert.equal(webOff.download.querySelector(".switch").disabled, false);
  assert.equal(document.querySelector(".ag-folder-form"), null);
  click(after.folders.querySelector(".switch"));
  await settle();
  const folder = document.querySelector(".ag-folder-form input");
  folder.value = "/home/example/Project";
  folder.dispatchEvent(new window.Event("input"));
  document.querySelector(".ag-folder-form").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle();
  assert.match(text(document.querySelector(".ag-form .group:nth-child(2)")), /~\/Project/);
  click(byText(".seg button", "Ask first"));
  assert.match(text(document.querySelector(".ag-form")), /Asks before changing anything\. Sending mail, invites and deletes always ask\./);
  click(byText(".seg button", "A note in the Vault"));
  const noteFolder = byText(".field", "Folder in the Vault").querySelector("input");
  assert.equal(noteFolder.getAttribute("placeholder"), "Agents/Report writer");
  noteFolder.value = "Reports/Weekly";
  noteFolder.dispatchEvent(new window.Event("input"));

  click(byText(".bar button", "Save"));
  await settle(60);
  const sent = calls.filter((c) => c.method === "PATCH" && c.path === "/api/agents/a3").at(-1).body;
  assert.equal(sent.name, "Report writer");
  assert.equal(sent.model.model, "llama3:8b");
  assert.equal(sent.mode, "ask");
  assert.deepEqual(sent.folders, ["/home/example/Project"]);
  assert.deepEqual(sent.output, { kind: "note", folder: "Reports/Weekly", to: [] });
  assert.equal(sent.abilities.mail_send, true);
  assert.equal(sent.abilities.mail, true);
  assert.equal(sent.abilities.folders, true);
  assert.equal(sent.abilities.web, false);
  assert.equal(sent.abilities.download, true);
  assert.equal(sent.enabled, true);
  assert.deepEqual(sent.connections, []);
  assert.equal(text(byText(".bar button", "Saved")), "Saved");
});

await test("Back leaves the editor for the agent", async () => {
  click(document.querySelector(".bar [aria-label='Back to the agent']"));
  await settle(80);
  assert.equal(window.location.hash, "#/agents/a3");
  assert.ok(document.querySelector(".ag-detail"));
});

await test("Import reads an exported file and opens the new agent", async () => {
  routes["POST /api/agents/import"] = (body) => {
    const made = agentOf({ id: "a4", name: body.agent.name });
    agents = [...agents, made];
    return { agent: made };
  };
  routes["GET /api/agents/a4"] = () => ({ agent: agents.find((a) => a.id === "a4"), runs: [] });
  const input = document.querySelector(".ag-side input[type='file']");
  const exported = { format: "project-athena-agent", version: 1, name: "Shared helper", abilities: { web: true } };
  Object.defineProperty(input, "files", { value: [{ name: "helper.agent.json", text: async () => JSON.stringify(exported) }], configurable: true });
  input.dispatchEvent(new window.Event("change"));
  await settle(80);
  assert.deepEqual(calls.find((c) => c.path === "/api/agents/import").body, { agent: exported });
  assert.equal(window.location.hash, "#/agents/a4");
  assert.equal(text(document.querySelector(".toast")), "Imported Shared helper.");
});

await test("Use connections lists each connection with its own switch, and Save sends the picks", async () => {
  await goTo("#/agents/a3/edit");
  await settle(80);
  click(byText(".ag-tab", "Abilities"));
  await settle();
  const row = () => document.querySelector(".srow[data-ability='connections']");
  assert.equal(text(row().querySelector(".t")), "Use connections");
  assert.equal(document.querySelector("[data-group='connections']"), null);
  click(row().querySelector(".switch"));
  await settle();
  const group = document.querySelector("[data-group='connections']");
  assert.match(text(group.querySelector("h3")), /Connections it can use/);
  const names = [...group.querySelectorAll(".srow .t")].map(text);
  assert.deepEqual(names, ["Tracker", "Weather"]);
  assert.match(text(group), /API · off in Settings/);
  assert.match(text(group), /Tools that change things wait for your OK, as in chat\./);
  click(byText(".srow", "Tracker", group).querySelector(".switch"));
  await settle();
  click(byText(".bar button", "Save"));
  await settle(60);
  const sent = calls.filter((c) => c.method === "PATCH" && c.path === "/api/agents/a3").at(-1).body;
  assert.equal(sent.abilities.connections, true);
  assert.deepEqual(sent.connections, ["k1"]);
  const skillRow = document.querySelector(".srow[data-ability='skills']");
  assert.equal(text(skillRow.querySelector(".s")), "No skills are on yet. Install one in Settings, Skills.");
});

await test("Run code in Docker says when Docker is not running, and its Internet in Docker setting is saved", async () => {
  await goTo("#/agents/a3/edit");
  await settle(80);
  click(byText(".ag-tab", "Abilities"));
  await settle();
  const row = () => document.querySelector(".srow[data-ability='docker']");
  assert.equal(text(row().querySelector(".t")), "Run code in Docker");
  assert.equal(text(row().querySelector(".s")), "Docker is not running on this computer. See Settings, General.");
  dockerUp = true;
  await goTo("#/agents/a3");
  await goTo("#/agents/a3/edit");
  await settle(80);
  click(byText(".ag-tab", "Abilities"));
  await settle();
  assert.equal(text(row().querySelector(".s")), "Builds and tests code in a container, on a folder it works in");
  assert.equal(document.querySelector("[data-group='docker']"), null);
  click(row().querySelector(".switch"));
  await settle();
  const group = () => document.querySelector("[data-group='docker']");
  assert.equal(text(group().querySelector("h3")), "Internet in Docker");
  assert.deepEqual([...group().querySelectorAll(".seg button")].map(text), ["Ask", "Allow", "Never"]);
  assert.equal(group().querySelector(".seg [aria-pressed='true']").textContent, "Ask");
  assert.equal(text(group().querySelector(".ag-hint")),
    "Asks each time a build wants it. A run nobody watches waits under Needs you. Builds work on a folder in the Vault or one of its folders, never elsewhere.");
  click(byText("[data-group='docker'] .seg button", "Never"));
  await settle();
  assert.match(text(group().querySelector(".ag-hint")), /^Builds run with the internet off\. An image that is not here cannot be fetched\./);
  click(byText(".bar button", "Save"));
  await settle(60);
  const sent = calls.filter((c) => c.method === "PATCH" && c.path === "/api/agents/a3").at(-1).body;
  assert.equal(sent.abilities.docker, true);
  assert.equal(sent.dockerNetwork, "never");
});

await test("New does not list the skills: agents get them with Use skills", async () => {
  skillList = [{ name: "contract-review", title: "Contract review", description: "Checks a contract for risky terms." }];
  await goTo("#/agents/a1");
  await settle(80);
  click(document.querySelector("[aria-label='New agent']"));
  const menu = document.querySelector(".ag-new");
  assert.deepEqual([...menu.querySelectorAll(".ag-new-name")].map(text), ["Blank", "Weekly summary", "Inbox digest", "Import from a file"]);
  assert.deepEqual([...menu.querySelectorAll(".menu-label")].map(text), ["Templates"]);
  assert.equal(byText(".ag-new-item", "Contract review", menu), null);
  click(document.querySelector("[aria-label='New agent']"));
});

await test("a refresh while a run card is still loading opens one stream, and its words show once", async () => {
  const { runThread } = await import(new URL("../static/js/views/agents.js", import.meta.url).href);
  const loadGate = gate();
  routes["GET /api/agents/runs/r7"] = async () => {
    await loadGate.promise;
    return { run: { ...runs.a1[0], id: "r7", task: "Find the sheet", status: "working", endedAt: null, result: {} }, messages: [], live: true };
  };
  const streamGate = gate();
  routes["GET /api/agents/runs/r7/events"] = () => ({ sse: scripted([
    { type: "start", userMessage: { text: "Find the sheet" } },
    { type: "text", text: "I'll start by" },
    { type: "text", text: " locating the G" },
    { type: "text", text: "rist document." },
    { type: "end", status: "working" },
  ], 4, streamGate) });
  const view = runThread("r7");
  document.body.append(view.el);
  // The run page refreshes the card on every live update, while it still loads.
  view.refresh();
  view.refresh();
  loadGate.open();
  await settle(80);
  assert.equal(calls.filter((c) => c.path === "/api/agents/runs/r7").length, 1);
  assert.equal(calls.filter((c) => c.path === "/api/agents/runs/r7/events").length, 1);
  assert.match(text(view.el.querySelector(".ai")), /I'll start by locating the Grist document\./);
  assert.doesNotMatch(text(view.el), /start start|GG|G Grist/);
  view.dispose();
  streamGate.open();
  view.el.remove();
});

done();
