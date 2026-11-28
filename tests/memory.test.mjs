/** Memory: Settings, Memory (About you, Terms with import, Notes, Removed, the switches), the lines under an
 *  answer (Used memory, Saved and Learned with Undo, live lines from a review), "Don't use memory in this chat",
 *  an agent's Memory group and what a run learned, and the welcome page's "About your work". */

import assert from "node:assert/strict";
import { baseState, byText, calls, click, done, goTo, settle, sources, startPage, test, text } from "./_env.mjs";

const NOV12 = new Date(2026, 10, 12, 10).getTime();
const NOW = Date.now();

let store = {};
let hasVault = true;
function reset() {
  store = {
    about: [
      { id: "a1", kind: "about", text: "My name is Sam Okafor.", source: "you", created: NOV12, used: 4, session: "" },
      { id: "a2", kind: "about", text: "I run the office at Harbor Electric.", source: "learned", session: "s-mem", created: NOV12, used: 1 },
    ],
    terms: [
      { id: "t1", kind: "terms", term: "Callout", meaning: "an unplanned visit, billed by the hour.", also: ["call-out"], text: "**Callout**: an unplanned visit, billed by the hour. Also: call-out", source: "import", created: NOV12, used: 0 },
      { id: "t2", kind: "terms", term: "PO", meaning: "purchase order.", also: [], text: "**PO**: purchase order.", source: "you", created: NOV12, used: 2 },
    ],
    notes: [{ id: "n1", kind: "notes", text: "Weekly reports go in Reports/2026.", source: "file", created: null, used: 0 }],
    removed: [{ id: "r1", kind: "notes", agent: "", text: "Invoices go to Mira.", removedOn: "2026-11-20" }],
    settings: { use: true, learn: true, every: 6 },
  };
}
reset();

const listing = (url) => {
  if (!hasVault) return { vault: false, settings: store.settings };
  if (url?.searchParams.get("agent")) {
    return { vault: true, agent: [{ id: "g1", kind: "agent", text: "Sales figures are in Sales/2026.", source: "agent", created: NOV12, used: 1 }], settings: store.settings };
  }
  return { vault: true, folder: "Memory", about: store.about, terms: store.terms, notes: store.notes, removed: store.removed,
    aboutSent: store.about.length, aboutChars: store.about.reduce((n, l) => n + l.text.length, 0), aboutBudget: 1500,
    termsWhole: true, settings: store.settings };
};

const answerTurn = {
  id: "m2", role: "assistant", text: "Here is the write-up.", steps: [], files: [], sources: [], notices: [], error: null, at: NOW,
  memory: {
    used: [
      { id: "t1", kind: "terms", term: "Callout", meaning: "an unplanned visit, billed by the hour.", text: "**Callout**: ..." },
      { id: "t2", kind: "terms", term: "PO", meaning: "purchase order.", text: "**PO**: purchase order." },
      { id: "a1", kind: "about", text: "My name is Sam Okafor." },
    ],
    saved: [
      { id: "t3", kind: "terms", action: "saved", text: "**Snag**: a defect found at handover. Also: snags", messageId: "m2" },
      { id: "a3", kind: "about", action: "saved", learned: true, text: "I like short answers.", messageId: "m2" },
    ],
  },
};
let session = { id: "s-mem", title: "Callout write-up", createdAt: 1, updatedAt: 2, model: null, folders: [], running: false, memory: true };

