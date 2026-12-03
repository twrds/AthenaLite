/** Claude Desktop: Settings, Claude Desktop (what Claude can and cannot do, the status line, Install, Download, the config
 *  file with Copy, Reset key, on and off) and Claude's proposals under Needs you on Home (Turn on, Keep off, Apply, Discard,
 *  a summary of what is new and the before and after of a change). */

import assert from "node:assert/strict";
import { baseState, byText, calls, click, done, goTo, settle, startPage, test, text } from "./_env.mjs";

const NOW = Date.now();
const SNIPPET = JSON.stringify({ mcpServers: { "project-athena": { command: "node", args: ["/data/claude-desktop/extension/server/relay.js"],
  env: { ATHENA_LITE_URL: "http://127.0.0.1:7300/mcp", ATHENA_LITE_KEY: "test-key" } } } }, null, 2);

let status = {
  enabled: false, key: { set: false, at: null }, extension: { built: false, at: null }, last: null, url: "http://127.0.0.1:7300/mcp",
  configFile: "~/Library/Application Support/Claude/claude_desktop_config.json", tools: [], waiting: 0,
};
const built = () => ({ ...status, enabled: true, key: { set: true, at: NOW }, extension: { built: true, at: NOW } });

const PROPOSALS = [
  { id: "p1", kind: "agent", action: "create", kindLabel: "Agent", name: "Inbox digest", at: NOW, targetId: "a9", title: "Turn on the agent Inbox digest?",
    summary: [{ label: "Does", value: "Reads new mail." }, { label: "Can use", value: "Reads your mail and writes drafts\nSearches the web and reads pages" },
      { label: "Instructions", value: "Line\n".repeat(12) }],
    changes: [], notes: [], gone: false, link: "#/agents/a9" },
  { id: "p2", kind: "workflow", action: "edit", kindLabel: "Workflow", name: "Weekly report", at: NOW, targetId: "w1", title: "Change the workflow Weekly report?",
    summary: [], changes: [{ label: "Steps", before: "1. Read (Reader): {{request}}", after: "1. Read (Reader): {{request}}\n2. Count: Python, 3 lines" }],
    notes: ["After the change, before it can run: Count needs Python code to run."], gone: false, link: "#/agents/workflows/w1" },
  { id: "p3", kind: "app", action: "create", kindLabel: "App", name: "Reading list", at: NOW, targetId: "", title: "Add the app Reading list?",
    summary: [{ label: "Kind", value: "Made with AI" }], changes: [], notes: [], gone: false, link: "" },
  { id: "p4", kind: "schedule", action: "edit", kindLabel: "Schedule", name: "Morning", at: NOW, targetId: "s1", title: "Change the schedule Morning?",
    summary: [], changes: [], notes: ["That schedule was deleted, so this can only be discarded."], gone: true, link: "" },
];
let proposals = PROPOSALS.map((p) => ({ ...p }));
let applyFails = false;

function homeData() {
  return { needs: [], proposals, working: [], finished: [], schedule: { schedules: [
    { id: "s7", name: "Digest", ownName: "", target: { kind: "agent", id: "a9", name: "Inbox digest", missing: false, enabled: false }, trigger: "time",
      cron: "0 8 * * 1-5", words: "", after: null, task: "Sum up", output: "own", enabled: false, when: "Weekdays at 08:00", next: null, lastAt: null,
      lastStatus: "", lastRun: null, createdAt: NOW, proposed: true }], paused: false, next: null },
  targets: { agents: [], workflows: [] }, mail: true };
}

