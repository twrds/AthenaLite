/** Workflows: the pure model, the library switch and side, the canvas editor (tools, linking, cards, save) and the run view. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { baseState, byText, calls, click, done, goTo, settle, sources, startPage, test, text } from "./_env.mjs";

const NOW = Date.now();
const STATIC = join(dirname(fileURLToPath(import.meta.url)), "..", "static", "js", "views");

const AGENTS = [
  { id: "a1", name: "Reader", description: "Reads notes.", enabled: true, abilities: { vault_read: true }, running: false, starred: false, uses: [], results: "", output: { kind: "none" }, mode: "auto", folders: [], model: null },
  { id: "a2", name: "Checker", description: "Checks work.", enabled: true, abilities: { vault_read: true }, running: false, starred: false, uses: [], results: "", output: { kind: "none" }, mode: "auto", folders: [], model: null },
];

function graphOne() {
  return {
    nodes: [
      { id: "read", kind: "agent", agentId: "a1", label: "Read the notes", prompt: "{{request}}" },
      { id: "check", kind: "agent", agentId: "a2", label: "Check", prompt: "Check it.", answer: { fields: { decision: ["accept", "again"], reason: "text" } } },
      { id: "count", kind: "python", label: "Count", code: "print(1)", timeout: 60 },
    ],
    edges: [{ from: "read", to: "check" }, { from: "check", to: "count" }],
    sendBack: [{ node: "check", to: "read", times: 2 }],
    layout: { read: { x: 160, y: 160 }, check: { x: 440, y: 160 }, count: { x: 720, y: 160 } },
  };
}

let flows = [
  { id: "w1", name: "Weekly report", description: "Reads notes and checks the report.", graph: graphOne(), starred: true, enabled: true, template: "",
    createdAt: NOW, updatedAt: NOW, lastRunAt: NOW, running: true, problems: [] },
  { id: "w2", name: "Inbox sorter", description: "", graph: { nodes: [], edges: [] }, starred: false, enabled: false, template: "",
    createdAt: NOW, updatedAt: NOW, lastRunAt: null, running: false, problems: [{ id: "", text: "Add a first step with +." }] },
];
const BLANK = { id: "w3", name: "New workflow", description: "", graph: { nodes: [], edges: [] }, starred: false, enabled: true, template: "",
  createdAt: NOW, updatedAt: NOW, lastRunAt: null, running: false, problems: [{ id: "", text: "Add a first step with +." }] };
const TEMPLATES = [
  { slug: "notes-to-report", name: "Notes to report", description: "Reads the notes you name.", steps: ["Read", "Write", "Check"],
    needs: [{ key: "vault", label: "Vault", ready: true }], ready: true, setup: "" },
  { slug: "inbox-digest", name: "Inbox digest", description: "Reads recent mail and writes a digest.", steps: ["Read", "Write"],
    needs: [{ key: "mail", label: "Mail", ready: false }, { key: "vault", label: "Vault", ready: true }], ready: false, setup: "Add a mail account in Settings, Mail." },
];
let needs = [
  { kind: "ok", runId: "r7", agentId: "a1", agentName: "Reader", task: "Read", title: "Change files outside your Vault?", detail: "~/Elsewhere/x.md", at: NOW,
    workflowId: "w1", workflowRunId: "wr1", workflowName: "Weekly report", step: "Read the notes" },
];
const RUNS = [
  { id: "wr0", workflowId: "w1", workflowName: "Weekly report", request: "Last week", status: "done", createdAt: NOW - 120_000, endedAt: NOW - 60_000, error: "",
    folder: { rel: "Workflows/Weekly report/2026-11-20 09.00", display: "Vault/Workflows/Weekly report/2026-11-20 09.00" }, graph: graphOne(), steps: {}, tasks: [],
    result: { answer: { rel: "Workflows/Weekly report/2026-11-20 09.00/Answer.md" }, notes: [], files: [] } },
];
let runDetail = null;
let patched = null;

const routes = {
  "GET /api/state": () => baseState(),
  "GET /api/egress/summary": () => baseState().egress,
  "GET /api/chat/sessions": () => ({ sessions: [] }),
  "GET /api/agents": () => ({ agents: AGENTS, needs, templates: [], abilities: [], services: { vault: true } }),
  "GET /api/workflows": () => ({ workflows: flows, needs, examples: TEMPLATES, services: { vault: true, mail: false, calendar: false, web: true }, inserts: {} }),
  "GET /api/workflows/w1": () => ({ workflow: flows[0], runs: RUNS }),
  "GET /api/workflows/w2": () => ({ workflow: flows[1], runs: [] }),
  "GET /api/workflows/w3": () => ({ workflow: BLANK, runs: [] }),
  "PATCH /api/workflows/w1": (body) => { patched = body; flows = flows.map((f) => (f.id === "w1" ? { ...f, ...body } : f)); return { workflow: flows[0] }; },
  "POST /api/workflows/w1/run": () => ({ run: { ...RUNS[0], id: "wr1", status: "working" } }),
  "POST /api/workflows/w1/duplicate": () => ({ workflow: { ...flows[0], id: "w3", name: "Weekly report copy" } }),
  "POST /api/workflows": (body) => ({ workflow: body.example ? { ...BLANK, id: "w4", name: "Notes to report" } : BLANK }),
  "GET /api/workflows/w4": () => ({ workflow: { ...BLANK, id: "w4", name: "Notes to report" }, runs: [] }),
  "GET /api/workflows/runs/wr1": () => runDetail,
  "POST /api/workflows/runs/wr1/stop": () => ({ run: runDetail.run }),
  "GET /api/agents/runs/r1": () => ({ run: { id: "r1", agentId: "a2", agentName: "Checker", sessionId: "s1", task: "Check it.", status: "working", createdAt: NOW,
    endedAt: null, error: "", pending: null, result: {} }, messages: [
    { id: "u1", role: "user", text: "Check it.", attachments: [], references: [] },
    { id: "m1", role: "assistant", text: "Looking at the report.", steps: [], files: [], sources: [], notices: [], error: null }], live: false }),
};

const { document } = await startPage({ routes, hash: "#/agents/library" });
await settle(60);
const M = await import(pathToFileURL(join(STATIC, "flowmodel.js")).href);

function pointer(type, target, x, y) {
  target.dispatchEvent(new window.MouseEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: y, button: 0 }));
}
function key(target, k, extra = {}) {
  target.dispatchEvent(new window.KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true, ...extra }));
}
const stepEl = (id) => document.querySelector(`.wf-step[data-id='${id}']`);

/* ---------- The model ---------- */