const base = {
  "GET /api/state": () => baseState(),
  "GET /api/egress/summary": () => baseState().egress,
  "GET /api/chat/sessions": () => ({ sessions: [session] }),
  "GET /api/chat/models": () => ({ groups: [], default: baseState().model }),
  "GET /api/memory": (_, url) => listing(url),
  "POST /api/memory/lines": (body) => {
    const line = { id: `x${calls.length}`, kind: body.kind, text: body.text || `**${body.term}**: ${body.meaning}`, term: body.term, meaning: body.meaning, also: [], source: "you", created: NOW, used: 0 };
    store[body.kind] = [...store[body.kind], line];
    return { saved: line };
  },
  "POST /api/memory/import/preview": () => ({ terms: [{ term: "PO", meaning: "purchase order, ours start HB-", also: [], exists: true },
    { term: "First fix", meaning: "cables in before plastering", also: [], exists: false }] }),
  "POST /api/memory/import": (body) => ({ result: { added: 1, changed: body.terms.length - 1, skipped: 0 } }),
  "POST /api/memory/undo": () => ({ ok: true }),
  "PATCH /api/prefs": (body) => {
    if ("memoryLearn" in body) store.settings.learn = body.memoryLearn;
    if ("memoryUse" in body) store.settings.use = body.memoryUse;
    if ("memoryEvery" in body) store.settings.every = body.memoryEvery;
    return body;
  },
  "GET /api/chat/sessions/s-mem": () => ({ session, messages: [
    { id: "m1", role: "user", text: "Write up the callout for the PO file.", attachments: [], references: [], at: NOW }, answerTurn] }),
  "PATCH /api/chat/sessions/s-mem": (body) => { session = { ...session, memory: body.memory }; return { session }; },
  "POST /api/memory/welcome": () => ({ saved: [] }),
  "POST /api/setup/done": () => ({ ok: true }),
};
// Paths with an id in them.
const routes = new Proxy(base, {
  get(target, key) {
    if (key in target) return target[key];
    const [method, path] = String(key).split(" ");
    let found = /^\/api\/memory\/lines\/(\w+)\/(\w+)$/.exec(path ?? "");
    if (found && method === "PATCH") return (body) => ({ line: { id: found[2], kind: found[1], ...body } });
    if (found && method === "DELETE") {
      return () => {
        const kind = found[1];
        const line = (store[kind] ?? []).find((l) => l.id === found[2]);
        store[kind] = (store[kind] ?? []).filter((l) => l.id !== found[2]);
        if (line) store.removed = [{ id: `r-${line.id}`, kind, agent: "", text: line.text, removedOn: "2026-11-28" }, ...store.removed];
        return { removed: line };
      };
    }
    found = /^\/api\/memory\/removed\/([\w-]+)\/restore$/.exec(path ?? "");
    if (found && method === "POST") return () => { store.removed = store.removed.filter((r) => r.id !== found[1]); return { saved: {} }; };
    return undefined;
  },
});

const { document } = await startPage({ routes, hash: "#/settings/memory" });
await settle(40);
const pane = () => document.querySelector(".spane");
const M = await import(new URL("../static/js/views/memory.js", import.meta.url).href);
const lastCall = (method, path) => calls.filter((c) => c.method === method && c.path === path).at(-1);
const tab = (label) => byText(".mem-tabs .seg button", label);
/** The visible pieces of a memory line, in order: "Saved to memory:", the line, "Undo", "Edit". */
const parts = (node) => [...node.children].map(text).filter(Boolean);

await test("Settings, Memory: two switches, the four lists, and where the files are", () => {
  assert.equal(text(pane().querySelector("h1")), "Memory");
  assert.equal(text(pane().querySelector(".lede")), "What Athena keeps about you and your work, as files in Vault/Memory.");
  assert.match(text(pane()), /Use memory\s*Chats and agents get what fits the question\./);
  assert.match(text(pane()), /Learn from chats\s*Saves facts and terms you mention\. Each one shows in the chat, with Undo\./);
  assert.deepEqual([...document.querySelectorAll(".mem-tabs .seg button")].map(text), ["About you 2", "Terms 2", "Notes 1", "Removed"]);
  assert.equal(tab("About you").getAttribute("aria-pressed"), "true");
  assert.equal(pane().querySelector(".mem-open").getAttribute("href"), "#/vault/Memory/About%20me.md");
  const rows = [...pane().querySelectorAll(".mem-row")];
  assert.deepEqual(rows.map((r) => text(r.querySelector(".t"))), ["My name is Sam Okafor.", "I run the office at Harbor Electric."]);
  assert.equal(text(rows[0].querySelector(".s")), "You, Nov 12 · used 4 times");
  assert.equal(text(rows[1].querySelector(".s")), "Learned in a chat, Nov 12 · used 1 time");
  assert.equal(rows[1].querySelector(".s a").getAttribute("href"), "#/chat/s-mem", "the chat it came from is a link");
  assert.equal(text(pane().querySelector(".mem-foot")), "Sent with every chat: 2 lines, 58 of 1,500 characters.");
  assert.equal(pane().querySelector("select[aria-label='Look back over a chat every']"), null, "how often is an advanced setting");
});

