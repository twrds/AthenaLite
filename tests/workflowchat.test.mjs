/** Workflows in chat: @ a workflow in the palette, the run as a card in the answer, its start and finish, Run again and a reload. */

import assert from "node:assert/strict";
import { baseState, calls, click, done, goTo, settle, sources, startPage, test, text } from "./_env.mjs";

const NOW = Date.now();
let sessions = [];
let lastRun = NOW - 86_400_000;

const GRAPH = {
  nodes: [
    { id: "check", kind: "python", label: "Check today", code: "print(1)" },
    { id: "write", kind: "agent", agentId: "a1", label: "Write the summary", prompt: "{{request}}" },
  ],
  edges: [{ from: "check", to: "write" }],
};

function runOf(fields = {}) {
  return {
    id: "wr1", workflowId: "w1", workflowName: "Weekly campaign report", request: "Make this week's report", status: "working",
    createdAt: NOW, endedAt: null, error: "", folder: { rel: "Workflows/Weekly campaign report/2026-12-02 19.53", display: "Vault/Workflows/Weekly campaign report/2026-12-02 19.53" },
    graph: GRAPH, tasks: [], result: {}, startedBy: "person", chatId: "s-new",
    steps: { check: { status: "working", label: "Check today", kind: "python", tries: 1 }, write: { status: "waiting", label: "Write the summary", kind: "agent", tries: 0 } },
    ...fields,
  };
}

let run = runOf();
const FLOWS = [
  { kind: "workflow", id: "w1", label: "Weekly campaign report", detail: "2 steps", at: lastRun, off: "" },
  { kind: "workflow", id: "w2", label: "Monthly report", detail: "3 steps", at: null, off: "Off" },
];

const routes = {
  "GET /api/state": () => baseState(),
  "GET /api/egress/summary": () => baseState().egress,
  "GET /api/chat/sessions": () => ({ sessions }),
  "POST /api/chat/sessions": () => {
    const session = { id: "s-new", title: "New chat", createdAt: 3, updatedAt: 3, model: null, folders: [], running: false };
    sessions = [session, ...sessions];
    return { session };
  },
  "GET /api/chat/sessions/s-new": () => ({ session: sessions.find((s) => s.id === "s-new"), messages: [] }),
  "GET /api/chat/mentions": () => ({ groups: [{ kind: "workflow", label: "Workflows", items: FLOWS }] }),
  "POST /api/chat/sessions/s-new/messages": (body) => ({ sse: [
    { type: "start", sessionId: "s-new", messageId: "u1", userMessage: { id: "u1", role: "user", text: body.text, attachments: [], at: NOW,
      references: [{ kind: "workflow", id: "w1", label: "Weekly campaign report", detail: "2 steps" }] } },
    { type: "workflow", run: runOf({ steps: { check: { status: "waiting", label: "Check today", kind: "python", tries: 0 },
      write: { status: "waiting", label: "Write the summary", kind: "agent", tries: 0 } } }), messageId: "m1" },
    { type: "done", messageId: "m1", title: "Make this week's report" },
  ] }),
  "GET /api/workflows/runs/wr1": () => ({ run, live: run.status === "working", stepRuns: [] }),
  "POST /api/workflows/runs/wr1/stop": () => ({ run }),
  "GET /api/agents": () => ({ agents: [{ id: "a1", name: "Writer" }], needs: [], templates: [], abilities: [], services: {}, skills: [], connections: [] }),
  "GET /api/chat/models": () => ({ groups: [], default: baseState().model }),
};

const { document } = await startPage({ routes, hash: "#/chat" });
await settle(60);

const composer = () => document.querySelector(".composer");
const chatBox = () => composer().querySelector(".composer-box").composerBox;
const at = () => composer().querySelector('[aria-label="Mention a file, email, chat or workflow"]');
const palette = () => composer().querySelector(".mention");
const options = () => [...palette().querySelectorAll('[role="option"]')];
const card = () => document.querySelector(".thread .wfc");

function press(target, k) {
  target.dispatchEvent(new window.KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true }));
}

async function openPalette() {
  click(at());
  await settle(60);
}

await test("the palette lists workflows, and one that is off cannot be picked", async () => {
  await openPalette();
  const group = palette().querySelector('[role="group"]');
  assert.equal(text(group.querySelector(".menu-label")), "Workflows");
  const [ready, off] = options();
  assert.equal(ready.dataset.kind, "workflow");
  assert.match(text(ready), /^Weekly campaign report2 steps · last run /);
  assert.equal(off.getAttribute("aria-disabled"), "true");
  assert.equal(text(off.querySelector(".mention-detail")), "Off");
  assert.equal(ready.getAttribute("aria-selected"), "true", "the first one that can run is chosen");
  click(off);
  await settle();
  assert.equal(composer().querySelectorAll(".composer-chips .ref-chip").length, 0);
});