await test("the model reads a workflow, lays out steps without a spot and writes the same graph back", () => {
  const model = M.fromWorkflow({ id: "x", name: "X", graph: { nodes: [{ id: "a", kind: "agent", agentId: "a1", prompt: "{{request}}", vaultFiles: ["Old"] },
    { id: "b", kind: "python", code: "x", vaultFiles: ["Campaigns/Inputs"] }],
    edges: [{ from: "a", to: "b" }], layout: { a: { x: 5, y: 6 } } } });
  assert.deepEqual(model.layout.a, { x: 5, y: 6 });
  assert.deepEqual(model.layout.b, { x: 440, y: 120 });
  const graph = M.graphPayload(model);
  assert.deepEqual(graph.nodes[0], { id: "a", kind: "agent", agentId: "a1", prompt: "{{request}}" });
  assert.deepEqual(graph.nodes[1].vaultFiles, ["Campaigns/Inputs"], "a Python step keeps the Vault files it reads");
  assert.deepEqual(graph.edges, [{ from: "a", to: "b" }]);
  assert.deepEqual(graph.layout, { a: { x: 5, y: 6 }, b: { x: 440, y: 120 } });
  assert.equal(graph.sendBack, undefined);
});

await test("connect makes each kind of link, and turns a circle into a send back", () => {
  const model = M.fromWorkflow({ graph: { nodes: [{ id: "a", kind: "agent", agentId: "a1" }, { id: "b", kind: "agent", agentId: "a1" }, { id: "c", kind: "agent", agentId: "a1" }], edges: [] } });
  assert.equal(M.connect(model, "then", "a", "b").made, "edge");
  assert.deepEqual(M.connect(model, "when", "b", "c"), { made: "edge", from: "b", to: "c" });
  assert.deepEqual(model.edges[1].when, { field: "", is: "" });
  const back = M.connect(model, "then", "c", "a");
  assert.equal(back.made, "back");
  assert.equal(back.turned, "backward");
  assert.equal(back.addedDecision, true);
  assert.deepEqual(M.nodeOf(model, "c").answer.fields, { decision: ["accept", "again"], reason: "text" });
  assert.deepEqual(model.sendBack, [{ node: "c", to: "a", times: 2 }]);
  assert.equal(model.edges.length, 2);
  assert.equal(M.connect(model, "back", "a", "c").turned, "forward");
  assert.equal(M.connect(model, "pick", "a", "b").made, "pick");
  assert.deepEqual(model.picks, [{ by: "a", nodes: ["b"] }]);
  assert.deepEqual(M.connect(model, "then", "a", "a"), { made: "nothing" });
  M.removeStep(model, "a");
  assert.deepEqual([model.edges.length, model.sendBack.length, model.picks.length], [1, 0, 0]);
});