const routes = {
  "GET /api/state": () => baseState(),
  "GET /api/egress/summary": () => baseState().egress,
  "GET /api/chat/sessions": () => ({ sessions: [] }),
  "GET /api/claude": () => status,
  "PATCH /api/claude": (body) => { status = { ...status, ...body }; return status; },
  "POST /api/claude/install": () => { status = built(); return { ...status, opened: true }; },
  "POST /api/claude/build": () => { status = built(); return status; },
  "POST /api/claude/config": () => { status = built(); return { ...status, config: { text: SNIPPET, file: status.configFile } }; },
  "POST /api/claude/reset-key": () => { status = { ...status, extension: { built: false, at: null }, key: { set: true, at: NOW } }; return status; },
  "GET /api/home": () => homeData(),
  "GET /api/agents": () => ({ agents: [
    { id: "a9", name: "Inbox digest", description: "Reads new mail.", instructions: "", model: null, abilities: { mail: true }, mode: "auto", folders: [],
      output: { kind: "none", folder: "", to: [] }, starred: false, enabled: false, template: "", createdAt: NOW, updatedAt: NOW, lastRunAt: null, running: false,
      uses: ["Reads your mail and writes drafts"], results: "Shown in the run", proposed: true },
    { id: "a1", name: "Old helper", description: "Off by hand.", instructions: "", model: null, abilities: {}, mode: "auto", folders: [],
      output: { kind: "none", folder: "", to: [] }, starred: false, enabled: false, template: "", createdAt: NOW - 5, updatedAt: NOW, lastRunAt: null, running: false,
      uses: [], results: "Shown in the run", proposed: false },
  ], needs: [], templates: [], abilities: [], services: { vault: true, mail: true, calendar: false } }),
  "GET /api/agents/a9": () => ({ agent: { id: "a9", name: "Inbox digest", description: "Reads new mail.", instructions: "", model: null, abilities: { mail: true },
    mode: "auto", folders: [], output: { kind: "none", folder: "", to: [] }, starred: false, enabled: false, template: "", createdAt: NOW, updatedAt: NOW,
    lastRunAt: null, running: false, uses: ["Reads your mail and writes drafts"], results: "Shown in the run", proposed: true }, runs: [] }),
};
for (const p of PROPOSALS) {
  routes[`POST /api/claude/proposals/${p.id}/apply`] = () => {
    if (applyFails) throw { status: 404, kind: "not-found", message: "That agent was deleted. Discard this instead." };
    proposals = proposals.filter((x) => x.id !== p.id);
    return { done: { kind: p.kind, action: p.action, id: p.targetId }, proposals };
  };
  routes[`POST /api/claude/proposals/${p.id}/discard`] = () => { proposals = proposals.filter((x) => x.id !== p.id); return { done: {}, proposals }; };
}

const copied = [];
const { document, window } = await startPage({ routes, hash: "#/settings/claude" });
Object.defineProperty(window.navigator, "clipboard", { value: { writeText: async (t) => { copied.push(t); } }, configurable: true });
const clicked = [];
window.HTMLAnchorElement.prototype.click = function click() { clicked.push({ href: this.getAttribute("href"), download: this.getAttribute("download") }); };
await settle(60);
const pane = () => document.querySelector(".spane");
const lastCall = (method, path) => calls.filter((c) => c.method === method && c.path === path).at(-1);

await test("Claude Desktop sits after Skills and Memory and says what Claude can and never sees", () => {
  const nav = [...document.querySelectorAll(".snav .nav")].map(text);
  assert.deepEqual(nav.slice(4, 7), ["Skills", "Memory", "Claude Desktop"]);
  assert.equal(text(document.querySelector('.snav [aria-current="page"]')), "Claude Desktop");
  assert.equal(text(pane().querySelector("h1")), "Claude Desktop");
  assert.equal(text(pane().querySelector(".lede")), "Let Claude Desktop build agents, workflows and apps here.");
  const groups = Object.fromEntries([...pane().querySelectorAll(".group")].filter((g) => g.querySelector("h3")).map((g) => [text(g.querySelector("h3")), g]));
  assert.deepEqual(Object.keys(groups), ["Claude can", "Claude never sees", "Key"]);
  assert.deepEqual([...groups["Claude can"].querySelectorAll(".srow .t")].map(text),
    ["Create and edit agents and workflows", "Export workflows to a file", "Create and edit schedules", "Create and edit apps", "Changes wait for your OK"]);
  assert.match(text(groups["Claude can"]), /With the scripts their Python steps name in the Vault\. You import the file yourself\./);
  assert.match(text(groups["Claude can"]), /Never what you saved in them\./);
  assert.match(text(groups["Claude can"]), /Claude cannot start runs or turn anything on\./);
  assert.deepEqual([...groups["Claude never sees"].querySelectorAll(".srow")].map(text),
    ["Mail", "Calendar", "Chats", "Other files in the Vault", "What apps saved", "What runs did", "Connections, skills and keys", "Settings"]);
  assert.equal(groups["Claude never sees"].querySelectorAll("svg.i").length, 8, "each row has its lock");
});

