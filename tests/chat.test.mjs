/** Chat: composer, streaming answers, steps, files, sources, the OK card, stop, and loading a chat. */

import assert from "node:assert/strict";
import { baseState, byText, calls, click, done, goTo, settle, startPage, test, text } from "./_env.mjs";

let sessions = [];
let nextStream = null;
const SAVED = {
  id: "s-old", title: "Q3 sales", createdAt: 1, updatedAt: 2, model: null, folders: [], running: false,
};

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
  "GET /api/chat/sessions": () => ({ sessions }),
  "POST /api/chat/sessions": () => {
    const session = { id: "s-new", title: "New chat", createdAt: 3, updatedAt: 3, model: null, folders: [], running: false };
    sessions = [session, ...sessions];
    return { session };
  },
  "GET /api/chat/sessions/s-new": () => ({ session: sessions.find((s) => s.id === "s-new"), messages: [] }),
  "GET /api/chat/sessions/s-old": () => ({
    session: SAVED,
    messages: [
      { id: "m1", role: "user", text: "Compare Q3", attachments: [{ path: "/v/a.xlsx", name: "Sales.xlsx", display: "Vault/Sales.xlsx" }] },
      { id: "m2", role: "assistant", text: "North grew ==green:+18%==.", steps: [{ id: "a", label: "Read Sales.xlsx, 4 sheets", status: "done" }],
        files: [{ path: "/v/Reports/Q3.docx", name: "Q3.docx", display: "Vault/Reports/Q3.docx", kind: "docx", action: "created", summary: "1 page" }],
        sources: [], notices: [], error: null },
    ],
  }),
  "POST /api/chat/sessions/s-new/messages": () => ({ sse: nextStream }),
  "POST /api/chat/sessions/s-new/stop": () => ({ ok: true }),
  "POST /api/chat/sessions/s-new/folders": (body) => {
    const session = { ...sessions[0], folders: [body.path] };
    sessions[0] = session;
    return { session };
  },
  "PATCH /api/chat/sessions/s-new": (body) => ({ session: { ...sessions[0], model: body.model } }),
  "POST /api/chat/confirm/c1": () => ({ ok: true }),
  "POST /api/chat/files/open": () => ({ ok: true }),
  "POST /api/chat/upload": () => ({ attachment: { path: "/v/Attachments/list.csv", name: "list.csv", display: "Vault/Attachments/list.csv" } }),
  "GET /api/chat/models": () => ({ groups: [
    { label: "Ollama", kind: "local", models: [{ kind: "local", provider: "ollama", baseUrl: "http://127.0.0.1:11434", label: "Ollama", model: "qwen3:14b" },
      { kind: "local", provider: "ollama", baseUrl: "http://127.0.0.1:11434", label: "Ollama", model: "llama3:8b" }] },
  ], default: baseState().model }),
};

const { document } = await startPage({ routes, hash: "#/chat" });
const composer = () => document.querySelector(".composer");
const textarea = () => composer().querySelector("textarea");
const sendBtn = () => composer().querySelector(".send");
const lastAnswer = () => [...document.querySelectorAll(".thread .ai")].at(-1);

function type(value) {
  textarea().value = value;
  textarea().dispatchEvent(new window.Event("input"));
}

function pressEnter() {
  textarea().dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
}

await test("a new chat greets and the composer is ready", () => {
  assert.equal(text(document.querySelector(".hello h2")), "What can I help with?");
  assert.equal(text(document.querySelector(".bar h1")), "New chat");
  const web = byText(".composer .pill", "Web");
  assert.equal(web.getAttribute("aria-pressed"), "true");
  assert.ok(byText(".composer .pill", "Auto"));
  assert.equal(text(composer().querySelector(".model-pill")), "qwen3:14b");
  assert.equal(text(document.querySelector(".hint")), "qwen3:14b runs on this computer.");
  assert.equal(sendBtn().disabled, true);
});

