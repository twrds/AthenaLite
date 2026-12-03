/** Home of Agents: the head sentence, Needs you, Working now with the step strip, Finished today, the Schedule card and its
 *  popover form, Pause all and Edit as cron, live updates, and old links that still land in the library and runs. */

import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { baseState, byText, calls, click, done, goTo, settle, sources, startPage, test, text } from "./_env.mjs";

const JS = join(dirname(fileURLToPath(import.meta.url)), "..", "static", "js");
const NOW = Date.now();

const agentsList = [
  { id: "a1", name: "Weekly summary", description: "Sums up the notes.", instructions: "", model: null, abilities: { vault_read: true }, mode: "auto", folders: [],
    output: { kind: "note", folder: "", to: [] }, starred: false, enabled: true, template: "", createdAt: NOW, updatedAt: NOW, lastRunAt: null, running: true,
    uses: ["Reads notes and files in the Vault"], results: "A note in Vault/Agents/Weekly summary" },
];

function homeData() {
  return {
    needs: [
      { kind: "ok", runId: "r9", agentId: "a1", agentName: "Weekly summary", task: "Sum up the week", title: "Change files outside your Vault?", detail: "~/Elsewhere/x.md", at: NOW },
      { kind: "ok", runId: "r7", agentId: "a2", agentName: "Reader", task: "Read", title: "Save Vault/Report.md?", detail: "", at: NOW,
        workflowId: "w1", workflowRunId: "wr1", workflowName: "Weekly report", step: "Read the notes" },
      { kind: "interrupted", runId: "wr7", workflowId: "w1", workflowRunId: "wr7", workflowName: "Weekly report", agentName: "Weekly report", task: "Last week",
        title: "Stopped when Project Athena closed", detail: "Last week", at: NOW },
    ],
    working: [
      { kind: "workflow", id: "wr1", workflowId: "w1", name: "Weekly report", task: "This week\nand more", status: "working", createdAt: NOW - 134_000, startedBy: "claude",
        steps: [{ id: "a", label: "Gather", status: "done" }, { id: "b", label: "Write the report", status: "working" }, { id: "c", label: "Count", status: "waiting" }],
        current: { index: 2, id: "b", label: "Write the report", now: "" } },
      { kind: "agent", id: "r5", agentId: "a1", name: "Weekly summary", task: "Read the plan", status: "working", createdAt: NOW - 48_000, startedBy: "schedule",
        now: "Reading plan.md" },
    ],
    finished: [
      { kind: "agent", id: "r1", agentId: "a1", name: "Weekly summary", task: "Last week", status: "done", endedAt: NOW - 3_600_000, startedBy: "person", error: "",
        made: { kind: "note", rel: "Agents/Weekly summary/n.md", display: "Vault/Agents/Weekly summary/n.md", label: "Open the note" } },
      { kind: "workflow", id: "wr0", workflowId: "w1", name: "Weekly report", task: "Older", status: "failed", endedAt: NOW - 7_200_000, startedBy: "schedule",
        error: "Count failed: Python exit code 1", made: null },
    ],
    schedule: {
      schedules: [
        { id: "s1", name: "Morning report", ownName: "Morning report", target: { kind: "agent", id: "a1", name: "Weekly summary", missing: false, enabled: true },
          trigger: "time", cron: "0 8 * * 1-5", words: "", after: null, task: "Sum up yesterday", output: "own", enabled: true, when: "Weekdays at 08:00",
          next: NOW + 3 * 3_600_000, lastAt: null, lastStatus: "", lastRun: null, createdAt: NOW },
        { id: "s2", name: "Inbox helper", ownName: "", target: { kind: "agent", id: "a2", name: "Inbox helper", missing: false, enabled: true },
          trigger: "mail", cron: "", words: "invoice", after: null, task: "File it", output: "note", enabled: false, when: "When an email mentions invoice",
          next: null, lastAt: null, lastStatus: "", lastRun: null, createdAt: NOW },
        { id: "s3", name: "Weekly report", ownName: "", target: { kind: "workflow", id: "w1", name: "Weekly report", missing: false, enabled: true },
          trigger: "run", cron: "", words: "", after: { kind: "agent", id: "a1", name: "Weekly summary" }, task: "Write it up", output: "own", enabled: true,
          when: "When Weekly summary finishes", next: null, lastAt: NOW, lastStatus: "Held back: runs were starting each other over and over.", lastRun: null, createdAt: NOW },
      ],
      paused: false,
      next: { id: "s1", name: "Morning report", at: NOW + 3 * 3_600_000 },
    },
    targets: {
      agents: [{ id: "a1", name: "Weekly summary", enabled: true, results: "A note in Vault/Agents/Weekly summary" },
        { id: "a2", name: "Inbox helper", enabled: false, results: "Shown in the run" }],
      workflows: [{ id: "w1", name: "Weekly report", enabled: true, results: "Answer.md in its run folder" }],
    },
    mail: true,
  };
}