await test("the box finds who writes the list, and problems match the server's words", () => {
  const model = M.fromWorkflow({ graph: { nodes: [{ id: "list", kind: "python", code: "x", label: "List" }, { id: "do", kind: "agent", agentId: "a1", label: "Do" },
    { id: "lone", kind: "agent", agentId: "", label: "Lone" }], edges: [{ from: "list", to: "do", when: { field: "kind", is: "x" } }] } });
  assert.deepEqual(M.boxTasks(model, ["do"]), { owner: "list", nodes: ["do"] });
  assert.deepEqual(model.forEach, { list: "list", nodes: ["do"], most: 10 });
  assert.deepEqual(M.boxTasks(model, ["list"]), { problem: "The steps in the box need a step before them that writes the list. Link one first." });
  assert.deepEqual(M.problemsOf(model, AGENTS).map((p) => p.text), [
    "Lone needs an agent to do it.",
    "Lone is not linked to anything yet.",
    "The link from List to Do needs its case: pick the answer it goes on.",
  ]);
  assert.deepEqual(M.problemsOf(M.blankModel(), []), [{ id: "", text: "Add a first step with +." }]);
});

/* ---------- The library ---------- */

await test("the sidebar switch goes from Agents to Workflows", async () => {
  const agentsSide = document.querySelector(".ag-kind");
  assert.equal(text(byText(".ag-kind-btn", "Agents", agentsSide)), "Agents");
  assert.equal(byText(".ag-kind-btn", "Agents", agentsSide).getAttribute("aria-current"), "page");
  assert.equal(byText(".ag-kind-btn", "Workflows", agentsSide).getAttribute("href"), "#/agents/workflows");
  await goTo("#/agents/workflows");
  await settle(60);
  assert.equal(text(document.querySelector(".bar h1")), "Workflows");
  assert.equal(byText(".ag-kind-btn", "Workflows").getAttribute("aria-current"), "page");
  assert.equal(text(document.querySelector(".ag-lede")), "1 working now. 1 needs you.");
  const items = [...document.querySelectorAll(".ag-list .ag-item")];
  assert.deepEqual(items.map((i) => text(i.querySelector(".ag-item-name"))), ["Weekly report", "Inbox sorter"]);
  assert.ok(items[0].querySelector("[aria-label='Starred']") && items[0].querySelector("[aria-label='Running now']"));
  assert.equal(text(items[1].querySelector(".chip")), "Off");
  assert.equal(text(items[1].querySelector(".ag-item-line")), "No steps yet");
  assert.equal(window.location.hash, "#/agents/workflows/w1");
});

await test("the selected workflow shows its steps, what links them and its recent runs", () => {
  const detail = document.querySelector(".ag-detail");
  assert.equal(text(detail.querySelector("h2")), "Weekly report");
  assert.deepEqual([...detail.querySelectorAll(".wf-pic-step")].map(text), ["RRead the notes", "CCheck", "PyCount"]);
  assert.deepEqual([...detail.querySelectorAll(".wf-pic-words li")].map(text), ["Check can send work back to Read the notes up to 2 times."]);
  const row = detail.querySelector(".ag-run");
  assert.equal(text(row.querySelector(".ag-status")), "Done");
  assert.equal(row.querySelector(".ag-run-task").getAttribute("href"), "#/agents/workflows/w1/run/wr0");
  assert.equal(byText("a", "Open the answer", row).getAttribute("href"), "#/vault/Workflows/Weekly%20report/2026-11-20%2009.00/Answer.md");
  assert.equal(byText(".ag-acts a", "Edit").getAttribute("href"), "#/agents/workflows/w1/edit");
});

await test("Needs you is on Home, not in the workflows library", () => {
  assert.equal(document.querySelector(".need"), null);
  assert.equal(text(document.querySelector(".ag-lede")), "1 working now. 1 needs you.", "the line still counts it");
  needs = [];
});