await test("Web and Auto switch, and are sent with the message", async () => {
  click(byText(".composer .pill", "Web"));
  assert.equal(byText(".composer .pill", "Web").getAttribute("aria-pressed"), "false");
  click(byText(".composer .pill", "Auto"));
  assert.ok(byText(".composer .pill", "Ask first"));
  click(byText(".composer .pill", "Web"));
  click(byText(".composer .pill", "Ask first"));
});

const held = gate();
nextStream = scripted([
  { type: "start", sessionId: "s-new", messageId: "u1", userMessage: { id: "u1", role: "user", text: "Summarize the plan", attachments: [] } },
  { type: "step", id: "a", label: "Reading plan.md", status: "running" },
  { type: "step", id: "a", label: "Read plan.md", status: "done" },
  { type: "text", text: "The plan says **ship** " },
  { type: "text", text: "the <script>alert(1)</script> foundation." },
  { type: "confirm", id: "c1", title: "Change files outside your Vault?", detail: "~/Elsewhere/x.md", tool: "write_file" },
  { type: "confirmed", id: "c1", allow: true },
  { type: "step", id: "b", label: "Wrote Vault/Reports/Plan.docx", status: "done" },
  { type: "files", files: [{ path: "/v/Reports/Plan.docx", name: "Plan.docx", display: "Vault/Reports/Plan.docx", kind: "docx", action: "created", summary: "" }] },
  { type: "sources", sources: [{ title: "Example source", url: "https://www.example.com/a" }] },
  { type: "done", messageId: "m9", title: "Summarize the plan" },
], 6, held);

await test("Enter sends: the chat is made and the answer streams in", async () => {
  type("Summarize the plan");
  assert.equal(sendBtn().disabled, false);
  pressEnter();
  await settle(80);
  const made = calls.find((c) => c.method === "POST" && c.path === "/api/chat/sessions");
  assert.ok(made, "a chat was made");
  const sent = calls.find((c) => c.path === "/api/chat/sessions/s-new/messages");
  assert.deepEqual(sent.body, { text: "Summarize the plan", attachments: [], web: true, mode: "auto" });
  assert.equal(window.location.hash, "#/chat/s-new");
  assert.equal(text(document.querySelector(".msg-user .bubble")), "Summarize the plan");
  assert.equal(textarea().value, "");
  const answer = lastAnswer();
  assert.match(text(answer.querySelector(".steps")), /Read plan\.md/);
  assert.match(text(answer), /The plan says ship the <script>alert\(1\)<\/script> foundation\./);
  assert.equal(answer.querySelector("script"), null);
  assert.equal(sendBtn().getAttribute("aria-label"), "Stop");
});

await test("a step that needs an OK shows a card, and Allow answers it", async () => {
  const card = lastAnswer().querySelector(".guard");
  assert.ok(card);
  assert.equal(text(card.querySelector(".guard-title")), "Change files outside your Vault?");
  assert.equal(text(card.querySelector(".guard-detail")), "~/Elsewhere/x.md");
  click(byText(".guard button", "Allow"));
  await settle();
  assert.deepEqual(calls.find((c) => c.path === "/api/chat/confirm/c1").body, { allow: true });
  held.open();
  await settle(120);
  assert.equal(lastAnswer().querySelector(".guard"), null);
});

await test("files and sources show under the answer", async () => {
  const answer = lastAnswer();
  const card = answer.querySelector(".file-card");
  assert.equal(text(card.querySelector(".file-name")), "Plan.docx");
  assert.equal(text(card.querySelector(".fileicon")), "DOCX");
  click(byText(".file-card button", "Open"));
  await settle();
  assert.deepEqual(calls.find((c) => c.path === "/api/chat/files/open").body, { path: "/v/Reports/Plan.docx", sessionId: "s-new" });
  const src = answer.querySelector(".sources a");
  assert.equal(src.getAttribute("href"), "https://www.example.com/a");
  assert.equal(src.getAttribute("rel"), "noopener noreferrer");
  assert.equal(sendBtn().getAttribute("aria-label"), "Send");
  assert.ok(answer.querySelector(".msg-tools [aria-label='Copy answer']"));
});