let home = homeData();

const routes = {
  "GET /api/state": () => baseState(),
  "GET /api/egress/summary": () => baseState().egress,
  "GET /api/chat/sessions": () => ({ sessions: [] }),
  "GET /api/home": () => home,
  "POST /api/agents/runs/r9/answer": () => ({ ok: true }),
  "POST /api/workflows/runs/wr1/stop": () => ({ run: {} }),
  "POST /api/schedules": (body) => ({ schedule: { id: "s9", ...body } }),
  "PATCH /api/schedules/s1": (body) => ({ schedule: { id: "s1", ...body } }),
  "PATCH /api/schedules/s2": (body) => ({ schedule: { id: "s2", ...body } }),
  "POST /api/schedules/s1/run": () => ({ run: { kind: "agent", id: "r10" } }),
  "POST /api/schedules/pause": (body) => {
    home = { ...home, schedule: { ...home.schedule, paused: body.paused, next: body.paused ? null : home.schedule.next } };
    return home.schedule;
  },
  "GET /api/agents": () => ({ agents: agentsList, needs: [], templates: [], abilities: [], services: { vault: true, mail: true, calendar: false } }),
  "GET /api/agents/a1": () => ({ agent: agentsList[0], runs: [] }),
  "GET /api/agents/runs/r5": () => ({ run: { id: "r5", agentId: "a1", agentName: "Weekly summary", sessionId: "s5", task: "Read the plan", status: "done", createdAt: NOW,
    endedAt: NOW, error: "", pending: null, result: {}, startedBy: "schedule" }, messages: [], live: false }),
  "GET /api/workflows": () => ({ workflows: [], needs: [], examples: [], services: { vault: true }, inserts: {} }),
};

const { document } = await startPage({ routes, hash: "#/agents" });
await settle(80);
const H = await import(pathToFileURL(join(JS, "views", "agentshome.js")).href);
const { clockTime } = await import(pathToFileURL(join(JS, "dom.js")).href);

const pop = () => document.querySelector(".hm-pop");
const lastCall = (method, path) => calls.filter((c) => c.method === method && c.path === path).at(-1);

await test("#/agents opens Home: one sentence and the way to the library", () => {
  assert.equal(text(document.querySelector(".hm-head h1")), "Agents and workflows");
  assert.equal(text(document.querySelector(".hm-sentence")), "2 working now. 3 need you.");
  const all = byText(".hm-head a.btn", "All agents and workflows");
  assert.equal(all.getAttribute("href"), "#/agents/library");
  assert.equal(document.title, "Agents · Project Athena");
  const order = [...document.querySelectorAll(".hm-main > section h3")].map(text);
  assert.deepEqual(order, ["Needs you", "Working now", "Finished today"]);
  assert.equal(text(document.querySelector(".hm-side h3")), "Schedule");
});