await test("About you: add, edit and delete a line", async () => {
  const add = pane().querySelector("input[aria-label='Add a line about you']");
  add.value = "I work in Eastern time.";
  click(byText(".mem-add button", "Add"));
  await settle(40);
  assert.deepEqual(lastCall("POST", "/api/memory/lines").body, { kind: "about", text: "I work in Eastern time." });
  assert.ok(byText(".mem-row .t", "I work in Eastern time."));
  click(pane().querySelector("button[aria-label='Edit: My name is Sam Okafor.']"));
  await settle();
  const input = pane().querySelector(".mem-edit input");
  assert.equal(input.value, "My name is Sam Okafor.");
  input.value = "My name is Sam Okafor, Sam for short.";
  click(byText(".mem-edit button", "Save"));
  await settle(40);
  assert.deepEqual(lastCall("PATCH", "/api/memory/lines/about/a1").body, { text: "My name is Sam Okafor, Sam for short." });
  click(pane().querySelector("button[aria-label='Delete: I run the office at Harbor Electric.']"));
  await settle(40);
  assert.ok(calls.some((c) => c.method === "DELETE" && c.path === "/api/memory/lines/about/a2"));
  assert.equal(text(document.querySelector(".toast")), "Moved to Removed.");
  assert.equal(byText(".mem-row .t", "Harbor Electric"), null);
});

await test("Terms: the word, what it means and other spellings, add and edit", async () => {
  click(tab("Terms"));
  await settle();
  assert.equal(pane().querySelector(".mem-open").getAttribute("href"), "#/vault/Memory/Terms.md");
  const rows = [...pane().querySelectorAll(".srow.term")];
  assert.deepEqual(rows.map((r) => text(r.querySelector(".name"))), ["Callout", "PO"]);
  assert.equal(text(rows[0].querySelector(".also")), "Also: call-out");
  assert.equal(text(rows[0].querySelector(".t")), "an unplanned visit, billed by the hour.");
  assert.equal(text(rows[0].querySelector(".s")), "Imported, Nov 12");
  assert.match(text(pane().querySelector(".mem-foot")), /^All 2 terms go with every chat while the list is short\./);
  const add = pane().querySelector(".term-add");
  add.querySelector("input[aria-label='Term']").value = "Snag";
  add.querySelector("input[aria-label='What it means']").value = "a defect found at handover";
  click(byText(".term-add button", "Add"));
  await settle(40);
  assert.deepEqual(lastCall("POST", "/api/memory/lines").body, { kind: "terms", term: "Snag", meaning: "a defect found at handover" });
  click(pane().querySelector("button[aria-label='Edit: Callout']"));
  await settle();
  const form = pane().querySelector(".term-edit");
  assert.equal(form.querySelector("input[aria-label='Other spellings']").value, "call-out");
  form.querySelector("input[aria-label='Other spellings']").value = "call-out, call out";
  click(byText(".term-edit button", "Save"));
  await settle(40);
  assert.deepEqual(lastCall("PATCH", "/api/memory/lines/terms/t1").body, { term: "Callout", meaning: "an unplanned visit, billed by the hour.", also: ["call-out", "call out"] });
});