await test("More stars, duplicates, turns off, exports and deletes", () => {
  click(document.querySelector("[aria-label='More for Weekly report']"));
  const menu = document.querySelector(".ag-acts .menu");
  assert.deepEqual([...menu.querySelectorAll(".menu-item")].map(text), ["Remove star", "Duplicate", "Turn off", "Export", "Delete"]);
  assert.equal(byText(".menu-item", "Export", menu).getAttribute("href"), "/api/workflows/w1/export");
  click(document.querySelector("[aria-label='More for Weekly report']"));
});

const CSS = readFileSync(join(STATIC, "..", "..", "css", "athena.css"), "utf8");
const rule = (selector) => CSS.split("\n").find((line) => line.startsWith(`${selector} {`)) ?? "";
const cards = () => [...document.querySelectorAll(".wf-gallery > .wf-tpl")];

await test("New offers Blank, From a template, Copy an existing workflow and Import", async () => {
  click(document.querySelector("[aria-label='New workflow']"));
  const menu = document.querySelector(".ag-new");
  assert.deepEqual([...menu.querySelectorAll(".ag-new-name")].map(text), ["Blank", "From a template", "Copy an existing workflow", "Import from a file"]);
  click(byText(".ag-new-item", "Copy an existing workflow", menu));
  assert.equal(text(menu.querySelector(".menu-label")), "Copy which workflow?");
  click(byText(".ag-new-item", "Inbox sorter", menu) && byText(".ag-new-item", "Weekly report", menu));
  await settle(60);
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/api/workflows/w1/duplicate"));
  assert.equal(window.location.hash, "#/agents/workflows/w3/edit");
  await goTo("#/agents/workflows/w1");
  await settle(60);
});

await test("From a template opens the gallery: Blank first, then each template with its steps and needs", async () => {
  click(document.querySelector("[aria-label='New workflow']"));
  click(byText(".ag-new-item", "From a template", document.querySelector(".ag-new")));
  await settle();
  assert.equal(document.querySelector(".ag-new").hidden, true);
  assert.equal(document.querySelector(".ag-detail"), null);
  assert.equal(text(document.querySelector("#wf-gallery-h")), "Start from a template");
  assert.ok(document.querySelector(".ag-wrap").classList.contains("wf-wide"));
  assert.deepEqual(cards().map((c) => text(c.querySelector(".wf-tpl-name"))), ["Blank", "Notes to report", "Inbox digest"]);
  const [blank, notes, inbox] = cards();
  assert.equal(text(blank.querySelector(".wf-tpl-line")), "Start from an empty canvas.");
  assert.equal(text(blank.querySelector(".wf-tpl-steps")), "Add the steps yourself");
  assert.equal(blank.classList.contains("off"), false);
  assert.equal(text(notes.querySelector(".wf-tpl-steps")), "3 steps: Read, Write, Check");
  assert.equal(text(notes.querySelector(".wf-tpl-needs")), "Needs Vault");
  assert.equal(notes.querySelector("button").disabled, false);
  assert.equal(notes.querySelector(".wf-tpl-why"), null);
  assert.equal(text(inbox.querySelector(".wf-tpl-needs")), "Needs Mail and Vault");
  assert.ok(inbox.classList.contains("off"));
  assert.equal(text(inbox.querySelector(".wf-tpl-why")), "Add a mail account in Settings, Mail.");
  const use = inbox.querySelector("button[aria-label='Use Inbox digest']");
  assert.equal(use.disabled, true);
  assert.equal(use.getAttribute("title"), "Add a mail account in Settings, Mail.");
  click(document.querySelector("[aria-label='Close the templates']"));
  assert.equal(document.querySelector(".wf-gallery"), null);
  assert.ok(document.querySelector(".ag-detail"));
  click(document.querySelector("[aria-label='New workflow']"));
  click(byText(".ag-new-item", "From a template", document.querySelector(".ag-new")));
  click(cards()[1].querySelector("button[aria-label='Use Notes to report']"));
  await settle(60);
  assert.deepEqual(calls.findLast((c) => c.method === "POST" && c.path === "/api/workflows").body, { example: "notes-to-report" });
  assert.equal(window.location.hash, "#/agents/workflows/w4/edit");
  await goTo("#/agents/workflows/w1");
  await settle(60);
});