await test("Needs you is answered in place, and an interrupted workflow offers Run again", async () => {
  const card = document.querySelector(".hm-main .need[data-run='r9']");
  assert.equal(text(card.querySelector(".need-title")), "Change files outside your Vault?");
  assert.equal(text(card.querySelector(".faint")), "Weekly summary · Sum up the week");
  assert.equal(byText("a", "Open the run", card).getAttribute("href"), "#/agents/a1/run/r9");
  const step = document.querySelector(".hm-main .need[data-run='r7']");
  assert.equal(text(step.querySelector(".faint")), "Weekly report · Read the notes", "a workflow step names its workflow and step");
  assert.equal(byText("a", "Open the run", step).getAttribute("href"), "#/agents/workflows/w1/run/wr1");
  const stopped = document.querySelector(".need[data-run='wr7']");
  assert.ok(byText("button", "Run again", stopped) && byText("button", "Put away", stopped));
  assert.equal(byText("a", "Open the run", stopped).getAttribute("href"), "#/agents/workflows/w1/run/wr7");
  click(byText("button", "Allow", card));
  await settle();
  assert.deepEqual(lastCall("POST", "/api/agents/runs/r9/answer").body, { allow: true });
  assert.equal(document.querySelector(".need[data-run='r9']"), null);
});

await test("Working now: a workflow shows a strip per step and the step it is on, an agent what it is doing", () => {
  const rows = [...document.querySelectorAll(".hm-working .hm-run")];
  assert.deepEqual(rows.map((r) => r.dataset.run), ["wr1", "r5"]);
  const flow = rows[0];
  assert.equal(text(flow.querySelector(".hm-name")), "Weekly report");
  assert.equal(text(flow.querySelector(".hm-run-name .faint")), "Workflow · started by Claude");
  assert.equal(text(flow.querySelector(".hm-task")), "This week");
  assert.deepEqual([...flow.querySelectorAll(".hm-seg")].map((s) => s.className), ["hm-seg done", "hm-seg working", "hm-seg waiting"]);
  assert.equal(flow.querySelector(".hm-strip").getAttribute("aria-label"), "Step 1, Gather: done. Step 2, Write the report: working. Step 3, Count: not started");
  assert.equal(text(flow.querySelector(".hm-now-text")), "Step 2 of 3 · Write the report");
  assert.equal(flow.querySelector(".hm-run-link").getAttribute("href"), "#/agents/workflows/w1/run/wr1");
  assert.match(text(flow.querySelector(".hm-elapsed")), /^2:1\d$/);
  const agent = rows[1];
  assert.equal(text(agent.querySelector(".hm-run-name .faint")), "Agent · on a schedule");
  assert.equal(text(agent.querySelector(".hm-now-text")), "Reading plan.md");
  assert.equal(agent.querySelector(".hm-run-link").getAttribute("href"), "#/agents/a1/run/r5");
  assert.match(text(agent.querySelector(".hm-elapsed")), /^0:4\d$/);
});

await test("Stop stops the run", async () => {
  click(document.querySelector("[aria-label='Stop Weekly report']"));
  await settle();
  assert.ok(lastCall("POST", "/api/workflows/runs/wr1/stop"));
});

await test("Finished today: the outcome and a link to what it made", () => {
  const rows = [...document.querySelectorAll(".hm-finished .hm-done")];
  assert.equal(rows.length, 2);
  assert.equal(rows[0].querySelector(".hm-mark").getAttribute("aria-label"), "Done");
  assert.equal(text(rows[0].querySelector(".hm-time")), clockTime(NOW - 3_600_000));
  assert.equal(byText("a", "Open the note", rows[0]).getAttribute("href"), "#/vault/Agents/Weekly%20summary/n.md");
  assert.equal(rows[1].querySelector(".hm-mark").getAttribute("aria-label"), "Failed");
  assert.equal(text(rows[1].querySelector(".hm-task")), "Count failed: Python exit code 1");
  assert.equal(byText("a", "See why", rows[1]).getAttribute("href"), "#/agents/workflows/w1/run/wr0");
});