await test("Terms: import a pasted list, see what it holds, then add it", async () => {
  click(byText(".mem-foot button", "Import a list"));
  await settle();
  const box = pane().querySelector(".mem-import");
  box.querySelector("textarea").value = "PO: purchase order, ours start HB-\nFirst fix: cables in before plastering";
  assert.ok(byText(".mem-import button", "Pick a CSV or Excel file"));
  click(byText(".mem-import button", "Read the list"));
  await settle(40);
  assert.deepEqual(lastCall("POST", "/api/memory/import/preview").body, { text: "PO: purchase order, ours start HB-\nFirst fix: cables in before plastering" });
  const preview = pane().querySelector(".mem-import");
  assert.match(text(preview), /2 terms found\s*1 new term; 1 term already here will be replaced\./);
  assert.deepEqual([...preview.querySelectorAll(".mem-import-row .chip")].map(text), ["Replaces"]);
  click(byText(".mem-import button", "Add 2 terms"));
  await settle(40);
  assert.equal(lastCall("POST", "/api/memory/import").body.terms.length, 2);
  assert.equal(text(document.querySelector(".toast")), "Added 1, replaced 1.");
  assert.equal(pane().querySelector(".mem-import"), null);
});

await test("Notes and Removed: a note written in the file, and Restore", async () => {
  click(tab("Notes"));
  await settle();
  const row = pane().querySelector(".mem-row");
  assert.equal(text(row.querySelector(".s")), "Written in the file");
  assert.equal(text(pane().querySelector(".mem-foot")), "Chats get the notes that fit the question, up to 6.");
  click(tab("Removed"));
  await settle();
  const removed = [...pane().querySelectorAll(".mem-row")];
  assert.equal(text(removed.at(-1).querySelector(".t")), "Invoices go to Mira.");
  assert.equal(text(removed.at(-1).querySelector(".s")), "Notes, removed Nov 20");
  click(removed.at(-1).querySelector("button"));
  await settle(40);
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/api/memory/removed/r1/restore"));
  assert.equal(text(document.querySelector(".toast")), "Restored.");
});

await test("the switches: learning off, memory off turns learning off too, and how often in advanced", async () => {
  click(pane().querySelector("[role='switch'][aria-label='Learn from chats']"));
  await settle(40);
  assert.deepEqual(lastCall("PATCH", "/api/prefs").body, { memoryLearn: false });
  click(pane().querySelector("[role='switch'][aria-label='Learn from chats']"));
  await settle(40);
  click(pane().querySelector("[role='switch'][aria-label='Use memory']"));
  await settle(40);
  assert.deepEqual(lastCall("PATCH", "/api/prefs").body, { memoryUse: false });
  const learn = pane().querySelector("[role='switch'][aria-label='Learn from chats']");
  assert.equal(learn.disabled, true);
  assert.equal(learn.getAttribute("aria-checked"), "false");
  click(pane().querySelector("[role='switch'][aria-label='Use memory']"));
  await settle(40);
  localStorage.setItem("athena-lite-advanced", "1");
  await goTo("#/settings/models");
  await goTo("#/settings/memory");
  await settle(40);
  const every = pane().querySelector("select[aria-label='Look back over a chat every']");
  assert.deepEqual([...every.options].map(text), ["3 messages", "6 messages", "10 messages", "20 messages"]);
  assert.equal(every.value, "6");
  every.value = "10";
  every.dispatchEvent(new window.Event("change"));
  await settle(40);
  assert.deepEqual(lastCall("PATCH", "/api/prefs").body, { memoryEvery: 10 });
  localStorage.setItem("athena-lite-advanced", "0");
});

await test("with no Vault, the page says where memory lives", async () => {
  hasVault = false;
  await goTo("#/settings/models");
  await goTo("#/settings/memory");
  await settle(40);
  assert.match(text(pane()), /Memory lives in the Vault\s*Choose a Vault first\. Memory is kept there as files you can read\./);
  assert.equal(byText(".spane a.btn", "Settings, General").getAttribute("href"), "#/settings/general");
  hasVault = true;
});

/* ---------- In chat ---------- */

await test("an answer says what memory it used, opened on a click", async () => {
  await goTo("#/chat/s-mem");
  await settle(60);
  const answer = document.querySelector(".ai");
  const used = answer.querySelector(".mem-used-line");
  assert.deepEqual(parts(used), ["Used memory:", "Callout, PO and 1 line about you"]);
  const open = used.querySelector("button");
  assert.equal(open.getAttribute("aria-expanded"), "false");
  click(open);
  await settle();
  const items = [...document.querySelectorAll(".ai .mem-used li")].map(parts);
  assert.deepEqual(items, [["Terms", "Callout: an unplanned visit, billed by the hour."], ["Terms", "PO: purchase order."], ["About you", "My name is Sam Okafor."]]);
  assert.equal(document.querySelector(".ai .mem-used-line button").getAttribute("aria-expanded"), "true");
});

