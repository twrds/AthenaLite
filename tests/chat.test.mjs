/** Chat: composer, streaming answers, steps, files, sources, the OK card, stop, and loading a chat. */

import assert from "node:assert/strict";
import { baseState, byText, calls, click, done, goTo, settle, sources, startPage, test, text } from "./_env.mjs";

const { clockTime, dayLabel, fullDateTime } = await import(new URL("../static/js/dom.js", import.meta.url).href);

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
// The box is the note editor (static/js/composerbox.js); tests write through its view.
const editorEl = () => composer().querySelector(".nt-editor");
const chatBox = () => composer().querySelector(".composer-box").composerBox;
const sendBtn = () => composer().querySelector(".send");
const lastAnswer = () => [...document.querySelectorAll(".thread .ai")].at(-1);

/** Type `value` into an empty box, as keys would (no markdown read): the caret ends after it. */
function type(value) {
  const box = chatBox();
  box.value = "";
  box.view.dispatch(box.view.state.tr.insertText(value));
}

function pressEnter() {
  editorEl().dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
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
  { type: "sources", sources: [{ title: "Example source", url: "https://www.example.com/a" }, { title: "Second", url: "https://prisjakt.se/b" }, { title: "Second again", url: "https://prisjakt.se/b" }, { title: "Third", url: "https://rtings.com/c" }] },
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
  assert.deepEqual(sent.body, { text: "Summarize the plan", attachments: [], references: [], web: true, mode: "auto" });
  assert.equal(window.location.hash, "#/chat/s-new");
  assert.equal(text(document.querySelector(".msg-user .bubble")), "Summarize the plan");
  assert.equal(chatBox().value, "");
  const answer = lastAnswer();
  assert.match(text(answer.querySelector(".steps")), /Read plan\.md/);
  assert.match(text(answer), /The plan says ship the <script>alert\(1\)<\/script> foundation\./);
  assert.equal(answer.querySelector("script"), null);
  assert.equal(sendBtn().getAttribute("aria-label"), "Stop");
  // Both get their time as soon as they start.
  assert.match(text(document.querySelector(".msg-user .msg-time")), /^\d{1,2}:\d{2}( [AP]M)?$/);
  assert.match(text(answer.querySelector(".msg-tools .msg-time")), /^\d{1,2}:\d{2}( [AP]M)?$/);
  assert.equal(text(document.querySelector(".thread .day-divider")), "Today");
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
  // The pages read fold into one line; a page read twice counts once.
  const fold = answer.querySelector("details.sources");
  assert.equal(fold.open, false);
  assert.equal(text(fold.querySelector("summary")), "Searched example.com and 2 others");
  assert.deepEqual([...fold.querySelectorAll(".src b")].map(text), ["1", "2", "4"]);
  const src = answer.querySelector(".sources a");
  assert.equal(src.getAttribute("href"), "https://www.example.com/a");
  assert.equal(src.getAttribute("rel"), "noopener noreferrer");
  assert.equal(sendBtn().getAttribute("aria-label"), "Send");
  assert.ok(answer.querySelector(".msg-tools [aria-label='Copy answer']"));
});