await test("the Schedule card lists what runs, when, a switch each, and what is next", async () => {
  const rows = [...document.querySelectorAll(".hm-srow")];
  assert.deepEqual(rows.map((r) => text(r.querySelector(".hm-sname"))), ["Morning report", "Inbox helper", "Weekly report"]);
  assert.equal(text(rows[0].querySelector(".hm-swhen")), `Weekdays at ${clockTime(new Date(2026, 0, 5, 8, 0).getTime())} · Weekly summary`);
  assert.equal(text(rows[1].querySelector(".hm-swhen")), "When an email mentions invoice");
  assert.equal(text(rows[2].querySelector(".hm-swhen")), "When Weekly summary finishes");
  assert.equal(text(rows[2].querySelector(".hm-snote")), "Held back: runs were starting each other over and over.");
  assert.ok(rows[1].classList.contains("off"));
  assert.equal(rows[1].querySelector(".switch").getAttribute("aria-checked"), "false");
  assert.match(text(document.querySelector(".hm-next")), /^Next: Morning report, (in \d+ minutes|today at .+|tomorrow at .+)$/);
  click(rows[0].querySelector(".switch"));
  await settle();
  assert.deepEqual(lastCall("PATCH", "/api/schedules/s1").body, { enabled: false });
});

await test("+ opens the form: what runs, when, what it works on, where results go", async () => {
  click(document.querySelector("[aria-label='Add to the schedule']"));
  await settle();
  const form = pop();
  assert.equal(text(form.querySelector(".hm-pop-title")), "Add to the schedule");
  const labels = [...form.querySelectorAll(":scope > .field > span:first-child")].map(text);
  assert.deepEqual(labels, ["Run", "When", "What it should work on", "Where results go", "Name"]);
  const run = form.querySelector("select[aria-label='Run']");
  assert.deepEqual([...run.querySelectorAll("optgroup")].map((g) => g.label), ["Agents", "Workflows"]);
  assert.deepEqual([...run.options].map((o) => o.textContent), ["Weekly summary", "Inbox helper (off)", "Weekly report"]);
  assert.deepEqual([...form.querySelectorAll(".hm-chip")].map(text), ["Every day", "Weekdays", "One day a week", "Once a month", "An email arrives", "A run finishes"]);
  assert.equal(text(form.querySelector(".hm-chip[aria-pressed='true']")), "Weekdays");
  assert.match(text(form), /A note in Vault\/Agents\/Weekly summary\./);
  assert.match(text(form), /Steps that need your OK wait under Needs you\./);
  click(byText(".hm-chip", "One day a week", form));
  const day = form.querySelector("select[aria-label='Day']");
  day.value = "3";
  day.dispatchEvent(new window.Event("change"));
  const time = form.querySelector("input[aria-label='Time']");
  time.value = "07:30";
  time.dispatchEvent(new window.Event("change"));
  const task = form.querySelector("textarea[aria-label='What it should work on']");
  task.value = "Sum up the week's notes";
  task.dispatchEvent(new window.Event("input"));
  click(byText(".seg button", "A note in the Vault", form));
  form.dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(60);
  assert.deepEqual(lastCall("POST", "/api/schedules").body, {
    name: "", target: { kind: "agent", id: "a1" }, trigger: "time", cron: "30 7 * * 3", words: "", after: null, task: "Sum up the week's notes",
    output: "note", enabled: true,
  });
  assert.equal(pop(), null);
  assert.equal(text(document.querySelector(".toast")), "Added to the schedule.");
});