await test("lines saved or learned show under the answer, and Undo takes one back", async () => {
  const saved = [...document.querySelectorAll(".ai .mem-saved")];
  assert.deepEqual(parts(saved[0]), ["Saved to memory:", "Snag, a defect found at handover.", "Undo", "Edit"]);
  assert.deepEqual(parts(saved[1]), ["Learned:", "I like short answers.", "Undo", "Edit"]);
  assert.equal(byText(".ai .mem-saved a", "Edit").getAttribute("href"), "#/settings/memory");
  click(byText(".ai .mem-saved button", "Undo"));
  await settle(40);
  assert.deepEqual(lastCall("POST", "/api/memory/undo").body, { sessionId: "s-mem", id: "t3" });
  const first = document.querySelector(".ai .mem-saved");
  assert.ok(first.classList.contains("undone"));
  assert.deepEqual(parts(first), ["Taken back:", "Snag, a defect found at handover."]);
});

await test("a line learned after the answer arrives live under the last answer", async () => {
  sources[0].emit("memory", { session: "s-mem", message: "m2", saved: [{ id: "n9", kind: "notes", action: "saved", learned: true, text: "Quotes go out on blue letterhead." }] });
  await settle(40);
  const live = [...document.querySelectorAll(".ai .mem-saved")].at(-1);
  assert.deepEqual(parts(live), ["Learned:", "Quotes go out on blue letterhead.", "Undo", "Edit"]);
});

await test("a chat can stop using memory, and says so under the box", async () => {
  click(document.querySelector("button[aria-label='Chat options']"));
  await settle();
  const item = byText(".menu-item", "Don't use memory in this chat");
  assert.equal(item.getAttribute("aria-checked"), "false");
  click(item);
  await settle(40);
  assert.deepEqual(lastCall("PATCH", "/api/chat/sessions/s-mem").body, { memory: false });
  assert.match(text(document.querySelector(".composer-wrap .hint")), /Memory is off in this chat\.$/);
  click(document.querySelector("button[aria-label='Chat options']"));
  await settle();
  click(byText(".menu-item", "Use memory in this chat"));
  await settle(40);
  assert.deepEqual(lastCall("PATCH", "/api/chat/sessions/s-mem").body, { memory: true });
  assert.doesNotMatch(text(document.querySelector(".composer-wrap .hint")), /Memory is off/);
});

await test("while an answer streams, memory lines appear as they come", async () => {
  routes["POST /api/chat/sessions/s-mem/messages"] = () => ({ sse: [
    { type: "start", sessionId: "s-mem", messageId: "m3", userMessage: { id: "m3", role: "user", text: "A snag here means a defect.", at: NOW } },
    { type: "memory", used: [{ id: "a1", kind: "about", text: "My name is Sam Okafor." }] },
    { type: "text", text: "Noted." },
    { type: "memory", saved: [{ id: "t9", kind: "terms", action: "saved", learned: true, text: "**snag**: a defect.", messageId: "m4" }], messageId: "m4" },
    { type: "done", messageId: "m4", title: "Callout write-up" },
  ] });
  const box = document.querySelector(".composer textarea");
  box.value = "A snag here means a defect.";
  box.dispatchEvent(new window.Event("input"));
  click(document.querySelector("button[aria-label='Send']"));
  await settle(120);
  const last = [...document.querySelectorAll(".ai")].at(-1);
  assert.deepEqual(parts(last.querySelector(".mem-used-line")), ["Used memory:", "1 line about you"]);
  assert.deepEqual(parts(last.querySelector(".mem-saved")), ["Learned:", "snag, a defect.", "Undo", "Edit"]);
});

/* ---------- Agents ---------- */