await test("the new chat appears under Recent", async () => {
  await settle(60);
  const recent = document.querySelector(".recent-list a");
  assert.equal(recent.getAttribute("href"), "#/chat/s-new");
  assert.equal(recent.getAttribute("aria-current"), "page");
});

await test("Stop asks the server to stop", async () => {
  const hold = gate();
  nextStream = scripted([{ type: "text", text: "Long answer" }, { type: "done", messageId: "x" }], 1, hold);
  type("Talk a lot");
  pressEnter();
  await settle(60);
  assert.equal(sendBtn().getAttribute("aria-label"), "Stop");
  click(sendBtn());
  await settle(40);
  assert.ok(calls.some((c) => c.path === "/api/chat/sessions/s-new/stop"));
  hold.open();
  await settle(60);
});

await test("an error is shown in words", async () => {
  nextStream = scripted([{ type: "error", message: "LM Studio refused the API key. Check it in Settings, Models.", kind: "model" }]);
  type("Hi");
  pressEnter();
  await settle(80);
  assert.equal(text(lastAnswer().querySelector(".error")), "LM Studio refused the API key. Check it in Settings, Models.");
});

await test("uploading a file adds a chip that goes with the next message", async () => {
  const input = composer().querySelector('input[type="file"]');
  Object.defineProperty(input, "files", { value: [new window.File(["a,b"], "list.csv", { type: "text/csv" })], configurable: true });
  input.dispatchEvent(new window.Event("change"));
  await settle(60);
  assert.ok(calls.some((c) => c.path === "/api/chat/upload"));
  assert.match(text(composer().querySelector(".composer-chips")), /list\.csv/);
  assert.equal(sendBtn().disabled, false);
  click(composer().querySelector('[aria-label="Remove list.csv"]'));
  assert.equal(composer().querySelector(".composer-chips").hidden, true);
});

await test("attaching a folder", async () => {
  click(composer().querySelector('[aria-label="Add files or a folder"]'));
  click(byText(".menu-item", "Attach a folder"));
  await settle();
  const input = composer().querySelector('[aria-label="Folder path"]');
  input.value = "/home/example/Project";
  input.closest("form").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(40);
  assert.deepEqual(calls.find((c) => c.path === "/api/chat/sessions/s-new/folders").body, { path: "/home/example/Project" });
  assert.match(text(composer().querySelector(".composer-chips")), /Project/);
});

await test("picking another model for this chat", async () => {
  click(composer().querySelector(".model-pill"));
  await settle(40);
  const options = [...composer().querySelectorAll('.model-menu [role="option"]')].map(text);
  assert.deepEqual(options, ["qwen3:14b", "llama3:8b"]);
  click(byText('.model-menu [role="option"]', "llama3:8b"));
  await settle(40);
  assert.equal(calls.filter((c) => c.method === "PATCH" && c.path === "/api/chat/sessions/s-new").at(-1).body.model.model, "llama3:8b");
  assert.equal(text(composer().querySelector(".model-pill")), "llama3:8b");
});

await test("opening a saved chat shows its messages", async () => {
  sessions = [...sessions, SAVED];
  await goTo("#/chat/s-old");
  await settle(40);
  assert.equal(text(document.querySelector(".bar h1")), "Q3 sales");
  assert.match(text(document.querySelector(".msg-user")), /Sales\.xlsx/);
  const answer = lastAnswer();
  assert.match(text(answer.querySelector(".steps")), /Read Sales\.xlsx, 4 sheets/);
  assert.equal(text(answer.querySelector(".file-name")), "Q3.docx");
  assert.ok(answer.querySelector("mark"), "highlights render");
});

await test("a deleted chat says so", async () => {
  routes["GET /api/chat/sessions/s-gone"] = () => { throw { status: 404, kind: "not-found", message: "That chat does not exist." }; };
  await goTo("#/chat/s-gone");
  await settle(40);
  assert.equal(text(document.querySelector(".hello .error")), "This chat was deleted.");
});

done();