await test("an email arriving, a run finishing, and Edit as cron", async () => {
  click(document.querySelector("[aria-label='Add to the schedule']"));
  await settle();
  let form = pop();
  const run = form.querySelector("select[aria-label='Run']");
  run.value = "workflow:w1";
  run.dispatchEvent(new window.Event("change"));
  form = pop();
  assert.equal(text(form.querySelector(".hm-out-hint")), "Answer.md in its run folder.");
  click(byText(".hm-chip", "An email arrives", form));
  const words = form.querySelector("input[aria-label='Only when it mentions']");
  assert.match(text(form), /Any of these words\. Leave it empty for every email\./);
  words.value = "invoice, receipt";
  words.dispatchEvent(new window.Event("input"));
  assert.equal(byText(".hm-link", "Edit as cron", form), null);
  click(byText(".hm-chip", "A run finishes", form));
  const after = form.querySelector("select[aria-label='After']");
  assert.deepEqual([...after.options].map((o) => o.value), ["agent:a1", "agent:a2"]);
  after.value = "agent:a2";
  after.dispatchEvent(new window.Event("change"));
  click(byText(".hm-chip", "Every day", form));
  click(byText(".hm-link", "Edit as cron", form));
  const cronInput = form.querySelector("input[aria-label='Cron']");
  assert.equal(cronInput.value, "0 8 * * *");
  assert.equal(text(form.querySelector(".hm-echo")), `Every day at ${clockTime(new Date(2026, 0, 5, 8, 0).getTime())}`);
  cronInput.value = "*/15 9-17 * * 1-5";
  cronInput.dispatchEvent(new window.Event("input"));
  assert.equal(text(form.querySelector(".hm-echo")), "Used as written, in this computer's time.");
  const task = form.querySelector("textarea");
  task.value = "Check the queue";
  task.dispatchEvent(new window.Event("input"));
  form.dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(60);
  const body = lastCall("POST", "/api/schedules").body;
  assert.deepEqual([body.target, body.trigger, body.cron, body.words, body.after], [{ kind: "workflow", id: "w1" }, "time", "*/15 9-17 * * 1-5", "", null]);
});

await test("a row opens its schedule to edit, with Run now and Delete", async () => {
  click(document.querySelector("[aria-label='Edit Morning report']"));
  await settle();
  const form = pop();
  assert.equal(text(form.querySelector(".hm-pop-title")), "Edit Morning report");
  assert.equal(text(form.querySelector(".hm-chip[aria-pressed='true']")), "Weekdays");
  assert.equal(form.querySelector("input[aria-label='Time']").value, "08:00");
  assert.equal(form.querySelector("textarea").value, "Sum up yesterday");
  assert.ok(byText("button", "Run now", form) && byText("button", "Delete", form));
  const name = form.querySelector("input[aria-label='Name']");
  name.value = "Morning notes";
  name.dispatchEvent(new window.Event("input"));
  assert.equal(byText("button", "Save", form).getAttribute("type"), "submit");
  form.dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(60);
  const body = lastCall("PATCH", "/api/schedules/s1").body;
  assert.equal(body.name, "Morning notes");
  assert.equal(body.cron, "0 8 * * 1-5");
  click(document.querySelector("[aria-label='Edit Morning report']"));
  await settle();
  click(byText("button", "Run now", pop()));
  await settle(60);
  assert.ok(lastCall("POST", "/api/schedules/s1/run"));
  assert.equal(text(document.querySelector(".toast")), "Morning report started.");
});

await test("a live update waits while the form is open, then shows", async () => {
  click(document.querySelector("[aria-label='Add to the schedule']"));
  await settle();
  const before = calls.filter((c) => c.path === "/api/home").length;
  home = { ...home, working: [] };
  sources[0].emit("agents", { count: 1 });
  await settle(300);
  assert.equal(calls.filter((c) => c.path === "/api/home").length, before);
  assert.ok(pop());
  click(byText("button", "Cancel", pop()));
  await settle(80);
  assert.equal(pop(), null);
  assert.equal(calls.filter((c) => c.path === "/api/home").length, before + 1);
  assert.equal(text(document.querySelector(".hm-sentence")), "Nothing working right now. 3 need you.");
  assert.equal(text(document.querySelector(".hm-working .hm-quiet")), "Runs show here while they work.");
});