await test("an agent's Memory group: two switches and its own notes", async () => {
  const draft = { usesMemory: true, learns: false };
  let changed = 0;
  const group = M.agentMemoryGroup(draft, { agentId: "ag1", onChange: () => { changed += 1; } });
  document.body.append(group);
  await settle(40);
  assert.equal(text(group.querySelector("h3")), "Memory");
  assert.match(text(group), /Uses your memory\s*About you and Terms go with every run\./);
  assert.match(text(group), /Learns from its runs\s*Keeps its own notes in Vault\/Memory\/Agents\. Each one shows in the run, with Undo\./);
  assert.equal(lastCall("GET", "/api/memory").query, "?agent=ag1");
  assert.equal(text(group.querySelector(".mem-row .t")), "Sales figures are in Sales/2026.");
  assert.equal(text(group.querySelector(".mem-row .s")), "From an agent run, Nov 12 · used 1 time");
  click(group.querySelector("[role='switch'][aria-label='Learns from its runs']"));
  await settle();
  assert.equal(draft.learns, true);
  click(group.querySelector("[role='switch'][aria-label='Uses your memory']"));
  await settle();
  assert.equal(draft.usesMemory, false);
  assert.equal(group.querySelector("[role='switch'][aria-label='Learns from its runs']").disabled, true);
  assert.equal(changed, 2);
  group.remove();
});

await test("what a run learned shows in the run, with Undo", async () => {
  const run = { id: "run1", result: { memory: [{ id: "g2", kind: "agent", agent: "Weekly report", action: "saved", learned: true, text: "The report reads Sales/2026." }] } };
  let repainted = 0;
  const lines = M.runMemory(run, { onChange: () => { repainted += 1; } });
  document.body.append(lines);
  assert.deepEqual(parts(lines.querySelector(".mem-saved")), ["Learned:", "The report reads Sales/2026.", "Undo", "Edit"]);
  click(byText("button", "Undo", lines));
  await settle(40);
  assert.deepEqual(lastCall("POST", "/api/memory/undo").body, { runId: "run1", id: "g2" });
  assert.equal(run.result.memory[0].undone, true);
  assert.equal(repainted, 1);
  lines.remove();
  assert.equal(M.runMemory({ id: "r", result: {} }), null);
});

/* ---------- Welcome ---------- */

await test("welcome: About your work is optional and becomes the first memory lines", async () => {
  const W = await import(new URL("../static/js/views/welcome.js", import.meta.url).href);
  let finished = 0;
  const page = W.renderWelcome({ onDone: async () => { finished += 1; } });
  document.body.append(page.el);
  const step = [...page.el.querySelectorAll(".steprow")].at(-1);
  assert.equal(text(step.querySelector("h2")), "About your work");
  assert.equal(text(step.querySelector(".sub")), "Optional. What you do, and words your work uses. Athena keeps it in Memory.");
  const box = step.querySelector("textarea[aria-label='About your work']");
  click(byText(".actions button", "Start", page.el));
  await settle(40);
  assert.equal(calls.filter((c) => c.path === "/api/memory/welcome").length, 0, "nothing written, nothing sent");
  box.value = "I run the office at a small electrical firm. A callout is an unplanned visit.";
  box.dispatchEvent(new window.Event("input"));
  assert.ok(step.querySelector(".stepnum").classList.contains("done"));
  click(byText(".actions button", "Start", page.el));
  await settle(40);
  const order = calls.filter((c) => ["/api/memory/welcome", "/api/setup/done"].includes(c.path)).slice(-2).map((c) => c.path);
  assert.deepEqual(order, ["/api/memory/welcome", "/api/setup/done"]);
  assert.deepEqual(lastCall("POST", "/api/memory/welcome").body, { text: "I run the office at a small electrical firm. A callout is an unplanned visit." });
  assert.equal(finished, 2);
  page.el.remove();
});

await test("the copy has no em dashes or curly quotes", () => {
  for (const node of document.querySelectorAll(".spane, .ai")) assert.doesNotMatch(node.textContent, /[—“”]/);
});

done();