await test("picking a workflow puts its chip above the message, and a second one is greyed", async () => {
  click(options()[0]);
  await settle();
  const chip = composer().querySelector(".composer-chips .ref-chip");
  assert.equal(text(chip), "Weekly campaign report");
  assert.ok(chip.classList.contains("ref-workflow"));
  assert.equal(text(document.querySelector(".hint")), "Runs the workflow with this message as its request.");
  await openPalette();
  assert.equal(options()[0].getAttribute("aria-disabled"), "true");
  assert.equal(text(options()[0].querySelector(".mention-detail")), "One workflow per message");
  click(at());
  await settle();
});

await test("sending runs it: the answer is the run's card, with the canvas, and it plays the start", async () => {
  const box = chatBox();
  box.value = "";
  box.view.dispatch(box.view.state.tr.insertText("Make this week's report"));
  composer().querySelector(".send").click();
  await settle(120);
  const sent = calls.filter((c) => c.path === "/api/chat/sessions/s-new/messages").at(-1).body;
  assert.equal(sent.text, "Make this week's report");
  assert.deepEqual(sent.references, [{ kind: "workflow", id: "w1" }]);
  assert.ok(card(), "the card is in the answer");
  assert.equal(card().getAttribute("aria-label"), "Workflow Weekly campaign report");
  assert.ok(card().classList.contains("enter"), "the start plays");
  assert.equal(text(card().querySelector(".wfc-title")), "Weekly campaign report");
  assert.equal(text(card().querySelector(".wfc-state")), "Working · step 1 of 2");
  assert.equal(text(card().querySelector(".wfc-request")), "Request Make this week's report");
  const steps = [...card().querySelectorAll(".wf-canvas .wf-step")];
  assert.equal(steps.length, 2);
  assert.deepEqual(steps.map((s) => s.style.getPropertyValue("--i")), ["0", "1"], "each step knows its place in the order");
  assert.ok(steps[0].classList.contains("st-working"));
  // The step at work shows under the canvas by itself.
  assert.equal(text(card().querySelector(".wf-card .wf-card-title")), "Check today");
  assert.match(text(card().querySelector(".wf-card-state")), /Python step · Working/);
  assert.equal(card().querySelector(".wfc-bar").getAttribute("aria-valuenow"), "0");
  assert.ok([...card().querySelectorAll(".wfc-acts button")].some((b) => text(b) === "Stop"));
  assert.equal(card().querySelector(".wfc-acts a").getAttribute("href"), "#/agents/workflows/w1/run/wr1");
  assert.match(text(card().querySelector(".wfc-facts")), /^0 of 2 done · started .* · Vault\/Workflows\/Weekly campaign report\/2026-12-02 19\.53$/);
});

await test("a wheel over the card's canvas scrolls the chat, and ctrl with the wheel still zooms", async () => {
  const canvasEl = card().querySelector(".wf-canvas");
  const plain = new window.WheelEvent("wheel", { deltaY: 120, bubbles: true, cancelable: true });
  canvasEl.dispatchEvent(plain);
  assert.equal(plain.defaultPrevented, false, "the chat scrolls");
  const zoom = new window.WheelEvent("wheel", { deltaY: -120, ctrlKey: true, bubbles: true, cancelable: true });
  canvasEl.dispatchEvent(zoom);
  assert.equal(zoom.defaultPrevented, true, "the canvas zooms");
});

await test("picking a step shows it under the canvas, and picking it again closes it", async () => {
  press(card().querySelector('.wf-step[data-id="write"]'), "Enter");
  await settle();
  assert.equal(text(card().querySelector(".wf-card .wf-card-title")), "Write the summary");
  assert.match(text(card().querySelector(".wf-card")), /It has not run yet\./);
  press(card().querySelector('.wf-step[data-id="write"]'), "Enter");
  await settle();
  assert.equal(card().querySelector(".wf-card"), null);
});

await test("Stop asks the run to stop", async () => {
  click([...card().querySelectorAll(".wfc-acts button")].find((b) => text(b) === "Stop"));
  await settle();
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/api/workflows/runs/wr1/stop"));
});