await test("the card's menu pauses everything and offers Edit as cron", async () => {
  click(document.querySelector("[aria-label='More for the schedule']"));
  const menu = document.querySelector(".hm-sched .menu");
  assert.deepEqual([...menu.querySelectorAll(".menu-item")].map(text), ["Pause all", "Edit as cron"]);
  click(byText(".menu-item", "Pause all", menu));
  await settle(80);
  assert.deepEqual(lastCall("POST", "/api/schedules/pause").body, { paused: true });
  assert.equal(text(document.querySelector(".hm-paused span")), "Paused. Nothing runs on its own until you resume.");
  assert.equal(document.querySelector(".hm-next"), null);
  click(document.querySelector("[aria-label='More for the schedule']"));
  assert.ok(byText(".hm-sched .menu-item", "Resume all"));
  click(byText(".hm-sched .menu-item", "Edit as cron"));
  await settle();
  assert.ok(pop().querySelector("input[aria-label='Cron']"));
  assert.equal(pop().querySelector(".hm-chips"), null);
  click(byText("button", "Cancel", pop()));
  click(byText(".hm-paused button", "Resume"));
  await settle(80);
  assert.deepEqual(lastCall("POST", "/api/schedules/pause").body, { paused: false });
  assert.equal(document.querySelector(".hm-paused"), null);
});

await test("the words and the cron the page works out", () => {
  assert.equal(H.headSentence(0, 0), "Nothing working right now.");
  assert.equal(H.headSentence(2, 1), "2 working now. 1 needs you.");
  assert.equal(H.elapsed(48_000), "0:48");
  assert.equal(H.elapsed(3_909_000), "1:05:09");
  assert.equal(H.stepLine({ steps: [{}, {}, {}], current: { index: 2, label: "Write the report", now: "Waiting for you" } }), "Step 2 of 3 · Write the report · Waiting for you");
  assert.equal(H.stepLine({ steps: [{ status: "done" }, { status: "waiting" }], current: null }), "1 of 2 steps done");
  const base = { target: { kind: "agent", id: "a1" } };
  for (const [expr, when] of [["0 8 * * *", "daily"], ["0 9 * * 1-5", "weekdays"], ["15 7 * * 3", "weekly"], ["0 6 12 * *", "monthly"]]) {
    const d = H.draftOf({ ...base, trigger: "time", cron: expr });
    assert.equal(d.when, when);
    assert.equal(H.cronOf(d), expr);
  }
  assert.equal(H.draftOf({ ...base, trigger: "time", cron: "0 */2 * * *" }).asCron, true);
  assert.equal(H.draftOf({ ...base, trigger: "time", cron: "0 6 30 * *" }).asCron, true);
  assert.equal(H.whenText({ trigger: "time", cron: "0 18 1 * *" }), `On the 1st of each month at ${clockTime(new Date(2026, 0, 5, 18, 0).getTime())}`);
  assert.equal(H.whenText({ trigger: "time", cron: "0 7 * * 1" }), `Mondays at ${clockTime(new Date(2026, 0, 5, 7, 0).getTime())}`);
  assert.equal(H.nextWords(NOW + 5 * 60_000, NOW), "in 5 minutes");
});

await test("old links still land: the library, an agent, a run and the workflows side", async () => {
  await goTo("#/agents/library");
  await settle(80);
  assert.equal(text(document.querySelector(".bar h1")), "Agents");
  assert.equal(window.location.hash, "#/agents/a1");
  assert.equal(byText(".ag-kind-btn", "Agents").getAttribute("href"), "#/agents/library");
  await goTo("#/agents/a1/run/r5");
  await settle(80);
  assert.equal(text(document.querySelector(".bar h1")), "Weekly summary");
  await goTo("#/agents/workflows");
  await settle(80);
  assert.equal(text(document.querySelector(".bar h1")), "Workflows");
  assert.equal(byText(".ag-kind-btn", "Workflows").getAttribute("aria-current"), "page");
  await goTo("#/agents");
  await settle(80);
  assert.equal(text(document.querySelector(".hm-head h1")), "Agents and workflows");
});

done();