await test("the gallery is a grid that wraps, with room between cards, rows and buttons", () => {
  assert.match(rule(".wf-gallery"), /grid-template-columns: repeat\(auto-fill, minmax\(min\(100%, 240px\), 1fr\)\)/);
  assert.match(rule(".wf-gallery"), /gap: 12px/);
  assert.match(rule(".wf-tpl"), /flex-direction: column; gap: 8px/);
  assert.match(rule(".wf-tpl-foot"), /gap: 8px; margin-top: auto; padding-top: 8px/);
  assert.match(rule(".ag-wrap.wf-wide"), /max-width: 1120px/);
  assert.match(rule(".wf-empty > *"), /max-width: 64ch/);
  assert.doesNotMatch(rule(".wf-empty"), /width: \d+px/);
});

await test("Run asks what to work on, starts the run and opens it", async () => {
  runDetail = { run: { ...RUNS[0], id: "wr1", status: "working", endedAt: null, result: {}, request: "Sum up this week",
    steps: { read: { status: "done", label: "Read the notes", kind: "agent", answer: "Facts.", runId: "r0" },
      check: { status: "working", label: "Check", kind: "agent", runId: "r1", tries: 1 },
      count: { status: "waiting", label: "Count", kind: "python" } } }, live: true, stepRuns: [{ id: "r1", agentId: "a2", step: "check", status: "working" }] };
  click(byText(".ag-acts button", "Run"));
  const pop = document.querySelector(".ag-pop");
  const start = byText("button", "Start", pop);
  assert.equal(start.disabled, true);
  const area = pop.querySelector("textarea");
  area.value = "Sum up this week";
  area.dispatchEvent(new window.Event("input"));
  click(start);
  await settle(100);
  assert.deepEqual(calls.find((c) => c.path === "/api/workflows/w1/run").body, { request: "Sum up this week" });
  assert.equal(window.location.hash, "#/agents/workflows/w1/run/wr1");
});

/* ---------- The run view ---------- */

await test("the run view shows each step's state and the working step's agent run", async () => {
  await settle(80);
  assert.equal(text(document.querySelector(".bar h1")), "Weekly report");
  assert.equal(text(document.querySelector(".bar .ag-status")), "Working");
  assert.match(text(document.querySelector(".wf-run-request")), /Sum up this week/);
  assert.match(text(document.querySelector(".wf-run-facts")), /^1 of 3 done/);
  assert.equal(stepEl("read").getAttribute("aria-label"), "Read the notes, agent step, Reader, Done");
  assert.equal(stepEl("count").getAttribute("aria-label"), "Count, Python step, Not started");
  assert.ok(stepEl("check").classList.contains("st-working"));
  const card = document.querySelector(".wf-card");
  assert.equal(text(card.querySelector(".wf-card-title")), "Check");
  assert.match(text(card.querySelector(".wf-card-state")), /Agent step · Working/);
  assert.match(text(card.querySelector(".thread .ai")), /Looking at the report\./);
  assert.equal(byText("a", "Open the agent run", card).getAttribute("href"), "#/agents/a2/run/r1");
  assert.equal(document.querySelector(".wf-canvas").classList.contains("read"), true);
  assert.equal(document.querySelector(".wf-tools"), null);
  assert.equal(byText(".wf-run-head p", "Started from a chat"), null, "a run started here has no chat to go back to");
});

await test("picking another step shows what it answered; Stop asks the server", async () => {
  pointer("pointerdown", stepEl("read").querySelector("b"), 250, 200);
  await settle();
  assert.equal(text(document.querySelector(".wf-card-title")), "Read the notes");
  click(byText(".bar button", "Stop"));
  await settle();
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/api/workflows/runs/wr1/stop"));
});

await test("a live update repaints the states and the run's answer", async () => {
  runDetail = { ...runDetail, live: false, run: { ...runDetail.run, status: "done", endedAt: NOW + 60_000,
    steps: { ...runDetail.run.steps, check: { ...runDetail.run.steps.check, status: "done" }, count: { status: "skipped", label: "Count", kind: "python", note: "Not taken" } },
    result: { text: "## Report\nAll fine.", answer: { rel: "Workflows/Weekly report/2026-11-27 10.00/Answer.md" }, notes: ["Check did not accept the work after 3 tries."], files: [] } } };
  sources[0].emit("agents", { count: 1 });
  await settle(320);
  assert.equal(text(document.querySelector(".bar .ag-status")), "Done");
  assert.equal(stepEl("count").getAttribute("aria-label"), "Count, Python step, Skipped");
  assert.equal(text(stepEl("count").querySelector(".wf-state")), "Not taken");
  assert.equal(text(document.querySelector(".wf-run-head .notice")), "Check did not accept the work after 3 tries.");
  assert.equal(byText("a", "Open the answer").getAttribute("href"), "#/vault/Workflows/Weekly%20report/2026-11-27%2010.00/Answer.md");
  assert.ok(byText(".bar button", "Run again"));
  click(document.querySelector(".wf-card [aria-label='Close the card']"));
  assert.equal(text(document.querySelector(".wf-card-title")), "This run");
  assert.match(text(document.querySelector(".wf-answer")), /All fine\./);
});