await test("a step that starts working gets its ring, and the end plays the finish with the answer", async () => {
  run = runOf({ steps: { check: { status: "done", label: "Check today", kind: "python", tries: 1, answer: "go" },
    write: { status: "working", label: "Write the summary", kind: "agent", tries: 1 } } });
  sources[0].emit("agents", { count: 1 });
  await settle(320);
  assert.equal(text(card().querySelector(".wfc-state")), "Working · step 2 of 2");
  assert.ok(card().querySelector('.wf-step[data-id="write"]').classList.contains("just"));
  run = runOf({ status: "done", endedAt: NOW + 192_000,
    steps: { check: { status: "done", label: "Check today", kind: "python", tries: 1 }, write: { status: "done", label: "Write the summary", kind: "agent", tries: 1 } },
    result: { text: "Spring Launch spent **34%** more.", files: [],
      answer: { rel: "Workflows/Weekly campaign report/2026-12-02 19.53/Answer.md", name: "Answer.md", display: "Vault/Workflows/Weekly campaign report/2026-12-02 19.53/Answer.md" } } });
  sources[0].emit("agents", { count: 1 });
  await settle(320);
  assert.ok(card().classList.contains("finish"), "the finish plays");
  assert.ok(!card().classList.contains("enter"));
  assert.equal(text(card().querySelector(".wfc-state")), "Done in 3 min");
  assert.equal(card().querySelector(".wfc-bar").getAttribute("aria-valuenow"), "2");
  assert.match(text(card().querySelector(".wfc-answer")), /The answerSpring Launch spent 34% more\./);
  assert.equal(card().querySelector(".wfc-files a").getAttribute("href").startsWith("#/vault/"), true);
  assert.ok([...card().querySelectorAll(".wfc-acts button")].some((b) => text(b) === "Run again"));
});

await test("Run again sends the message that ran it once more", async () => {
  const before = calls.filter((c) => c.path === "/api/chat/sessions/s-new/messages").length;
  click([...card().querySelectorAll(".wfc-acts button")].find((b) => text(b) === "Run again"));
  await settle(120);
  const sent = calls.filter((c) => c.path === "/api/chat/sessions/s-new/messages");
  assert.equal(sent.length, before + 1);
  assert.equal(sent.at(-1).body.text, "Make this week's report");
  assert.deepEqual(sent.at(-1).body.references, [{ kind: "workflow", id: "w1" }]);
});

await test("a saved chat shows the card as the run is, without the animations", async () => {
  run = runOf({ status: "failed", endedAt: NOW + 30_000, error: "Check today failed: exit code 1",
    steps: { check: { status: "failed", label: "Check today", kind: "python", tries: 1, error: "exit code 1" }, write: { status: "skipped", label: "Write the summary", kind: "agent", tries: 0 } } });
  const SAVED = { id: "s-wf", title: "Report", createdAt: 5, updatedAt: 5, model: null, folders: [], running: false };
  sessions = [SAVED, ...sessions];
  routes["GET /api/chat/sessions/s-wf"] = () => ({ session: SAVED, messages: [
    { id: "u1", role: "user", text: "Make this week's report", attachments: [], references: [{ kind: "workflow", id: "w1", label: "Weekly campaign report" }], at: NOW },
    { id: "m1", role: "assistant", text: "", steps: [], files: [], sources: [], notices: [], error: null, at: NOW, workflowRun: "wr1" },
  ] });
  await goTo("#/chat/s-wf");
  await settle(120);
  assert.ok(card());
  assert.ok(!card().classList.contains("enter") && !card().classList.contains("finish") && !card().classList.contains("failed-now"));
  assert.equal(text(card().querySelector(".wfc-state")), "Failed at Check today");
  assert.match(text(card().querySelector(".wfc-answer")), /Check today failed: exit code 1/);
  assert.ok(document.querySelector(".thread .msg-user .ref-chip.ref-workflow"));
});

await test("a card that grows keeps a chat read at the bottom there, and leaves one scrolled up alone", async () => {
  const observed = [];
  let grew = null;
  globalThis.ResizeObserver = class {
    constructor(fn) { grew = fn; }
    observe(el) { observed.push(el); }
    disconnect() {}
  };
  await goTo("#/chat/s-new");
  await goTo("#/chat/s-wf");
  await settle(120);
  assert.ok(observed.includes(card()), "the card is watched");
  const thread = document.querySelector(".thread");
  let height = 1000;
  Object.defineProperty(thread, "scrollHeight", { get: () => height, configurable: true });
  Object.defineProperty(thread, "clientHeight", { get: () => 400, configurable: true });
  thread.scrollTop = 600;
  thread.dispatchEvent(new window.Event("scroll"));
  height = 1500;
  grew();
  assert.equal(thread.scrollTop, 1500, "it follows the card down");
  // A jump the thread makes itself, read after the card grew, does not count as the person leaving,
  // even just after a click on a button in the thread.
  card().querySelector(".wfc-acts button").dispatchEvent(new window.MouseEvent("pointerdown", { bubbles: true }));
  thread.scrollTop = 900;
  thread.dispatchEvent(new window.Event("scroll"));
  height = 1700;
  grew();
  assert.equal(thread.scrollTop, 1700);
  thread.dispatchEvent(new window.WheelEvent("wheel", { deltaY: -200 }));
  thread.scrollTop = 200;
  thread.dispatchEvent(new window.Event("scroll"));
  height = 1900;
  grew();
  assert.equal(thread.scrollTop, 200, "a person reading above is not moved");
  delete globalThis.ResizeObserver;
});

done();