await test("before setup it is off, with nothing built and no key", () => {
  assert.equal(text(pane().querySelector(".claude-status")), "Off, extension not built yet.");
  assert.equal(text(pane().querySelector(".claude-last")), "No requests from Claude yet.");
  const sw = pane().querySelector('[role="switch"][aria-label="Let Claude Desktop in"]');
  assert.equal(sw.getAttribute("aria-checked"), "false");
  assert.match(text(pane()), /KeyMade when you install the extension\./);
  assert.equal(byText(".spane button", "Reset key"), null);
});

await test("Install builds and opens the extension, and the status says so", async () => {
  click(byText(".spane button", "Install in Claude Desktop"));
  await settle(40);
  assert.ok(lastCall("POST", "/api/claude/install"));
  assert.match(text(pane().querySelector(".claude-status")), /^On, extension built today at /);
  assert.equal(pane().querySelector('[role="switch"]').getAttribute("aria-checked"), "true");
  assert.match(text(document.body), /Claude Desktop should now offer to install Project Athena\./);
  assert.ok(byText(".spane button", "Reset key"));
});

await test("Download builds it and hands over the file", async () => {
  click(byText(".spane button", "Download the extension"));
  await settle(40);
  assert.ok(lastCall("POST", "/api/claude/build"));
  assert.deepEqual(clicked.at(-1), { href: "/api/claude/extension", download: "project-athena.mcpb" });
});

await test("the config file way shows the lines and where the file is, with Copy", async () => {
  const toggle = byText(".spane button", "Use the config file instead");
  assert.equal(toggle.getAttribute("aria-expanded"), "false");
  click(toggle);
  await settle(40);
  const snippet = pane().querySelector(".claude-snippet");
  assert.equal(snippet.textContent, SNIPPET);
  assert.equal(document.activeElement.dataset.act, "config", "focus stays on the button that was used");
  assert.match(text(pane().querySelector(".claude-config")), /The file is ~\/Library\/Application Support\/Claude\/claude_desktop_config\.json\./);
  assert.match(text(pane().querySelector(".claude-config")), /needs Node\.js/);
  click(byText(".claude-config button", "Copy"));
  await settle();
  assert.deepEqual(copied, [SNIPPET]);
  click(byText(".spane button", "Hide the config file"));
  await settle();
  assert.equal(pane().querySelector(".claude-snippet"), null);
  assert.equal(text(document.activeElement), "Use the config file instead");
});

await test("the last request reads in plain words, refusals too", async () => {
  status = { ...status, last: { at: NOW, what: "create_agent", ok: true } };
  await goTo("#/settings/models");
  await goTo("#/settings/claude");
  await settle(40);
  assert.match(text(pane().querySelector(".claude-last")), /^Last request today at .+: proposed an agent\.$/);
  status = { ...status, last: { at: NOW, what: "(turned off)", ok: false }, waiting: 2 };
  await goTo("#/settings/models");
  await goTo("#/settings/claude");
  await settle(40);
  assert.match(text(pane().querySelector(".claude-last")), /refused while it was off\.$/);
  const waiting = pane().querySelector(".claude-waiting");
  assert.equal(text(waiting.querySelector("span")), "2 changes wait for you under Needs you.");
  assert.equal(byText("a", "Open Needs you", waiting).getAttribute("href"), "#/agents");
});