await test("a run started from a chat links back to it", async () => {
  runDetail = { ...runDetail, run: { ...runDetail.run, chatId: "s-chat" } };
  sources[0].emit("agents", { count: 1 });
  await settle(320);
  const line = byText(".wf-run-head p", "Started from a chat");
  assert.equal(text(line), "Started from a chat. Open the chat");
  assert.equal(line.querySelector("a").getAttribute("href"), "#/chat/s-chat");
});

/* ---------- The editor ---------- */

await test("the editor opens with the canvas, the tools and the Request pill", async () => {
  await goTo("#/agents/workflows/w1/edit");
  await settle(80);
  assert.equal(document.querySelector(".wf-name").value, "Weekly report");
  assert.equal(text(byText(".bar button", "Saved")), "Saved");
  const tools = [...document.querySelectorAll(".wf-tools .wf-tool")].map((b) => b.getAttribute("aria-label"));
  assert.deepEqual(tools, ["Select (V)", "Add a step (A)", "Then (L)", "Only when (I)", "Send back (B)", "Pick one (P)", "For each task (T)"]);
  assert.equal(document.querySelector(".wf-tool[data-tool='select']").getAttribute("aria-pressed"), "true");
  // Undo, redo and Send back are whole drawings: one arrowhead joined to its curve, nothing shifted.
  const { ICONS } = await import(pathToFileURL(join(process.cwd(), "static", "js", "icons.js")).href);
  for (const name of ["undo", "redo", "sendback"]) assert.ok(ICONS[name] && !ICONS[name].includes("transform"), name);
  const shapes = (svg) => [...svg.querySelectorAll("path")].map((d) => d.getAttribute("d")).join(" | ");
  const drawn = (name) => [...ICONS[name].matchAll(/ d="([^"]+)"/g)].map((m) => m[1]).join(" | ");
  assert.equal(shapes(document.querySelector(".wf-tool[data-tool='back'] svg")), drawn("sendback"), "Send back has its own icon");
  assert.equal(shapes(document.querySelector("[aria-label='Undo'] svg")), drawn("undo"));
  assert.equal(shapes(document.querySelector("[aria-label='Redo'] svg")), drawn("redo"));
  assert.equal(text(document.querySelector(".wf-request")), "Request");
  assert.equal(document.querySelectorAll(".wf-step").length, 3);
  assert.ok(document.querySelector("[aria-label='Send back from Check to Read the notes, up to 2 times']"));
  assert.ok(document.querySelector("[aria-label='Then: Read the notes to Check']"));
  assert.equal(document.querySelector(".wf-card"), null);
});

await test("Add a step puts an agent on the canvas and opens its card", async () => {
  click(document.querySelector(".wf-tool[data-tool='add']"));
  const pop = document.querySelector(".wf-pop-add");
  assert.deepEqual([...pop.querySelectorAll(".ag-new-name")].map(text), ["Reader", "Checker", "New agent", "Python step"]);
  click(byText(".wf-pop-item", "Checker", pop));
  await settle();
  assert.equal(document.querySelectorAll(".wf-step").length, 4);
  const card = document.querySelector(".wf-card");
  assert.equal(text(card.querySelector(".faint")), "Agent step");
  assert.deepEqual([...card.querySelectorAll(".ag-tab")].map(text), ["Basics", "Advanced"]);
  assert.deepEqual([...card.querySelectorAll(".wf-card-body > .field > span:first-child")].map(text), ["Name", "Who does it", "What to do", "It answers with", "Goes next"]);
  assert.equal(card.querySelector("select[aria-label='Who does it']").value, "a2");
  assert.equal(text(card.querySelector(".wf-insert-chip")), "The request");
  click(card.querySelector("[aria-label='Insert The previous answer']"));
  assert.match(text(card.querySelector(".wf-rich")), /The request\s+The previous answer/);
  assert.equal(text(byText(".bar button", "Save")), "Save");
  assert.match(text(document.querySelector(".wf-fix")), /1 thing to fix/);
});