await test("the sources line counts the others", async () => {
  const { sourcesSummary } = await import(new URL("../static/js/views/chat.js", import.meta.url).href);
  assert.equal(sourcesSummary([{ url: "https://www.prisjakt.se/x" }]), "Searched prisjakt.se");
  assert.equal(sourcesSummary([{ url: "https://www.prisjakt.se/x" }, { url: "https://a.com" }]), "Searched prisjakt.se and 1 other");
  assert.equal(sourcesSummary([{ url: "not a url" }, { url: "https://a.com" }]), "Searched a.com and 1 other");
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

await test("an answer that ran out of room is dropped when it is asked again, and the summary shows as a step", async () => {
  nextStream = scripted([
    { type: "reasoning", text: "Thinking it over" },
    { type: "text", text: "The first try that ran out" },
    { type: "rewind", text: 26, reasoning: 16 },
    { type: "step", id: "sum1", label: "Summarizing earlier messages to make room", status: "running", tool: "summary" },
    { type: "step", id: "sum1", label: "Summarized earlier messages to make room", status: "done", tool: "summary" },
    { type: "text", text: "The second try." },
    { type: "done", messageId: "x" },
  ]);
  type("Keep going");
  pressEnter();
  await settle(80);
  const answer = lastAnswer();
  assert.equal(text(answer.querySelector(".md")).trim(), "The second try.");
  assert.doesNotMatch(text(answer), /first try/);
  assert.equal(answer.querySelector(".reasoning"), null, "its thinking went with it");
  assert.equal(text(answer.querySelector(".steps")), "Summarized earlier messages to make room");
  assert.ok(answer.querySelector(".step.step-done"));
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

await test("the model menu shows providers first, then one provider's models, with Recent on top", async () => {
  // Earlier tests sent messages, which counts their model as used: start from none.
  window.localStorage.removeItem("athena-lite-recent-models");
  routes["GET /api/chat/models"] = () => ({ groups: [
    { label: "Ollama", kind: "local", models: [{ kind: "local", provider: "ollama", baseUrl: "http://127.0.0.1:11434", label: "Ollama", model: "qwen3:14b" },
      { kind: "local", provider: "ollama", baseUrl: "http://127.0.0.1:11434", label: "Ollama", model: "llama3:8b" }] },
    { label: "OpenRouter", kind: "cloud", endpointId: "e1", reachable: true, models: Array.from({ length: 14 }, (_, i) => (
      { kind: "cloud", endpointId: "e1", provider: "openai", label: "OpenRouter", model: `vendor/model-${i + 1}`, display: `model-${i + 1}` })) },
    { label: "LM Studio", kind: "server", endpointId: "e2", reachable: false, models: [] },
  ], default: baseState().model });
  click(composer().querySelector(".model-pill"));
  await settle(40);
  const menu = composer().querySelector(".model-menu");
  assert.equal(menu.hidden, false);
  assert.equal(menu.querySelector(".menu-label")?.textContent, "Providers", "nothing picked yet: no Recent");
  const providers = [...menu.querySelectorAll(".mm-provider")];
  assert.deepEqual(providers.map((p) => text(p.querySelector(".name"))), ["Ollama", "OpenRouter", "LM Studio"]);
  assert.deepEqual(providers.map((p) => text(p.querySelector(".meta"))), ["2 models", "14 models", "Not reachable"]);
  assert.equal(providers[2].disabled, true, "a server that did not answer can't be opened");
  assert.equal(menu.querySelectorAll('[role="option"]').length, 0, "no models on the first level");
  // A long list gets a filter.
  click(providers[1]);
  await settle();
  assert.equal(text(menu.querySelector(".mm-back .name")), "OpenRouter");
  const filter = menu.querySelector(".mm-filter");
  assert.ok(filter, "more than 12 models: a filter");
  filter.value = "model-1";
  filter.dispatchEvent(new window.Event("input"));
  await settle();
  assert.deepEqual([...menu.querySelectorAll('[role="option"] .name')].map(text), ["model-1", "model-10", "model-11", "model-12", "model-13", "model-14"]);
  // In the filter, Left moves the caret; Escape goes back a level.
  menu.dispatchEvent(new window.KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true }));
  await settle();
  assert.ok(menu.querySelector(".mm-filter"), "Left in the filter stays");
  menu.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  await settle();
  assert.equal(menu.querySelectorAll(".mm-provider").length, 3);
  click(byText(".model-menu .mm-provider", "Ollama"));
  await settle();
  assert.equal(menu.querySelector(".mm-filter"), null, "a short list has no filter");
  assert.deepEqual([...menu.querySelectorAll('[role="option"] .name')].map(text), ["qwen3:14b", "llama3:8b"]);
  click(byText('.model-menu [role="option"]', "llama3:8b"));
  await settle(40);
  assert.equal(menu.hidden, true);
  assert.equal(calls.filter((c) => c.method === "PATCH" && c.path === "/api/chat/sessions/s-new").at(-1).body.model.model, "llama3:8b");
  assert.equal(text(composer().querySelector(".model-pill")), "llama3:8b");
  // The model just picked is under Recent next time, and its provider is checked.
  click(composer().querySelector(".model-pill"));
  await settle(40);
  assert.equal(menu.querySelector(".menu-label")?.textContent, "Recent");
  const recent = menu.querySelector('[role="option"]');
  assert.equal(text(recent.querySelector(".name")), "llama3:8b");
  assert.equal(text(recent.querySelector(".meta")), "Ollama");
  assert.equal(recent.getAttribute("aria-selected"), "true");
  assert.ok(byText(".model-menu .mm-provider", "Ollama").querySelector("svg.i"), "the current model's provider has a check");
  menu.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  await settle();
  assert.equal(menu.hidden, true);
  // Escape closes it from anywhere, too.
  click(composer().querySelector(".model-pill"));
  await settle(40);
  editorEl().dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  await settle();
  assert.equal(menu.hidden, true);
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

await test("a failed answer has Retry, which answers the same message again in its place", async () => {
  const FAILED = { id: "s-fail", title: "Budget", createdAt: 4, updatedAt: 4, model: null, folders: [], running: false };
  sessions = [...sessions, FAILED];
  routes["GET /api/chat/sessions/s-fail"] = () => ({ session: FAILED, messages: [
    { id: "f1", role: "user", text: "Summarize the budget", attachments: [] },
    { id: "f2", role: "assistant", text: "", steps: [], files: [], sources: [], notices: [],
      error: "The connection to Box broke off while it was answering: the connection was reset." },
  ] });
  routes["POST /api/chat/sessions/s-fail/retry"] = () => ({ sse: (async function* () {
    yield { type: "start", sessionId: "s-fail", messageId: "f1", retry: true, userMessage: { id: "f1", role: "user", text: "Summarize the budget", attachments: [] } };
    yield { type: "text", text: "Travel is over by 12%." };
    yield { type: "done", messageId: "f3" };
  })() });
  await goTo("#/chat/s-fail");
  await settle(40);
  assert.match(text(lastAnswer().querySelector(".error")), /broke off while it was answering/);
  const button = lastAnswer().querySelector(".msg-retry");
  assert.equal(text(button), "Retry");
  click(button);
  await settle(80);
  assert.deepEqual(calls.filter((c) => c.path === "/api/chat/sessions/s-fail/retry").at(-1).body, { web: true, mode: "auto" });
  assert.equal(document.querySelectorAll(".thread .msg-user").length, 1, "the message is not shown twice");
  assert.equal(document.querySelectorAll(".thread .ai").length, 1, "the failed answer is replaced");
  assert.match(text(lastAnswer()), /Travel is over by 12%\./);
  assert.equal(lastAnswer().querySelector(".error"), null);
  assert.equal(lastAnswer().querySelector(".msg-retry"), null, "a good answer has no Retry");
});

await test("an answer that went well, or one not last, has no Retry", async () => {
  await goTo("#/chat/s-old");
  await settle(40);
  assert.equal(document.querySelector(".thread .msg-retry"), null);
});

/* ---------- Times and days ---------- */

const startOfToday = new Date(new Date().setHours(0, 0, 0, 0)).getTime();
const OLD_AT = new Date(2024, 2, 4, 9, 5).getTime();
const YESTERDAY_AT = startOfToday - 12 * 3600_000;
const TODAY_AT = Math.max(startOfToday + 60_000, Date.now() - 60_000);
const DAYS = { id: "s-days", title: "Supplier review", createdAt: OLD_AT, updatedAt: TODAY_AT, model: null, folders: [], running: false };

routes["GET /api/chat/sessions/s-days"] = () => ({ session: DAYS, messages: [
  { id: "d1", role: "user", text: "What did the supplier say?", attachments: [], at: OLD_AT,
    references: [{ kind: "mail", id: "mail-7", label: "Late deliveries", detail: "Lena Berg <lena@nordvik.example>" },
      { kind: "chat", id: "s-gone", label: "A chat", missing: true }] },
  { id: "d2", role: "assistant", text: "Four of twelve were late.", steps: [], files: [], sources: [], notices: [], error: null, at: OLD_AT + 60_000 },
  { id: "d3", role: "user", text: "And this week?", attachments: [], at: YESTERDAY_AT },
  { id: "d4", role: "assistant", text: "Two were late.", steps: [], files: [], sources: [], notices: [], error: null, at: YESTERDAY_AT + 30_000 },
  { id: "d5", role: "user", text: "Draft a note.", attachments: [], at: TODAY_AT },
  { id: "d6", role: "assistant", text: "Here is a draft.", steps: [], files: [], sources: [], notices: [], error: null, at: TODAY_AT },
] });

await test("each message and answer shows its time, with the full date on hover", async () => {
  sessions = [...sessions, DAYS];
  await goTo("#/chat/s-days");
  await settle(40);
  const users = [...document.querySelectorAll(".thread .msg-user")];
  const answers = [...document.querySelectorAll(".thread .ai")];
  assert.equal(users.length, 3);
  const first = users[0].querySelector("time.msg-time");
  assert.equal(text(first), clockTime(OLD_AT));
  assert.equal(first.getAttribute("title"), fullDateTime(OLD_AT));
  assert.equal(first.getAttribute("datetime"), new Date(OLD_AT).toISOString());
  assert.match(first.getAttribute("title"), /^Monday, March 4, 2024, /);
  const answerTime = answers[0].querySelector(".msg-tools time.msg-time");
  assert.equal(text(answerTime), clockTime(OLD_AT + 60_000));
  assert.equal(answerTime.getAttribute("title"), fullDateTime(OLD_AT + 60_000));
  assert.equal(clockTime(OLD_AT, { hour12: false }), "09:05");
  assert.equal(clockTime(OLD_AT, { hour12: true }), "9:05 AM");
});

await test("a day divider comes before the first message of each day", () => {
  const dividers = [...document.querySelectorAll(".thread .day-divider")];
  assert.deepEqual(dividers.map(text), ["Mon, Mar 4", "Yesterday", "Today"]);
  assert.equal(dayLabel(OLD_AT), "Mon, Mar 4");
  assert.deepEqual(dividers.map((d) => d.nextElementSibling.dataset.id), ["d1", "d3", "d5"]);
  assert.equal(dividers[0].getAttribute("role"), "separator");
});

await test("a saved message shows the chips of what it mentioned", () => {
  const chips = [...document.querySelectorAll(".thread .msg-user")][0].querySelectorAll(".ref-chip");
  assert.deepEqual([...chips].map(text), ["Late deliveries", "A chat"]);
  assert.ok(chips[1].classList.contains("gone"), "a mention that no longer exists is struck through");
});

/* ---------- @ mentions ---------- */

const MENTIONS = { groups: [
  { kind: "file", label: "Files", items: [
    { kind: "file", id: "Notes/plan.md", label: "plan.md", detail: "Vault/Notes" },
    { kind: "file", id: "Reports/Plan review.docx", label: "Plan review.docx", detail: "Vault/Reports" }] },
  { kind: "mail", label: "Mail", items: [
    { kind: "mail", id: "mail-9", label: "Supplier plan", detail: "Omar Haddad <omar@nordvik.example>", date: "2026-11-20T09:00+00:00" }] },
  { kind: "chat", label: "Chats", items: [{ kind: "chat", id: "s-q3", label: "Q3 planning", at: OLD_AT }] },
] };
const asked = [];
let vaultReading = false;
routes["GET /api/chat/mentions"] = (_body, url) => {
  asked.push({ q: url.searchParams.get("q"), session: url.searchParams.get("session") });
  if (vaultReading && url.searchParams.get("q")) return { groups: [], reading: true };
  return url.searchParams.get("q") ? MENTIONS : { groups: [{ kind: "chat", label: "Recent chats", items: [{ kind: "chat", id: "s-q3", label: "Q3 planning", at: OLD_AT }] }] };
};
const palette = () => composer().querySelector(".mention");
const paletteInput = () => palette().querySelector('[role="combobox"]');
const options = () => [...palette().querySelectorAll('[role="option"]')];

function key(target, name) {
  const event = new window.KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true });
  target.dispatchEvent(event);
  return event;
}

await test("typing @ at the start of a word opens the palette instead of typing it", async () => {
  type("Compare ");
  chatBox().focus();
  const event = key(editorEl(), "@");
  assert.equal(event.defaultPrevented, true, "the @ is not typed");
  await settle(40);
  assert.equal(palette().hidden, false);
  assert.equal(document.activeElement, paletteInput());
  assert.equal(chatBox().value, "Compare");
  assert.deepEqual(asked.at(-1), { q: "", session: "s-days" });
  assert.deepEqual(options().map(text).map((t) => t.split(" ")[0]), ["Q3"]);
  assert.equal(composer().querySelector('[aria-label="Mention a file, email, chat or workflow"]').getAttribute("aria-expanded"), "true");
});

await test("the palette searches files, mail and chats in one list, grouped by kind", async () => {
  paletteInput().value = "pl";
  paletteInput().dispatchEvent(new window.Event("input"));
  paletteInput().value = "plan";
  paletteInput().dispatchEvent(new window.Event("input"));
  await settle(250);
  assert.equal(asked.filter((a) => a.q === "plan").length, 1, "debounced: one search");
  assert.equal(asked.filter((a) => a.q === "pl").length, 0);
  const input = paletteInput();
  const list = palette().querySelector('[role="listbox"]');
  assert.equal(input.getAttribute("aria-controls"), list.id);
  assert.equal(input.getAttribute("aria-label"), "Search files, mail, chats and workflows");
  const groups = [...list.querySelectorAll('[role="group"]')];
  assert.deepEqual(groups.map((g) => text(g.querySelector(".menu-label"))), ["Files", "Mail", "Chats"]);
  assert.equal(groups[0].getAttribute("aria-labelledby"), groups[0].querySelector(".menu-label").id);
  assert.equal(options().length, 4);
  assert.deepEqual(options().map((o) => o.dataset.kind), ["file", "file", "mail", "chat"]);
  assert.ok(options().every((o) => o.querySelector("svg")), "each kind has its icon");
  assert.match(text(options()[2]), /Supplier plan/);
  assert.equal(options()[0].getAttribute("aria-selected"), "true");
  assert.equal(input.getAttribute("aria-activedescendant"), options()[0].id);
});

await test("while a new Vault is still being read the palette says so and looks again", async () => {
  vaultReading = true;
  paletteInput().value = "plan";
  paletteInput().dispatchEvent(new window.Event("input"));
  await settle(250);
  assert.equal(text(palette().querySelector(".menu-note")), "Still reading the Vault...");
  assert.equal(options().length, 0);
  vaultReading = false;
  const before = asked.length;
  await settle(1700);
  assert.ok(asked.length > before, "it asks again on its own");
  assert.equal(options().length, 4);
});

await test("arrow keys move and Enter picks: a chip, and the caret returns", async () => {
  key(paletteInput(), "ArrowDown");
  key(paletteInput(), "ArrowDown");
  assert.equal(options()[2].getAttribute("aria-selected"), "true");
  key(paletteInput(), "ArrowUp");
  assert.equal(paletteInput().getAttribute("aria-activedescendant"), options()[1].id);
  key(paletteInput(), "ArrowUp");
  key(paletteInput(), "ArrowUp");
  assert.equal(options()[3].getAttribute("aria-selected"), "true", "it wraps around");
  key(paletteInput(), "ArrowDown");
  key(paletteInput(), "ArrowDown");
  key(paletteInput(), "Enter");
  await settle();
  assert.equal(palette().hidden, true);
  assert.equal(chatBox().view.hasFocus(), true, "back in the box");
  assert.equal(chatBox().selectionStart, 9, "after \"Compare \"");
  const chip = composer().querySelector(".composer-chips .ref-chip");
  assert.equal(text(chip), "Plan review.docx");
  assert.equal(composer().querySelector(".composer-chips").hidden, false);
  assert.ok(composer().querySelector('[aria-label="Remove Plan review.docx"]'));
});

await test("an @ inside a word is typed as it is", () => {
  type("mail me at a");
  const event = key(editorEl(), "@");
  assert.equal(event.defaultPrevented, false);
  assert.equal(palette().hidden, true);
  type("Compare ");
});

await test("an @ that arrives without a key press (an on-screen keyboard) opens it too", async () => {
  type("Compare ");
  const textInput = () => {
    const { view } = chatBox();
    const { from, to } = view.state.selection;
    return view.someProp("handleTextInput", (f) => f(view, from, to, "@")) ?? false;
  };
  assert.equal(textInput(), true, "the @ is not typed");
  await settle(40);
  assert.equal(palette().hidden, false);
  key(paletteInput(), "Escape");
  assert.equal(palette().hidden, true);
  type("mail me at a");
  assert.equal(textInput(), false);
  type("Compare ");
});

await test("the @ button opens it too, Escape closes it, and a click picks", async () => {
  const at = composer().querySelector('[aria-label="Mention a file, email, chat or workflow"]');
  click(at);
  await settle(40);
  assert.equal(palette().hidden, false);
  key(paletteInput(), "Escape");
  assert.equal(palette().hidden, true);
  assert.equal(chatBox().view.hasFocus(), true);
  assert.equal(at.getAttribute("aria-expanded"), "false");
  click(at);
  paletteInput().value = "plan";
  paletteInput().dispatchEvent(new window.Event("input"));
  await settle(250);
  click(options().find((o) => o.dataset.kind === "chat"));
  await settle();
  assert.equal(palette().hidden, true);
  assert.deepEqual([...composer().querySelectorAll(".composer-chips .ref-chip")].map(text), ["Plan review.docx", "Q3 planning"]);
  // Picking the same one again does not add it twice.
  click(at);
  paletteInput().value = "plan";
  paletteInput().dispatchEvent(new window.Event("input"));
  await settle(250);
  click(options().find((o) => o.dataset.kind === "chat"));
  await settle();
  assert.equal(composer().querySelectorAll(".composer-chips .ref-chip").length, 2);
  click(at);
  paletteInput().value = "plan";
  paletteInput().dispatchEvent(new window.Event("input"));
  await settle(250);
  click(options().find((o) => o.dataset.kind === "mail"));
  await settle();
  click(composer().querySelector('[aria-label="Remove Supplier plan"]'));
  assert.deepEqual([...composer().querySelectorAll(".composer-chips .ref-chip")].map(text), ["Plan review.docx", "Q3 planning"]);
});

await test("sending carries the mentions as references, and the message shows them", async () => {
  routes["POST /api/chat/sessions/s-days/messages"] = (body) => ({ sse: scripted([
    { type: "start", sessionId: "s-days", messageId: "d7", userMessage: { id: "d7", role: "user", text: body.text, attachments: [], at: Date.now(),
      references: [{ kind: "file", id: "Reports/Plan review.docx", label: "Plan review.docx", detail: "Vault/Reports/Plan review.docx" },
        { kind: "chat", id: "s-q3", label: "Q3 planning" }] } },
    { type: "text", text: "Both agree." },
    { type: "done", messageId: "d8" },
  ]) });
  type("Compare these");
  pressEnter();
  await settle(80);
  const sent = calls.filter((c) => c.path === "/api/chat/sessions/s-days/messages").at(-1);
  assert.deepEqual(sent.body.references, [{ kind: "file", id: "Reports/Plan review.docx" }, { kind: "chat", id: "s-q3" }]);
  assert.equal(composer().querySelectorAll(".composer-chips .ref-chip").length, 0, "the chips go with the message");
  const last = [...document.querySelectorAll(".thread .msg-user")].at(-1);
  assert.deepEqual([...last.querySelectorAll(".ref-chip")].map(text), ["Plan review.docx", "Q3 planning"]);
  assert.match(text(lastAnswer()), /Both agree\./);
});

await test("a message can be only mentions", async () => {
  const at = composer().querySelector('[aria-label="Mention a file, email, chat or workflow"]');
  click(at);
  paletteInput().value = "plan";
  paletteInput().dispatchEvent(new window.Event("input"));
  await settle(250);
  click(options()[0]);
  await settle();
  assert.equal(chatBox().value, "");
  assert.equal(sendBtn().disabled, false);
  click(composer().querySelector('[aria-label="Remove plan.md"]'));
  assert.equal(sendBtn().disabled, true);
});

await test("when the model names the chat, the title above it changes", async () => {
  const id = location.hash.split("/").pop();
  const before = text(document.querySelector("#view-title"));
  sources[0].emit("chats", { id: "someone-else", title: "Another chat" });
  await settle(40);
  assert.equal(text(document.querySelector("#view-title")), before, "another chat's name changes nothing here");
  sources[0].emit("chats", { id, title: "VM670 release date" });
  await settle(40);
  assert.equal(text(document.querySelector("#view-title")), "VM670 release date");
});

await test("an answer that built an app says so, with Open app, and the chat shows the app it belongs to", async () => {
  const BUILT = { id: "s-app", title: "Online Retail sales dashboard", createdAt: 5, updatedAt: 5, model: null, folders: [], running: false, memory: true, app: "Online Retail sales" };
  sessions = [BUILT, ...sessions];
  routes["GET /api/chat/sessions/s-app"] = () => ({ session: BUILT, messages: [
    { id: "u1", role: "user", text: "Build me a dashboard of the Online Retail file", at: Date.now() },
    { id: "a1", role: "assistant", text: "I made it as an app.", steps: [{ id: "x", label: "Made the app Online Retail sales", status: "done", tool: "app_create" }],
      files: [], sources: [], notices: [], error: null, at: Date.now(), memory: { used: [], saved: [] },
      apps: [{ app: "Online Retail sales", name: "Online Retail sales", change: "created", key: "u1", changes: ["created", "data", "page"] }] },
  ] });
  await goTo("#/chat/s-app");
  sources[0].emit("chats", { id: "s-app", app: "Online Retail sales" });
  await settle(260);
  const chip = document.querySelector(".bar .app-chip");
  assert.equal(chip.hidden, false);
  assert.equal(text(chip), "Online Retail sales");
  assert.equal(chip.getAttribute("href"), "#/apps/Online%20Retail%20sales");
  const line = lastAnswer().querySelector(".change-line");
  assert.equal(text(line.querySelector("span:not(.sp)")), "Made Online Retail sales");
  assert.equal(byText(".change-line a", "Open app").getAttribute("href"), "#/apps/Online%20Retail%20sales");
  assert.equal(byText(".change-line button", "Undo this change"), null, "a new app has no change to undo");
  const recent = document.querySelector(".recent-list a[href='#/chat/s-app']");
  assert.ok(recent.classList.contains("two"));
  assert.equal(text(recent.querySelector(".recent-app")), "Online Retail sales", "Recent shows the app under the title");
  // A chat with no app has no chip.
  await goTo("#/chat/s-old");
  await settle(40);
  assert.equal(document.querySelector(".bar .app-chip").hidden, true);
});

/* ---------- The formatted box ---------- */

const { Slice } = await import(new URL("../static/vendor/prosemirror/prosemirror.js", import.meta.url).href);

function pasteInto(data, files = []) {
  const { view } = chatBox();
  const event = { clipboardData: { getData: (type) => data[type] ?? "", files } };
  return view.someProp("handlePaste", (f) => f(view, event, Slice.empty)) ?? false;
}

function shiftEnter() {
  editorEl().dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", shiftKey: true, bubbles: true, cancelable: true }));
}

function insert(value) {
  const { view } = chatBox();
  view.dispatch(view.state.tr.insertText(value));
}

const uploads = () => calls.filter((c) => c.path === "/api/chat/upload");

function readText(file) {
  return new Promise((resolve) => {
    const reader = new window.FileReader();
    reader.onload = () => resolve(reader.result);
    reader.readAsText(file);
  });
}

await test("lists: Shift+Enter makes the next item, an empty item ends the list, and Enter sends it as markdown", async () => {
  await goTo("#/chat");
  await settle(60);
  chatBox().value = "Compare:\n\n1. North";
  assert.equal(editorEl().querySelectorAll("ol li").length, 1, "shown as a list while written");
  shiftEnter();
  insert("South");
  assert.equal(editorEl().querySelectorAll("ol li").length, 2);
  shiftEnter();
  shiftEnter();
  insert("Thanks");
  assert.equal(editorEl().querySelectorAll("ol li").length, 2, "the empty item ended the list");
  assert.equal(chatBox().value, "Compare:\n\n1. North\n2. South\n\nThanks");
  nextStream = scripted([{ type: "text", text: "North grew." }, { type: "done", messageId: "x" }]);
  pressEnter();
  await settle(80);
  const sent = calls.filter((c) => c.method === "POST" && c.path.endsWith("/messages")).at(-1);
  assert.equal(sent.body.text, "Compare:\n\n1. North\n2. South\n\nThanks");
  const bubble = [...document.querySelectorAll(".msg-user .bubble")].at(-1);
  assert.deepEqual([...bubble.querySelectorAll("ol li")].map(text), ["North", "South"], "the sent message shows the list");
  assert.equal(chatBox().value, "");
});

await test("a pasted table becomes a table and code a code block; long ones go as an attachment", async () => {
  type("");
  const table = { "text/html": "<table><tr><td>Region</td><td>Q3</td></tr><tr><td>North</td><td>1.32 M</td></tr></table>",
    "text/plain": "Region\tQ3\nNorth\t1.32 M" };
  assert.equal(pasteInto(table), true);
  assert.equal(editorEl().querySelectorAll("table tr").length, 2, "a table to edit, not text");
  assert.equal(chatBox().value, "| Region | Q3 |\n| --- | --- |\n| North | 1.32 M |");
  type("");
  pasteInto({ "text/plain": "Region\tQ3\nSouth\t0.79 M" });
  assert.equal(chatBox().value, "| Region | Q3 |\n| --- | --- |\n| South | 0.79 M |", "tab-separated text is a table too");
  type("");
  const code = "def late(rows):\n    return [r for r in rows if r['late']]\n\nprint(late(load()))";
  assert.equal(pasteInto({ "text/plain": code }), true);
  assert.ok(editorEl().querySelector("pre"));
  assert.equal(chatBox().value, "```python\n" + code + "\n```");
  assert.equal(pasteInto({ "text/plain": code }), false, "inside a code block a paste is plain");
  type("");
  assert.equal(pasteInto({ "text/plain": "Hi team,\nthe numbers for the third quarter are in, have a look when you have a moment please." }), false, "prose stays prose");

  const before = uploads().length;
  const long = ["function grow(x) {", ...Array.from({ length: 200 }, (_, i) => `  x = x + ${i};`), "}"].join("\n");
  assert.equal(pasteInto({ "text/plain": long }), true);
  await settle(60);
  const file = uploads().at(-1).body.get("file");
  assert.equal(uploads().length, before + 1);
  assert.equal(file.name, "Pasted code.js");
  assert.match(await readText(file), /x = x \+ 199;/);
  assert.equal(chatBox().value, "", "nothing goes into the text");
  assert.ok(composer().querySelector(".composer-chips .chip"), "it shows as an attachment");
  const rows = ["Order\tAmount", ...Array.from({ length: 60 }, (_, i) => `${1000 + i}\t${i}.00`)].join("\n");
  pasteInto({ "text/plain": rows });
  await settle(60);
  const sheet = uploads().at(-1).body.get("file");
  assert.equal(sheet.name, "Pasted table.csv");
  assert.match(await readText(sheet), /^Order,Amount\n1000,0\.00\n/);
  pasteInto({}, [new window.File(["png"], "shot.png", { type: "image/png" })]);
  await settle(60);
  assert.equal(uploads().at(-1).body.get("file").name, "shot.png", "a pasted picture is attached");
  for (let chip = composer().querySelector(".composer-chips button"); chip; chip = composer().querySelector(".composer-chips button")) click(chip);
});

await test("a sent message shows formatted, and a card block or HTML in it stays text", async () => {
  routes["GET /api/chat/sessions/s-fmt"] = () => ({
    session: { id: "s-fmt", title: "Formatted", createdAt: 7, updatedAt: 7, model: null, folders: [], running: false },
    messages: [
      { id: "f1", role: "user", at: Date.now(),
        text: "Plan:\n\n- North\n- South\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n\n```ui\n{\"type\": \"stat\", \"label\": \"Sales\", \"value\": \"2.41 M\"}\n```\n\n<b>bold?</b>" },
      { id: "f2", role: "assistant", text: "Fine.", steps: [], files: [], sources: [], notices: [], error: null, at: Date.now() },
      { id: "f3", role: "user", text: "line one\nline two", at: Date.now() },
    ],
  });
  await goTo("#/chat/s-fmt");
  await settle(60);
  const [first, plain] = [...document.querySelectorAll(".msg-user .bubble")];
  assert.deepEqual([...first.querySelectorAll("ul li")].map(text), ["North", "South"]);
  assert.ok(first.querySelector("table"));
  assert.match(text(first.querySelector("pre")), /"type": "stat"/, "a ```ui block is shown as code, never as a card");
  assert.deepEqual([...first.querySelectorAll("[data-ui]")].map((n) => n.dataset.ui), ["table"], "the table only: no stat card");
  assert.equal(first.querySelector("b"), null);
  assert.match(text(first), /<b>bold\?<\/b>/);
  assert.match(text(plain), /line one\s*line two/);
});

await test("a helper is one row with its steps beneath it, folded into one line when done", async () => {
  await goTo("#/chat");
  await settle(60);
  type("Which note app should we use?");
  const wait = gate();
  nextStream = scripted([
    { type: "start", sessionId: "s-new", messageId: "h1", userMessage: { id: "h1", role: "user", text: "Which note app should we use?", attachments: [] } },
    { type: "step", id: "r", label: "Read requirements.md", status: "done", tool: "read_file" },
    { type: "step", id: "hp", label: "Helper: Compare five note apps on price", status: "running", tool: "helper" },
    { type: "step", id: "i1", label: "Searched the web for note app pricing", status: "done", tool: "web_search", parent: "hp" },
    { type: "step", id: "i2", label: "Reading Bear pricing", status: "running", tool: "web_fetch", parent: "hp" },
    { type: "confirm", id: "c9", title: "Read files outside your Vault?", detail: "~/Documents/export.zip", tool: "read_file" },
    { type: "confirmed", id: "c9", allow: true },
    { type: "step", id: "i2", label: "Read Bear pricing", status: "done", tool: "web_fetch", parent: "hp" },
    { type: "step", id: "hp", label: "Helper: Compare five note apps on price", status: "done", tool: "helper", count: 2 },
    { type: "text", text: "Obsidian fits best." },
    { type: "done", messageId: "h2" },
  ], 6, wait);
  pressEnter();
  await settle(80);
  let answer = lastAnswer();
  let helper = answer.querySelector(".step-helper");
  assert.equal(helper.dataset.open, "true", "open while it works");
  assert.equal(helper.querySelector(".helper-head").tagName, "DIV", "nothing to fold while it works");
  assert.equal(text(helper.querySelector(".helper-head .label")), "Helper: Compare five note apps on price");
  assert.ok(helper.querySelector(".helper-head .spin"));
  assert.deepEqual([...helper.querySelectorAll(".helper-steps .step")].map(text),
    ["Searched the web for note app pricing", "Reading Bear pricing"]);
  assert.deepEqual([...answer.querySelectorAll(".steps > .step")].map(text), ["Read requirements.md"], "its steps are not the chat's own");
  assert.equal(text(answer.querySelector(".guard-title")), "Read files outside your Vault?", "an OK it needs shows in the chat");
  wait.open();
  await settle(80);
  answer = lastAnswer();
  helper = answer.querySelector(".step-helper");
  assert.equal(helper.dataset.open, "false", "folded when done");
  const head = helper.querySelector("button.helper-head");
  assert.equal(head.getAttribute("aria-expanded"), "false");
  assert.equal(text(head), "Helper: Compare five note apps on price · 2 steps");
  click(head);
  assert.equal(helper.dataset.open, "true");
  assert.equal(head.getAttribute("aria-expanded"), "true");
  click(head);
  assert.equal(helper.dataset.open, "false");
});

await test("a saved helper looks the same after a reload, and a failed one says so", async () => {
  routes["GET /api/chat/sessions/s-help"] = () => ({
    session: { id: "s-help", title: "Note apps", createdAt: 8, updatedAt: 8, model: null, folders: [], running: false },
    messages: [
      { id: "g1", role: "user", text: "Which note app?", at: Date.now() },
      { id: "g2", role: "assistant", text: "Obsidian.", files: [], sources: [], notices: [], error: null, at: Date.now(), steps: [
        { id: "a", label: "Helper: Compare prices", status: "done", tool: "helper", count: 1 },
        { id: "a1", label: "Read Obsidian pricing", status: "done", tool: "web_fetch", parent: "a" },
        { id: "b", label: "Helper: Read Bear's page", status: "failed", tool: "helper", count: 1 },
        { id: "b1", label: "Read Bear pricing failed: the page did not answer", status: "failed", tool: "web_fetch", parent: "b" },
        { id: "c", label: "Searched the web for Bear price", status: "done", tool: "web_search" },
      ] },
    ],
  });
  await goTo("#/chat/s-help");
  await settle(60);
  const answer = lastAnswer();
  const [first, second] = answer.querySelectorAll(".step-helper");
  assert.equal(first.dataset.open, "false");
  assert.equal(text(first.querySelector(".helper-head")), "Helper: Compare prices · 1 step");
  assert.ok(second.classList.contains("step-failed"));
  assert.deepEqual([...answer.querySelectorAll(".steps > .step")].map(text), ["Searched the web for Bear price"]);
  click(second.querySelector(".helper-head"));
  assert.equal(text(second.querySelector(".helper-steps")), "Read Bear pricing failed: the page did not answer");
});

done();