await test("turning it off and Reset key", async () => {
  click(pane().querySelector('[role="switch"]'));
  await settle(40);
  assert.deepEqual(lastCall("PATCH", "/api/claude").body, { enabled: false });
  assert.match(text(pane().querySelector(".claude-status")), /^Off,/);
  window.confirm = () => false;
  click(byText(".spane button", "Reset key"));
  await settle();
  assert.equal(lastCall("POST", "/api/claude/reset-key"), undefined, "nothing happens without the OK");
  window.confirm = () => true;
  click(byText(".spane button", "Reset key"));
  await settle(40);
  assert.ok(lastCall("POST", "/api/claude/reset-key"));
  assert.match(text(pane().querySelector(".claude-status")), /extension not built yet/);
  assert.match(text(document.body), /New key made\. Install the extension again\./);
});

await test("while Claude may run things, the page says what it can do and what a run can show", async () => {
  status = { ...status, runs: true, last: { at: NOW, what: "create_agent", ok: true } };
  await goTo("#/settings/models");
  await goTo("#/settings/claude");
  await settle(40);
  const groups = Object.fromEntries([...pane().querySelectorAll(".group")].filter((g) => g.querySelector("h3")).map((g) => [text(g.querySelector("h3")), g]));
  assert.deepEqual(Object.keys(groups), ["Claude can", "Claude never sees", "Key"], "the switch is under advanced settings");
  assert.deepEqual([...groups["Claude can"].querySelectorAll(".srow .t")].map(text),
    ["Create and edit agents and workflows", "Run agents and workflows", "Export workflows to a file", "Create and edit schedules",
      "Create and edit apps", "Schedules and apps wait for your OK"]);
  assert.match(text(groups["Claude can"]), /And read how each run went: its steps, its answer, the files it made and why it failed\./);
  assert.deepEqual([...groups["Claude never sees"].querySelectorAll(".srow:not(.claude-note)")].map(text),
    ["Mail", "Calendar", "Chats", "Other files in the Vault", "What apps saved", "Connections, skills and keys", "Settings"]);
  assert.equal(text(groups["Claude never sees"].querySelector(".claude-note")),
    "A run's steps and answer can show what it read, such as an email or a file. Claude reads them when it checks a run.");
  assert.match(text(pane().querySelector(".claude-last")), /: made an agent\.$/);
});

await test("the switch for running sits under advanced settings and turns it off", async () => {
  click(document.querySelector('[aria-label="Show advanced settings"]'));
  await settle(40);
  const advanced = [...pane().querySelectorAll(".group")].find((g) => text(g.querySelector("h3")) === "Advanced");
  assert.ok(advanced, "shown with advanced settings");
  assert.equal(text(advanced.querySelector(".s")), "Off: everything Claude makes or changes waits under Needs you, and it never sees a run.");
  const sw = advanced.querySelector('[aria-label="Claude can run agents and workflows"]');
  assert.equal(sw.getAttribute("aria-checked"), "true");
  click(sw);
  await settle(40);
  assert.deepEqual(lastCall("PATCH", "/api/claude").body, { runs: false });
  assert.match(text(pane()), /Claude cannot start runs or turn anything on\./);
  click(document.querySelector('[aria-label="Show advanced settings"]'));
  await settle(40);
});

/* ---------- Needs you on Home ---------- */

await test("Claude's proposals come first under Needs you and count in the sentence", async () => {
  await goTo("#/agents");
  await settle(60);
  assert.equal(text(document.querySelector(".hm-sentence")), "Nothing working right now. 4 need you.");
  const cards = [...document.querySelectorAll(".ag-needs .need.prop")];
  assert.deepEqual(cards.map((c) => c.dataset.proposal), ["p1", "p2", "p3", "p4"]);
  const first = cards[0];
  assert.equal(text(first.querySelector(".need-title")), "Turn on the agent Inbox digest?");
  assert.match(text(first.querySelector(".faint")), /^Proposed by Claude · Agent · /);
  assert.equal(first.querySelector("svg.i") !== null, true);
  const rows = [...first.querySelectorAll(".prop-row")].map((r) => text(r.querySelector(".prop-label")));
  assert.deepEqual(rows, ["Does", "Can use", "Instructions"]);
  assert.equal(first.querySelector(".prop-row:nth-child(2) .prop-value").textContent, "Reads your mail and writes drafts\nSearches the web and reads pages");
  assert.deepEqual([...first.querySelectorAll(".acts > *")].map(text), ["Turn on", "Keep off", "Open the agent"]);
  assert.equal(byText("a", "Open the agent", first).getAttribute("href"), "#/agents/a9");
});