await test("Then links two steps by keyboard, then the tool goes back to Select", async () => {
  const added = [...document.querySelectorAll(".wf-step")].at(-1).dataset.id;
  click(document.querySelector(".wf-tool[data-tool='then']"));
  assert.equal(document.querySelector(".wf-tool[data-tool='then']").getAttribute("aria-pressed"), "true");
  assert.match(text(document.querySelector(".wf-hintline")), /Drag from one step to the step that comes next/);
  key(stepEl("count"), "Enter");
  assert.ok(stepEl("count").classList.contains("marked"));
  key(stepEl(added), "Enter");
  await settle();
  assert.equal(document.querySelector(".wf-tool[data-tool='select']").getAttribute("aria-pressed"), "true");
  const card = document.querySelector(".wf-card");
  assert.equal(text(card.querySelector(".faint")), "Then");
  assert.match(text(card.querySelector(".wf-fromto")), /Count to Checker/);
  assert.equal(byText(".wf-chip", "Always", card).getAttribute("aria-pressed"), "true");
  click(byText(".wf-chip", "When it fails", card));
  assert.equal(byText(".wf-chip", "When it fails", document.querySelector(".wf-card")).getAttribute("aria-pressed"), "true");
  assert.equal(document.querySelector(".wf-fix"), null);
});

await test("dragging from a step's handle draws a Then; drawn backwards it becomes a send back", async () => {
  // Read the notes sits at (160, 160) and the canvas pans by (40, 20): its handle is at about (400, 212).
  pointer("pointerdown", stepEl("count").querySelector(".wf-handle"), 960, 212);
  pointer("pointermove", document.querySelector(".wf-canvas"), 600, 210);
  pointer("pointerup", document.querySelector(".wf-canvas"), 260, 210);
  await settle();
  assert.match(text(document.querySelector(".toast")), /Read the notes comes before Count, so this became a send back\./);
  assert.equal(text(document.querySelector(".wf-card .wf-card-title")), "Send back");
  assert.match(text(document.querySelector(".wf-card .wf-sentence")), /When Count says it isn't right, send the work back to/);
});

await test("Only when asks for the words when the step has none, and Esc goes back to Select", async () => {
  key(document.body, "i");
  assert.equal(document.querySelector(".wf-tool[data-tool='when']").getAttribute("aria-pressed"), "true");
  key(document.body, "Escape");
  assert.equal(document.querySelector(".wf-tool[data-tool='select']").getAttribute("aria-pressed"), "true");
  const when = document.querySelector(".wf-tool[data-tool='when']");
  when.dispatchEvent(new window.MouseEvent("dblclick", { bubbles: true }));
  assert.ok(document.querySelector(".wf-tool[data-tool='when']").classList.contains("locked"));
  assert.match(text(document.querySelector(".wf-hintline")), /Esc to stop$/);
  key(stepEl("read"), "Enter");
  key(stepEl("count"), "Enter");
  await settle();
  assert.equal(document.querySelector(".wf-tool[data-tool='when']").getAttribute("aria-pressed"), "true");
  const card = document.querySelector(".wf-card");
  assert.equal(byText(".wf-chip", "Only when", card).getAttribute("aria-pressed"), "true");
  assert.match(text(card), /Read the notes answers in its own words/);
  const words = card.querySelector(".wf-word-in");
  words.value = "data, words";
  words.dispatchEvent(new window.Event("change"));
  await settle();
  assert.match(text(document.querySelector(".toast")), /Read the notes now answers with one of: data, words\./);
  assert.equal(document.querySelector(".wf-card select[aria-label='Which word']").value, "data");
  key(document.body, "Escape");
  assert.equal(document.querySelector(".wf-tool[data-tool='select']").getAttribute("aria-pressed"), "true");
});

await test("For each task draws a box round the steps picked", async () => {
  key(document.body, "t");
  pointer("pointerdown", stepEl("count").querySelector("b"), 900, 200);
  pointer("pointerup", stepEl("count").querySelector("b"), 900, 200);
  await settle();
  click(byText(".wf-hintline button", "Make the box"));
  await settle();
  assert.match(text(document.querySelector(".toast")), /This step runs once for each task on Check's list\./);
  assert.equal(text(document.querySelector(".wf-box")), "For each task on Check's list");
  assert.equal(text(document.querySelector(".wf-card .wf-card-title")), "For each task");
});

await test("Save sends the whole graph with positions; Undo takes the last change back", async () => {
  key(document.body, "s", { metaKey: true });
  await settle(60);
  assert.ok(patched);
  assert.equal(patched.name, "Weekly report");
  const graph = patched.graph;
  assert.equal(graph.nodes.length, 4);
  assert.deepEqual(graph.layout.read, { x: 160, y: 160 });
  assert.equal(Object.keys(graph.layout).length, 4);
  assert.deepEqual(graph.forEach, { list: "check", nodes: ["count"], most: 10 });
  assert.deepEqual(graph.sendBack.map((b) => [b.node, b.to]), [["check", "read"], ["count", "read"]]);
  assert.ok(graph.edges.some((e) => e.from === "read" && e.to === "count" && e.when?.field === "choice" && e.when.is === "data"));
  assert.ok(graph.edges.some((e) => e.from === "count" && e.when?.ok === false));
  assert.deepEqual(graph.nodes.find((n) => n.id === "read").answer, { fields: { choice: ["data", "words"] } });
  assert.equal(graph.nodes.find((n) => n.id === "count").agentId, undefined);
  assert.equal(text(byText(".bar button", "Saved")), "Saved");
  click(document.querySelector(".bar [aria-label='Undo']"));
  await settle();
  assert.equal(document.querySelector(".wf-box"), null);
  assert.equal(text(byText(".bar button", "Save")), "Save");
});

await test("Delete removes the selected step and Workflow settings opens its card", async () => {
  pointer("pointerdown", stepEl("count").querySelector("b"), 900, 200);
  pointer("pointerup", document.querySelector(".wf-canvas"), 900, 200);
  await settle();
  assert.equal(text(document.querySelector(".wf-card .faint")), "Python step");
  assert.deepEqual([...document.querySelectorAll(".wf-card-body > .field > span:first-child")].map(text),
    ["Name", "Python code", "Vault files", "Time limit", "It answers with", "Goes next"]);
  const reads = document.querySelector('.wf-card [aria-label="Vault files"]');
  assert.equal(reads.getAttribute("placeholder"), "Campaigns/Inputs");
  assert.equal(text(reads.closest(".field").querySelector(".hint, .s, small, p") ?? reads.closest(".field").lastChild),
    "Folders or files it may read, one per line. They are copied in under vault/, like vault/Campaigns/Inputs.");
  key(document.body, "Delete");
  await settle();
  assert.equal(stepEl("count"), null);
  click(byText(".bar button", "Workflow settings"));
  const card = document.querySelector(".wf-card");
  assert.equal(text(card.querySelector(".faint")), "Workflow settings");
  assert.match(text(card), /Vault\/Workflows\/Weekly report\/<date time>\//);
});

/* ---------- No workflows yet ---------- */

await test("with no workflows, the library shows the gallery with Blank first, and Blank opens an empty editor", async () => {
  const kept = flows;
  flows = [];
  await goTo("#/agents/workflows");
  await settle(60);
  const start = document.querySelector(".wf-start");
  assert.equal(text(start.querySelector("h2")), "No workflows yet");
  assert.equal(text(start.querySelector(".lede")), "A workflow hands a task from one step to the next: your agents, and Python. Start blank or from a template.");
  assert.equal(start.querySelector(".acts"), null);
  assert.ok(document.querySelector(".ag-wrap").classList.contains("wf-wide"));
  assert.equal(text(document.querySelector(".ag-list .ag-none")), "No workflows yet.");
  assert.deepEqual(cards().map((c) => c.dataset.slug), ["blank", "notes-to-report", "inbox-digest"]);
  assert.equal(document.querySelector(".wf-gallery").getAttribute("aria-label"), "Start a workflow");
  assert.ok(cards()[2].classList.contains("off"));
  const before = calls.length;
  click(cards()[0].querySelector("button[aria-label='Use Blank']"));
  await settle(80);
  assert.deepEqual(calls.slice(before).find((c) => c.method === "POST" && c.path === "/api/workflows").body, {});
  assert.equal(window.location.hash, "#/agents/workflows/w3/edit");
  const empty = document.querySelector(".wf-canvas > .wf-empty");
  assert.equal(empty.hidden, false);
  assert.equal(text(empty.querySelector("h2")), "An empty workflow");
  assert.equal(text(empty.querySelector(".lede")), "Press + below to add the first step: one of your agents, or Python.");
  assert.equal(document.querySelector(".wf-world .wf-empty"), null);
  assert.equal(document.querySelectorAll(".wf-step").length, 0);
  flows = kept;
});

done();