await test("a long value is folded and opens with Show all", async () => {
  const value = document.querySelector('.need[data-proposal="p1"] .prop-row:nth-child(3) .prop-text');
  assert.ok(value.classList.contains("folded"));
  const more = byText('.need[data-proposal="p1"] button', "Show all");
  click(more);
  assert.ok(!value.classList.contains("folded"));
  assert.equal(more.textContent, "Show less");
  assert.equal(more.getAttribute("aria-expanded"), "true");
});

await test("an edit shows each changed field as it is now and after, with Apply and Discard", () => {
  const card = document.querySelector('.need[data-proposal="p2"]');
  assert.equal(text(card.querySelector(".need-title")), "Change the workflow Weekly report?");
  const change = card.querySelector('.prop-change[data-field="Steps"]');
  assert.deepEqual([...change.querySelectorAll(".prop-side-t")].map(text), ["Now", "After"]);
  assert.equal(change.querySelector(".prop-before").textContent, "1. Read (Reader): {{request}}");
  assert.equal(change.querySelector(".prop-after").textContent, "1. Read (Reader): {{request}}\n2. Count: Python, 3 lines");
  assert.equal(text(card.querySelector(".prop-note")), "After the change, before it can run: Count needs Python code to run.");
  assert.deepEqual([...card.querySelectorAll(".acts > *")].map(text), ["Apply", "Discard", "Open the workflow"]);
  const app = document.querySelector('.need[data-proposal="p3"]');
  assert.deepEqual([...app.querySelectorAll(".acts > *")].map(text), ["Add the app", "Discard"]);
  const gone = document.querySelector('.need[data-proposal="p4"]');
  assert.deepEqual([...gone.querySelectorAll(".acts > *")].map(text), ["Discard"]);
  assert.ok(gone.querySelector(".btn.primary"), "Discard is the one choice left");
});

await test("Turn on, Apply and Discard answer in place", async () => {
  click(byText('.need[data-proposal="p1"] button', "Turn on"));
  await settle(60);
  assert.ok(lastCall("POST", "/api/claude/proposals/p1/apply"));
  assert.equal(document.querySelector('.need[data-proposal="p1"]'), null);
  assert.match(text(document.body), /Turned on\./);
  click(byText('.need[data-proposal="p2"] button', "Discard"));
  await settle(60);
  assert.ok(lastCall("POST", "/api/claude/proposals/p2/discard"));
  assert.equal(document.querySelector('.need[data-proposal="p2"]'), null);
  assert.equal(text(document.querySelector(".hm-sentence")), "Nothing working right now. 2 need you.");
});

await test("a failed Apply says why and keeps the card", async () => {
  applyFails = true;
  click(byText('.need[data-proposal="p3"] button', "Add the app"));
  await settle(60);
  assert.match(text(document.body), /That agent was deleted\. Discard this instead\./);
  assert.ok(document.querySelector('.need[data-proposal="p3"]'));
  assert.equal(byText('.need[data-proposal="p3"] button', "Add the app").disabled, false);
  applyFails = false;
});

await test("a schedule Claude made says so on the Schedule card", () => {
  const row = document.querySelector('.hm-srow[data-schedule="s7"]');
  assert.match(text(row), /Proposed by Claude\. It stays off until you turn it on under Needs you\./);
  assert.ok(row.classList.contains("off"));
});

await test("the library marks what Claude made as Proposed by Claude", async () => {
  await goTo("#/agents/a9");
  await settle(60);
  const proposed = document.querySelector('.ag-item[href="#/agents/a9"]');
  const off = document.querySelector('.ag-item[href="#/agents/a1"]');
  assert.equal(text(proposed.querySelector(".chip")), "Proposed by Claude");
  assert.equal(text(off.querySelector(".chip")), "Off");
  assert.equal(text(document.querySelector("#ag-name .chip")), "Proposed by Claude");
});

done();
