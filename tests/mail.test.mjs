/** Mail: accounts, folders, the list, the reader and its safe HTML, actions, compose, drafts and the outbox. */

import assert from "node:assert/strict";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { baseState, byText, calls, click, done, goTo, settle, sources, startPage, test, text } from "./_env.mjs";

const NOW = Date.now();
const HOUR = 3_600_000;

const WORK = {
  id: "a1", name: "Work", address: "sara@nordvik.example", enabled: true, canSend: true, canConnect: true,
  lastSyncAt: NOW - 5 * 60_000, lastError: null,
  folders: [
    { name: "INBOX", label: "INBOX", role: "", depth: 0, selectable: true },
    { name: "Sent", label: "Sent", role: "sent", depth: 0, selectable: true },
    { name: "Drafts", label: "Drafts", role: "drafts", depth: 0, selectable: true },
    { name: "Archive", label: "Archive", role: "archive", depth: 0, selectable: true },
    { name: "Trash", label: "Trash", role: "trash", depth: 0, selectable: true },
    { name: "Suppliers", label: "Suppliers", role: "", depth: 0, selectable: true },
    { name: "Receipts", label: "Receipts", role: "", depth: 0, selectable: true },
  ],
  special: { sent: "Sent", drafts: "Drafts", archive: "Archive", trash: "Trash" },
  unread: { INBOX: 2, Suppliers: 4 },
};
const HOME = {
  id: "a2", name: "Home", address: "sara@home.example", enabled: true, canSend: false, canConnect: true,
  lastSyncAt: NOW - HOUR, lastError: "Login failed.",
  folders: [
    { name: "INBOX", label: "INBOX", role: "", depth: 0, selectable: true },
    { name: "[Gmail]", label: "[Gmail]", role: "", depth: 0, selectable: false },
    { name: "[Gmail]/Sent Mail", label: "Sent Mail", role: "sent", depth: 0, selectable: true },
    { name: "[Gmail]/Starred", label: "Starred", role: "flagged", depth: 0, selectable: true },
    { name: "[Gmail]/Trash", label: "Trash", role: "trash", depth: 0, selectable: true },
  ],
  special: {},
  unread: {},
};

const msg = (id, accountId, folder, ago, extra = {}) => ({
  id, accountId, folder, uid: 1, messageId: `<${id}@example>`, subject: `Subject ${id}`, from: { name: `Sender ${id}`, address: `${id}@example.com` },
  to: ["sara@nordvik.example"], cc: [], dateAt: NOW - ago, snippet: `Snippet ${id}`, attachments: [], seen: true, flagged: false, answered: false, ...extra,
});

let accounts = [];
let messages = [];
let limit = 50;
let drafts = [];
let outbox = [];
let nextUpload = 1;

function resetMail() {
  messages = [
    msg("m1", "a1", "INBOX", HOUR, {
      subject: "Supplier review before Friday", from: { name: "Lena Berg", address: "lena@nordvik.example" },
      to: ["sara@nordvik.example", "omar@nordvik.example"], cc: ["priya@nordvik.example"], seen: false,
      snippet: "Can you look at the attached figures (https://track.example/x) before Friday",
      attachments: [{ name: "Supplier figures Oct.xlsx", type: "application/vnd.ms-excel", bytes: 48000 }],
    }),
    msg("m2", "a1", "INBOX", 3 * HOUR, { subject: "South region, July pricing", from: { name: "Omar Haddad", address: "omar@nordvik.example" }, seen: false }),
    msg("h1", "a2", "INBOX", 2 * HOUR, { subject: "Your order shipped", from: { name: "Shop", address: "orders@shop.example" }, to: ["sara@home.example"], seen: false }),
    msg("m3", "a1", "INBOX", 30 * HOUR, { subject: "Budget 2027 draft", flagged: true }),
    msg("m4", "a1", "INBOX", 50 * HOUR, { subject: "Office closed on Dec 24" }),
    msg("h2", "a2", "[Gmail]/Starred", 70 * HOUR, { subject: "Starred at home", flagged: true }),
    msg("s1", "a1", "Suppliers", 80 * HOUR, { subject: "Invoice 1042" }),
    msg("t1", "a1", "Trash", 90 * HOUR, { subject: "Old newsletter" }),
  ];
}
resetMail();

const BODY = {
  nodes: [
    { t: "p", c: ["Hi ", { t: "b", c: ["Sara"] }, ","] },
    { t: "img", a: { "data-remote": "0", alt: "Logo" } },
    { t: "img", a: { "data-inline": "2", alt: "Chart", width: "900" } },
    { t: "script", c: ["alert(1)"] },
    { t: "a", a: { href: "javascript:alert(1)" }, c: ["bad link"] },
    { t: "a", a: { href: "https://nordvik.example/figures", onclick: "steal()" }, c: ["good link"] },
    { t: "div", a: { style: "background: url(https://track.example/p.gif)" }, c: ["styled"] },
  ],
  blocked: 1,
  pixels: 1,
};

let render = "blocked";
let replyDraft = null;

const routes = {
  "GET /api/state": () => baseState(),
  "GET /api/egress/summary": () => baseState().egress,
  "GET /api/chat/sessions": () => ({ sessions: [] }),
  "GET /api/mail/accounts": () => ({ accounts: structuredClone(accounts), settings: { mailSendMode: "undo", mailMarkRead: true } }),
  "GET /api/mail/messages": (_, url) => {
    const p = url.searchParams;
    const q = (p.get("q") || "").toLowerCase();
    const before = Number(p.get("before") || 0);
    let rows = messages.filter((m) => m.accountId === p.get("accountId") && m.folder === p.get("folder"));
    if (q) rows = rows.filter((m) => `${m.subject} ${m.snippet}`.toLowerCase().includes(q));
    if (before) rows = rows.filter((m) => m.dateAt < before);
    rows.sort((a, b) => b.dateAt - a.dateAt);
    const unread = {};
    for (const m of messages) if (m.accountId === p.get("accountId") && !m.seen) unread[m.folder] = (unread[m.folder] ?? 0) + 1;
    return { messages: rows.slice(0, limit), more: rows.length > limit, total: rows.length, oldest: null, unread };
  },
  "GET /api/mail/drafts": () => ({ drafts }),
  "GET /api/mail/outbox": () => ({ outgoing: outbox }),
  "POST /api/mail/accounts/a1/sync": (body) => ({ ok: true, new: 2, folder: body.folder, account: accounts.find((a) => a.id === "a1") }),
  "POST /api/mail/accounts/a2/sync": () => ({ ok: true, new: 1, account: accounts.find((a) => a.id === "a2") }),
  "PATCH /api/mail/messages/m1": (body) => {
    const m = messages.find((x) => x.id === "m1");
    Object.assign(m, body);
    return { message: m };
  },
  "PATCH /api/mail/messages/m2": (body) => {
    const m = messages.find((x) => x.id === "m2");
    Object.assign(m, body);
    return { message: m };
  },
  "POST /api/mail/messages/m1/move": (body) => {
    messages = messages.filter((m) => m.id !== "m1");
    return { ok: true, movedTo: body.folder || "Trash" };
  },
  "POST /api/mail/messages/m2/move": () => ({ ok: true, movedTo: "Suppliers" }),
  "DELETE /api/mail/messages/m2": () => ({ ok: true, movedTo: "Trash" }),
  "POST /api/mail/messages/t1/move": () => ({ ok: true, movedTo: null }),
  "POST /api/mail/messages/m1/attachments/0/keep": () => ({ ok: true, path: "Mail/Lena Berg/Supplier figures Oct.xlsx" }),
  "GET /api/mail/messages/m1/attachments/0/text": () => ({ name: "Supplier figures Oct.xlsx", text: "Week 41: 3 late\nWeek 43: 5 late", summary: "1 sheet" }),
  "PUT /api/mail/messages/m1/draft": (body) => ({ draft: { id: "d-r1", messageId: "m1", ...body, updatedAt: NOW } }),
  "DELETE /api/mail/messages/m1/draft": () => ({ ok: true }),
  "POST /api/mail/send": (body) => {
    if (body.subject === "boom") throw { status: 400, kind: "bad-request", message: "Add at least one recipient." };
    const out = { id: `o${outbox.length + 1}`, accountId: body.accountId, to: body.to, cc: body.cc, bcc: body.bcc, subject: body.subject, body: body.body,
      status: "queued", scheduled: false, sendAt: Date.now() + 300_000, attachments: [], replyToId: body.replyToId };
    outbox = [out, ...outbox];
    return { outgoing: out, delaySeconds: body.delaySeconds ?? 300, scheduled: false, droppedImages: 0 };
  },
  "POST /api/mail/outbox/o1/cancel": () => {
    outbox[outbox.length - 1].status = "cancelled";
    return { outgoing: outbox[outbox.length - 1] };
  },
  "DELETE /api/mail/outbox/o1": () => { outbox = outbox.filter((o) => o.id !== "o1"); return { ok: true }; },
  "DELETE /api/mail/outbox/f1": () => { outbox = outbox.filter((o) => o.id !== "f1"); return { ok: true }; },
  "POST /api/mail/uploads": () => ({ upload: { id: `u${nextUpload++}`, name: "figures.pdf", contentType: "application/pdf", size: 2048, inline: false } }),
  "DELETE /api/mail/uploads/u1": () => ({ ok: true }),
  "POST /api/mail/new-drafts": (body) => ({ draft: { id: "nd1", ...body, updatedAt: NOW } }),
  "PUT /api/mail/new-drafts/nd1": (body) => ({ draft: { id: "nd1", ...body, updatedAt: NOW } }),
  "DELETE /api/mail/new-drafts/nd1": () => ({ ok: true }),
  "DELETE /api/mail/new-drafts/nd2": () => { drafts = drafts.filter((d) => d.id !== "nd2"); return { ok: true }; },
  "POST /api/mail/folders": (body) => {
    const account = accounts.find((a) => a.id === body.accountId);
    account.folders = [...account.folders, { name: body.name, label: body.name, role: "", depth: 0, selectable: true }];
    return { ok: true, folders: account.folders };
  },
  "POST /api/mail/folders/delete": (body) => {
    const account = accounts.find((a) => a.id === body.accountId);
    account.folders = account.folders.filter((f) => f.name !== body.name);
    return { ok: true, folders: account.folders, deletedMessages: 1 };
  },
};
for (const id of ["m1", "m2", "m3", "m4", "h1", "h2", "s1", "t1"]) {
  routes[`GET /api/mail/messages/${id}`] = () => {
    const m = messages.find((x) => x.id === id) ?? msg(id, "a1", "INBOX", HOUR);
    const payload = { message: { ...m, body: `Hi Sara,\nLine two of ${id}.`, hasHtml: id === "m1" }, draft: id === "m1" ? replyDraft : null, render };
    if (id === "m1") payload.html = structuredClone(BODY);
    return payload;
  };
}

const { document } = await startPage({ routes, hash: "#/mail" });
window.confirm = () => true;
window.prompt = () => null;
const store = await import(pathToFileURL(join(process.cwd(), "static", "js", "store.js")).href);
const folders = () => document.querySelector(".mail-folders");
const list = () => document.querySelector(".mail-items");
const reader = () => document.querySelector(".mail-reader");
const compose = () => document.querySelector(".mail-compose");
const rowIds = () => [...list().querySelectorAll(".mail-item")].map((r) => r.dataset.id);
const lastCall = (method, path) => calls.filter((c) => c.method === method && c.path === path).at(-1);
const toastText = () => text(document.querySelector(".toast"));
const tick = (ms = 60) => settle(ms);

await test("with no account the page says so and links to Settings, Mail", async () => {
  await tick();
  const link = document.querySelector('.mail-view a[href="#/settings/mail"]');
  assert.ok(link, "an Add an account link");
  assert.equal(text(link), "Add an account");
  assert.match(text(document.querySelector(".mail-view")), /No mail account yet\./);
  assert.equal(document.querySelector('.side [aria-current="page"]')?.dataset.area, "mail");
  assert.equal(text(document.querySelector(".mail-view .bar h1")), "Mail");
  assert.equal(document.querySelector('.mail-view .bar [aria-label="Sync"]').hidden, true, "nothing to sync yet");
});

await test("a live mail event brings in a new account and the three panes", async () => {
  accounts = [structuredClone(WORK), structuredClone(HOME)];
  sources[0].emit("mail", { changed: "accounts" }, "5");
  await tick(500);
  assert.ok(document.querySelector(".mail > .mail-folders"));
  assert.ok(document.querySelector(".mail > .mail-list"));
  assert.ok(document.querySelector(".mail > .mail-reader"));
  assert.match(text(reader()), /Pick a message to read\./);
});

await test("folders list the special boxes first, with unread counts", () => {
  const boxes = [...folders().querySelectorAll(".mail-boxes .mail-box")];
  assert.deepEqual(boxes.map((b) => text(b.querySelector(".mail-box-name"))), ["Inbox", "Starred", "Sent", "Drafts", "Archive", "Trash"]);
  assert.equal(text(boxes[0].querySelector(".n")), "3", "2 unread at Work and 1 at Home");
  assert.equal(boxes[0].getAttribute("aria-current"), "page");
  assert.match(text(folders().querySelector(".mail-acct")), /All accounts\s*2 accounts/);
  // All accounts: each account's own folders under its name.
  const heads = [...folders().querySelectorAll(".mail-group-head h6")].map(text);
  assert.deepEqual(heads, ["Work", "Home"]);
  const work = [...folders().querySelectorAll(".mail-group")][0];
  assert.deepEqual([...work.querySelectorAll(".mail-box-name")].map(text), ["Drafts on server", "Suppliers", "Receipts"]);
  assert.equal(text(work.querySelector('[data-box="a1:Suppliers"] .n')), "4", "the server's count until the folder is opened");
  assert.equal(text(document.querySelector(".mail-view .bar .mail-synced")), "Synced 5 min ago");
  assert.equal(text(folders().querySelector(".mail-foot")), "Home: Login failed.");
});

await test("the list merges both inboxes newest first, with sender, subject, snippet, time and marks", () => {
  assert.deepEqual(rowIds(), ["m1", "h1", "m2", "m3", "m4"]);
  const first = list().querySelector('[data-id="m1"]');
  assert.ok(first.classList.contains("unread"));
  assert.equal(text(first.querySelector(".mail-from")), "Lena Berg");
  assert.equal(text(first.querySelector(".mail-subj-text")), "Supplier review before Friday");
  assert.equal(text(first.querySelector(".mail-prev")), "Can you look at the attached figures before Friday", "links left out of the preview");
  assert.ok(first.querySelector('.mail-clip [aria-label="Has attachments"]'));
  assert.match(text(first.querySelector(".mail-time")), /^\d{1,2}:\d{2}( [AP]M)?$/);
  assert.equal(text(list().querySelector('[data-id="m4"] .mail-time')).length > 0, true);
  assert.equal(list().querySelector('[data-id="m3"] .mail-star').getAttribute("aria-pressed"), "true");
  assert.equal(text(document.querySelector(".mail-lcount")), "3 unread");
});

await test("Unread shows only unread mail, and a search asks the server", async () => {
  click(document.querySelector(".mail-filter"));
  assert.deepEqual(rowIds(), ["m1", "h1", "m2"]);
  click(document.querySelector(".mail-filter"));
  assert.equal(rowIds().length, 5);
  const box = document.querySelector('[aria-label="Search mail"]');
  box.value = "pricing";
  box.dispatchEvent(new window.Event("input"));
  await tick(400);
  const asked = calls.filter((c) => c.path === "/api/mail/messages").slice(-2);
  assert.ok(asked.every((c) => new URLSearchParams(c.query).get("q") === "pricing"));
  assert.deepEqual(rowIds(), ["m2"]);
  box.value = "nothing like this";
  box.dispatchEvent(new window.Event("input"));
  await tick(400);
  assert.equal(text(list()), "Nothing matches.");
  box.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape" }));
  await tick();
  assert.equal(rowIds().length, 5);
});

await test("Starred uses the account's Starred folder, or the starred mail in its inbox", async () => {
  click(byText(".mail-boxes .mail-box", "Starred"));
  await tick();
  assert.deepEqual(rowIds(), ["m3", "h2"]);
  const asked = calls.filter((c) => c.path === "/api/mail/messages").slice(-2).map((c) => new URLSearchParams(c.query).get("folder"));
  assert.deepEqual(asked.sort(), ["INBOX", "[Gmail]/Starred"]);
  assert.equal(text(document.querySelector(".mail-ltitle")), "Starred");
});

await test("older mail loads in pages, in date order across accounts", async () => {
  limit = 2;
  click(byText(".mail-boxes .mail-box", "Inbox"));
  await tick();
  // Work stopped at m2 (3 h) with more to come, so Home's rows stop there too.
  assert.deepEqual(rowIds(), ["m1", "h1", "m2"]);
  click(byText(".mail-more button", "Load older"));
  await tick();
  assert.deepEqual(rowIds(), ["m1", "h1", "m2", "m3", "m4"]);
  const before = calls.filter((c) => c.path === "/api/mail/messages").slice(-2).map((c) => Number(new URLSearchParams(c.query).get("before")));
  assert.ok(before.every((b) => b === messages.find((m) => m.id === "m2").dateAt));
  assert.equal(document.querySelector(".mail-more"), null);
  limit = 50;
});

await test("picking one account shows its folders under Folders", async () => {
  click(folders().querySelector(".mail-acct"));
  click(byText(".mail-acct-menu .menu-item", "Work"));
  await tick();
  assert.match(text(folders().querySelector(".mail-acct")), /Work\s*sara@nordvik\.example/);
  assert.deepEqual([...folders().querySelectorAll(".mail-group-head h6")].map(text), ["Folders"]);
  assert.deepEqual(rowIds(), ["m1", "m2", "m3", "m4"]);
  assert.equal(text(folders().querySelector('[data-box="inbox"] .n')), "2");
  click(folders().querySelector('[data-box="a1:Suppliers"]'));
  await tick();
  assert.deepEqual(rowIds(), ["s1"]);
  assert.equal(text(document.querySelector(".mail-ltitle")), "Suppliers");
  assert.equal(folders().querySelector('[data-box="a1:Suppliers"] .n'), null, "the count now comes from the cache: nothing unread");
  click(folders().querySelector('[data-box="inbox"]'));
  await tick();
});

await test("opening a message shows its header and a safe body, and marks it read", async () => {
  // jsdom lays nothing out: a To or Cc line is "too wide" past 280 px at 7 px a letter.
  const wide = (get) => ({ configurable: true, get() { return this.classList?.contains("fold-line") ? get(this) : 0; } });
  Object.defineProperty(window.HTMLElement.prototype, "scrollWidth", wide((node) => node.textContent.length * 7));
  Object.defineProperty(window.HTMLElement.prototype, "clientWidth", wide(() => 280));
  click(list().querySelector('[data-id="m1"] .mail-open'));
  await tick(80);
  assert.equal(window.location.hash, "#/mail/m1");
  assert.equal(text(reader().querySelector(".mail-rsubject")), "Supplier review before Friday");
  assert.match(text(reader().querySelector(".mail-who")), /Lena Berg <lena@nordvik\.example>/);
  const [toLine, ccLine] = reader().querySelectorAll(".mail-heads .fold");
  assert.equal(text(toLine.querySelector(".fold-line")), "sara@nordvik.example, omar@nordvik.example", "To keeps to one line");
  assert.equal(text(ccLine.querySelector(".fold-line")), "priya@nordvik.example");
  assert.equal(toLine.querySelector(".fold-btn").hidden, false, "a line too wide for its row offers the rest");
  assert.equal(text(toLine.querySelector(".fold-btn")), "Show all 2");
  assert.equal(toLine.querySelector(".fold-btn").getAttribute("aria-label"), "Show all 2 in To");
  assert.equal(ccLine.querySelector(".fold-btn").hidden, true, "a line that fits offers nothing");
  click(toLine.querySelector(".fold-btn"));
  await tick();
  const heads = reader().querySelector(".mail-heads");
  assert.match(text(heads), /To\s*sara@nordvik\.example, omar@nordvik\.example\s*Show less\s*Cc\s*priya@nordvik\.example/);
  assert.equal(heads.querySelector(".fold.open .fold-btn").getAttribute("aria-expanded"), "true");
  assert.equal(heads.querySelectorAll(".fold.open").length, 1, "only To opened");
  click(heads.querySelector(".fold.open .fold-btn"));
  await tick();
  assert.equal(reader().querySelectorAll(".mail-heads .fold.open").length, 0);
  delete window.HTMLElement.prototype.scrollWidth;
  delete window.HTMLElement.prototype.clientWidth;
  const body = reader().querySelector(".mailhtml");
  assert.equal(text(body.querySelector("b")), "Sara");
  assert.equal(body.querySelector("script"), null);
  assert.ok(!text(body).includes("alert(1)"));
  const bad = byText(".mailhtml a", "bad link");
  assert.equal(bad.hasAttribute("href"), false);
  const good = byText(".mailhtml a", "good link");
  assert.equal(good.getAttribute("href"), "https://nordvik.example/figures");
  assert.equal(good.getAttribute("target"), "_blank");
  assert.equal(good.getAttribute("rel"), "noopener noreferrer nofollow");
  assert.equal(good.hasAttribute("onclick"), false);
  assert.equal(byText(".mailhtml div", "styled").hasAttribute("style"), false, "a style that loads a URL is dropped");
  const inline = body.querySelector('img[alt="Chart"]');
  assert.equal(inline.getAttribute("src"), "/api/mail/messages/m1/inline/2");
  assert.equal(inline.hasAttribute("width"), false);
  assert.equal(body.querySelector('img[alt="Logo"]'), null, "the remote image waits");
  assert.equal(text(body.querySelector(".mailhtml-blocked")), "Logo (image not loaded)");
  assert.deepEqual(lastCall("PATCH", "/api/mail/messages/m1").body, { seen: true });
  assert.equal(list().querySelector('[data-id="m1"]').classList.contains("unread"), false);
  assert.equal(text(folders().querySelector('[data-box="inbox"] .n')), "1");
  assert.ok(list().querySelector('[data-id="m1"]').classList.contains("on"));
  // In a narrow window the message takes the list's place; this link goes back to it.
  const back = reader().querySelector(".mail-rtools > .mail-back");
  assert.equal(back, reader().querySelector(".mail-rtools").firstElementChild);
  assert.equal(back.getAttribute("href"), "#/mail");
  assert.equal(back.getAttribute("aria-label"), "Back to the list");
});

await test("Show images loads remote images through the server", async () => {
  const bar = reader().querySelector(".mailbar");
  assert.match(text(bar), /1 image not loaded, 1 tracking pixel removed\./);
  click(byText(".mailbar button", "Show images"));
  assert.equal(reader().querySelector('.mailhtml img[alt="Logo"]').getAttribute("src"), "/api/mail/messages/m1/remote/0");
  assert.match(text(reader().querySelector(".mailbar")), /Images loaded through Project Athena\. 1 tracking pixel removed\./);
});

await test("attachments: download, Save to Vault and the text inside", async () => {
  const att = reader().querySelector(".mail-att");
  assert.match(text(att), /Supplier figures Oct\.xlsx\s*47 KB/);
  const download = byText(".mail-att a", "Download");
  assert.equal(download.getAttribute("href"), "/api/mail/messages/m1/attachments/0");
  assert.equal(download.getAttribute("download"), "Supplier figures Oct.xlsx");
  click(byText(".mail-att button", "Save to Vault"));
  await tick();
  assert.ok(lastCall("POST", "/api/mail/messages/m1/attachments/0/keep"));
  assert.equal(toastText(), "Saved to the Vault: Mail/Lena Berg/Supplier figures Oct.xlsx");
  click(byText(".mail-att button", "Open text"));
  await tick();
  assert.match(text(reader().querySelector(".mail-att-text pre")), /Week 41: 3 late Week 43: 5 late/);
  click(byText(".mail-att button", "Hide text"));
  assert.equal(reader().querySelector(".mail-att-text"), null);
});

await test("star and mark unread change the flags on the server", async () => {
  click(reader().querySelector(".mail-tool-star"));
  await tick();
  assert.deepEqual(lastCall("PATCH", "/api/mail/messages/m1").body, { flagged: true });
  assert.equal(reader().querySelector(".mail-tool-star").getAttribute("aria-pressed"), "true");
  assert.ok(list().querySelector('[data-id="m1"] .mail-star').classList.contains("on"));
  click(reader().querySelector('[aria-label="Mark unread"]'));
  await tick();
  assert.deepEqual(lastCall("PATCH", "/api/mail/messages/m1").body, { seen: false });
  assert.ok(list().querySelector('[data-id="m1"]').classList.contains("unread"));
  assert.equal(text(folders().querySelector('[data-box="inbox"] .n')), "2");
});

await test("Reply quotes the message and sends with its thread; the outbox can undo", async () => {
  click(byText(".mail-rtools button", "Reply"));
  await tick();
  const card = compose();
  assert.equal(card.getAttribute("aria-label"), "Reply");
  assert.deepEqual([...card.querySelectorAll('[data-field="to"] .mail-addr > span')].map(text), ["lena@nordvik.example"]);
  assert.equal(card.querySelector('[aria-label="Subject"]').value, "Re: Supplier review before Friday");
  const editor = card.querySelector(".mail-editor");
  assert.match(text(editor.querySelector("[data-mail-quote]")), /wrote:\s*Hi Sara,\s*Line two of m1\./);
  assert.ok(editor.querySelector("[data-mail-quote] blockquote"));
  editor.prepend(Object.assign(document.createElement("div"), { textContent: "Looks good to me." }));
  editor.dispatchEvent(new window.Event("input", { bubbles: true }));
  click(byText(".mail-cfoot button", "Send"));
  await tick(80);
  const sent = lastCall("POST", "/api/mail/send").body;
  assert.equal(sent.accountId, "a1");
  assert.deepEqual(sent.to, ["lena@nordvik.example"]);
  assert.equal(sent.replyToId, "m1");
  assert.match(sent.body, /^Looks good to me\.\n\nOn .* Lena Berg wrote:\nHi Sara,\nLine two of m1\.$/);
  assert.match(sent.html, /<blockquote>/);
  assert.equal(compose(), null, "the card closes after Send");
  assert.equal(toastText(), "Sending in 5 min. You can still undo.");
  const row = document.querySelector('.mail-outbox .mail-out-row[data-status="queued"]');
  assert.match(text(row), /Re: Supplier review before Friday to lena@nordvik\.example\s*Sends in 5 min\s*Undo/);
  click(byText(".mail-out-row button", "Undo"));
  await tick(80);
  assert.ok(lastCall("POST", "/api/mail/outbox/o1/cancel"));
  assert.ok(lastCall("DELETE", "/api/mail/outbox/o1"));
  assert.equal(document.querySelector(".mail-outbox").hidden, true);
  assert.ok(compose(), "the message comes back to the composer");
  assert.equal(compose().querySelector('[aria-label="Subject"]').value, "Re: Supplier review before Friday");
  assert.match(text(compose().querySelector(".mail-editor")), /Looks good to me\./);
  window.confirm = () => true;
  click(compose().querySelector('[aria-label="Discard"]'));
  await tick();
  assert.equal(compose(), null);
});

await test("Reply all copies everyone except you; a reply draft is kept under the message", async () => {
  click(byText(".mail-rtools button", "Reply all"));
  await tick();
  const card = compose();
  assert.deepEqual([...card.querySelectorAll('[data-field="cc"] .mail-addr > span')].map(text), ["omar@nordvik.example", "priya@nordvik.example"]);
  assert.equal(card.querySelector('[data-field="cc"]').hidden, false);
  const editor = card.querySelector(".mail-editor");
  editor.prepend(Object.assign(document.createElement("div"), { textContent: "Thanks all." }));
  click(byText(".mail-cfoot button", "Save draft"));
  await tick();
  const put = lastCall("PUT", "/api/mail/messages/m1/draft").body;
  assert.equal(put.body, "Thanks all.", "the quote is not saved with the draft");
  assert.deepEqual(put.cc, ["omar@nordvik.example", "priya@nordvik.example"]);
  assert.equal(toastText(), "Draft saved.");
  click(card.querySelector('[aria-label="Close"]'));
  await tick();
  assert.equal(compose(), null);
  replyDraft = { id: "d-r1", messageId: "m1", body: "Thanks all.", to: null, cc: ["omar@nordvik.example"], subject: null };
  await goTo("#/mail/m2");
  await goTo("#/mail/m1");
  await tick();
  assert.match(text(reader().querySelector(".mail-draftnote")), /You have a draft reply\./);
  click(byText(".mail-draftnote button", "Open draft"));
  await tick();
  assert.match(text(compose().querySelector(".mail-editor")), /^Thanks all\./);
  assert.deepEqual([...compose().querySelectorAll('[data-field="cc"] .mail-addr > span')].map(text), ["omar@nordvik.example"]);
  click(compose().querySelector('[aria-label="Discard"]'));
  await tick();
  assert.ok(lastCall("DELETE", "/api/mail/messages/m1/draft"), "discarding drops the saved draft");
  replyDraft = null;
});

await test("Forward starts with an empty To and the original under it", async () => {
  click(byText(".mail-rtools button", "Forward"));
  await tick();
  assert.equal(compose().querySelector('[aria-label="Subject"]').value, "Fwd: Supplier review before Friday");
  assert.equal(compose().querySelectorAll('[data-field="to"] .mail-addr').length, 0);
  assert.match(text(compose().querySelector('[data-mail-quote="forward"]')), /Forwarded message.*From: Lena Berg <lena@nordvik\.example>.*Subject: Supplier review before Friday/);
  click(compose().querySelector('[aria-label="Discard"]'));
  await tick();
});

await test("archive, move and delete take the message out and open the next one", async () => {
  click(reader().querySelector('[aria-label="Archive"]'));
  await tick(80);
  assert.deepEqual(lastCall("POST", "/api/mail/messages/m1/move").body, { folder: "Archive" });
  assert.equal(toastText(), "Archived.");
  assert.ok(!rowIds().includes("m1"));
  assert.equal(window.location.hash, "#/mail/m2");
  assert.equal(text(reader().querySelector(".mail-rsubject")), "South region, July pricing");
  click(reader().querySelector('[aria-label="Move to folder"]'));
  assert.deepEqual([...reader().querySelectorAll(".menu-item")].map(text), ["Sent", "Drafts", "Archive", "Trash", "Suppliers", "Receipts"]);
  click(byText(".mail-reader .menu-item", "Suppliers"));
  await tick(80);
  assert.deepEqual(lastCall("POST", "/api/mail/messages/m2/move").body, { folder: "Suppliers" });
  assert.equal(toastText(), "Moved to Suppliers.");
  assert.equal(window.location.hash, "#/mail/m3");
  await goTo("#/mail/m2");
  await tick();
  click(reader().querySelector('[aria-label="Delete"]'));
  await tick(80);
  assert.ok(lastCall("DELETE", "/api/mail/messages/m2"));
  assert.equal(toastText(), "Moved to Trash.");
});

await test("deleting from Trash asks first and deletes for good", async () => {
  let asked = "";
  window.confirm = (q) => { asked = q; return true; };
  click(folders().querySelector('[data-box="trash"]'));
  await tick();
  assert.equal(window.location.hash, "#/mail");
  assert.match(text(reader()), /Pick a message to read\./);
  await goTo("#/mail/t1");
  await tick();
  click(reader().querySelector('[aria-label="Delete"]'));
  await tick();
  assert.equal(asked, "Delete this message for good? This cannot be undone.");
  assert.deepEqual(lastCall("POST", "/api/mail/messages/t1/move").body, { permanent: true });
  window.confirm = () => true;
  click(folders().querySelector('[data-box="inbox"]'));
  await tick();
});

await test("a new message: address chips, Cc and Bcc, an attachment, drafts saved as typed", async () => {
  click(folders().querySelector(".mail-write"));
  await tick();
  const card = compose();
  assert.equal(card.getAttribute("aria-label"), "New message");
  const to = card.querySelector('input[aria-label="To"]');
  to.value = "anna@nordvik.example, not an address";
  to.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  const chips = [...card.querySelectorAll('[data-field="to"] .mail-addr')];
  assert.deepEqual(chips.map((c) => text(c.querySelector("span"))), ["anna@nordvik.example", "not an address"]);
  assert.ok(chips[1].classList.contains("bad"));
  click(byText(".mail-cfoot button", "Send"));
  await tick();
  assert.equal(text(card.querySelector(".mail-cerror")), "not an address does not look like an email address.");
  click(chips[1].querySelector("button"));
  to.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Backspace", bubbles: true }));
  assert.equal(card.querySelectorAll('[data-field="to"] .mail-addr').length, 0, "Backspace on an empty field takes the last chip back");
  to.value = "anna@nordvik.example";
  to.dispatchEvent(new window.Event("blur"));
  assert.equal(card.querySelector('[data-field="cc"]').hidden, true);
  click(byText(".mail-cmore", "Cc Bcc"));
  assert.equal(card.querySelector('[data-field="cc"]').hidden, false);
  const bcc = card.querySelector('input[aria-label="Bcc"]');
  bcc.value = "lena@nordvik.example";
  bcc.dispatchEvent(new window.Event("blur"));
  const subject = card.querySelector('[aria-label="Subject"]');
  subject.value = "Figures";
  subject.dispatchEvent(new window.Event("input"));
  assert.equal(text(card.querySelector(".mail-ctitle")), "Figures");
  const picker = card.querySelector('input[type="file"]');
  Object.defineProperty(picker, "files", { value: [new window.File(["%PDF"], "figures.pdf", { type: "application/pdf" })], configurable: true });
  picker.dispatchEvent(new window.Event("change"));
  await tick();
  assert.match(text(card.querySelector(".mail-cfiles")), /figures\.pdf\s*2 KB/);
  card.querySelector(".mail-editor").append(Object.assign(document.createElement("div"), { textContent: "Attached." }));
  card.querySelector(".mail-editor").dispatchEvent(new window.Event("input", { bubbles: true }));
  await tick(1700);
  const saved = lastCall("POST", "/api/mail/new-drafts").body;
  assert.deepEqual(saved, { accountId: "a1", to: ["anna@nordvik.example"], cc: [], subject: "Figures", body: "Attached." });
  assert.equal(text(card.querySelector(".mail-cstatus")), "Draft saved");
  click(byText(".mail-cfoot button", "Save draft"));
  await tick();
  assert.ok(lastCall("PUT", "/api/mail/new-drafts/nd1"), "the second save updates the same draft");
  click(byText(".mail-cfoot button", "Send"));
  await tick(80);
  const sent = lastCall("POST", "/api/mail/send").body;
  assert.deepEqual(sent.bcc, ["lena@nordvik.example"]);
  assert.deepEqual(sent.attachmentIds, ["u1"]);
  assert.equal(sent.newDraftId, "nd1");
  assert.equal(sent.replyToId, null);
  outbox = [];
});

await test("Discard asks, then drops the uploads and the saved draft", async () => {
  let asked = "";
  window.confirm = (q) => { asked = q; return true; };
  nextUpload = 1;
  click(folders().querySelector(".mail-write"));
  await tick();
  const card = compose();
  const picker = card.querySelector('input[type="file"]');
  Object.defineProperty(picker, "files", { value: [new window.File(["%PDF"], "figures.pdf", { type: "application/pdf" })], configurable: true });
  picker.dispatchEvent(new window.Event("change"));
  await tick();
  const subject = card.querySelector('[aria-label="Subject"]');
  subject.value = "Draft to drop";
  subject.dispatchEvent(new window.Event("input"));
  click(byText(".mail-cfoot button", "Save draft"));
  await tick();
  click(card.querySelector('[aria-label="Discard"]'));
  await tick();
  assert.equal(asked, "Discard this message?");
  assert.ok(lastCall("DELETE", "/api/mail/uploads/u1"));
  assert.ok(lastCall("DELETE", "/api/mail/new-drafts/nd1"));
  assert.equal(compose(), null);
  window.confirm = () => true;
});

await test("with send mode confirm, Send asks first", async () => {
  store.setPrefs({ mailSendMode: "confirm" });
  const before = calls.filter((c) => c.path === "/api/mail/send").length;
  let asked = "";
  window.confirm = (q) => { asked = q; return false; };
  click(folders().querySelector(".mail-write"));
  await tick();
  const to = compose().querySelector('input[aria-label="To"]');
  to.value = "anna@nordvik.example";
  to.dispatchEvent(new window.Event("blur"));
  click(byText(".mail-cfoot button", "Send"));
  await tick();
  assert.equal(asked, "Send this message to anna@nordvik.example?");
  assert.equal(calls.filter((c) => c.path === "/api/mail/send").length, before, "nothing sent when the answer is no");
  window.confirm = () => true;
  click(compose().querySelector('[aria-label="Discard"]'));
  await tick();
  store.setPrefs({ mailSendMode: "undo" });
});

await test("a message that did not send says why, and can be retried or dismissed", async () => {
  outbox = [{ id: "f1", accountId: "a1", to: ["anna@nordvik.example"], cc: [], bcc: [], subject: "Quarterly", body: "Hi", status: "failed",
    error: "550 Mailbox unavailable", attachments: [], scheduled: false, sendAt: NOW, replyToId: null }];
  sources[0].emit("mail", { changed: "outbox" }, "20");
  await tick(500);
  const row = document.querySelector('.mail-out-row[data-status="failed"]');
  assert.match(text(row), /Not sent: Quarterly\s*550 Mailbox unavailable/);
  click(byText(".mail-out-row button", "Retry"));
  await tick(80);
  const sent = lastCall("POST", "/api/mail/send").body;
  assert.equal(sent.subject, "Quarterly");
  assert.equal(sent.delaySeconds, 0);
  assert.ok(lastCall("DELETE", "/api/mail/outbox/f1"));
  assert.equal(toastText(), "Sending again.");
  outbox = [];
});

await test("Drafts lists drafts written here; one opens in the composer and one is deleted", async () => {
  drafts = [
    { id: "nd2", kind: "new", accountId: "a1", to: ["omar@nordvik.example"], cc: [], subject: "Pricing notes", body: "First pass.", updatedAt: NOW - HOUR },
  ];
  click(folders().querySelector('[data-box="drafts"]'));
  await tick();
  assert.equal(text(document.querySelector(".mail-ltitle")), "Drafts");
  assert.equal(text(folders().querySelector('[data-box="drafts"] .n')), "1");
  const row = list().querySelector('[data-id="nd2"]');
  assert.match(text(row), /To omar@nordvik\.example.*Pricing notes\s*First pass\./);
  click(row.querySelector(".mail-open"));
  await tick();
  assert.equal(compose().querySelector('[aria-label="Subject"]').value, "Pricing notes");
  assert.match(text(compose().querySelector(".mail-editor")), /First pass\./);
  click(compose().querySelector('[aria-label="Close"]'));
  await tick();
  click(row.querySelector('[aria-label="Delete draft"]'));
  await tick();
  assert.ok(lastCall("DELETE", "/api/mail/new-drafts/nd2"));
  assert.equal(text(list()), "No drafts.");
});

await test("folders can be created and deleted", async () => {
  window.prompt = () => "Projects";
  click(folders().querySelector('.mail-group-head [aria-label="New folder in Work"]'));
  await tick();
  assert.deepEqual(lastCall("POST", "/api/mail/folders").body, { accountId: "a1", name: "Projects" });
  assert.ok(folders().querySelector('[data-box="a1:Projects"]'));
  window.prompt = () => "Wrong";
  click(folders().querySelector('[aria-label="Delete folder Projects"]'));
  await tick();
  assert.equal(toastText(), "The name did not match. Nothing was deleted.");
  window.prompt = () => "Projects";
  click(folders().querySelector('[aria-label="Delete folder Projects"]'));
  await tick();
  assert.deepEqual(lastCall("POST", "/api/mail/folders/delete").body, { accountId: "a1", name: "Projects", confirm: "Projects" });
  assert.equal(folders().querySelector('[data-box="a1:Projects"]'), null);
  window.prompt = () => null;
});

await test("Sync fetches the folder on show and says what came in", async () => {
  click(folders().querySelector('[data-box="inbox"]'));
  await tick();
  click(document.querySelector('.mail-view .bar [aria-label="Sync"]'));
  await tick(80);
  assert.deepEqual(lastCall("POST", "/api/mail/accounts/a1/sync").body, { folder: "INBOX" });
  assert.equal(toastText(), "2 new messages.");
});

await test("a live mail event reloads the list", async () => {
  messages.push(msg("m9", "a1", "INBOX", 60_000, { subject: "Just in", seen: false }));
  sources[0].emit("mail", { changed: "messages" }, "30");
  await tick(500);
  assert.equal(rowIds()[0], "m9");
  assert.equal(text(folders().querySelector('[data-box="inbox"] .n')), "1", "m9 is the one unread message left");
});

await test("in always mode remote images load at once; plain mail is a text node", async () => {
  render = "always";
  messages.push(msg("m1", "a1", "INBOX", 2 * 60_000, { subject: "Again", seen: true }));
  await goTo("#/mail/m1");
  await tick();
  assert.equal(reader().querySelector(".mailbar"), null);
  assert.equal(reader().querySelector('.mailhtml img[alt="Logo"]').getAttribute("src"), "/api/mail/messages/m1/remote/0");
  await goTo("#/mail/m3");
  await tick();
  const body = reader().querySelector(".mail-body.text");
  assert.equal(body.textContent, "Hi Sara,\nLine two of m3.");
  assert.equal(body.children.length, 0);
  render = "blocked";
});

await test("an account that cannot send has Reply turned off", async () => {
  click(folders().querySelector(".mail-acct"));
  click(byText(".mail-acct-menu .menu-item", "Home"));
  await tick();
  await goTo("#/mail/h1");
  await tick();
  const reply = byText(".mail-rtools button", "Reply");
  assert.equal(reply.disabled, true);
  assert.match(reply.getAttribute("title"), /cannot send yet/);
  assert.equal(folders().querySelector(".mail-group-head h6").textContent, "Folders");
});

await test("subfolders sit under their parent, folded until opened, and the choice is kept", async () => {
  const outlook = structuredClone(WORK);
  outlook.folders = [
    { name: "INBOX", label: "Inbox", role: "inbox", depth: 0, selectable: true },
    { name: "INBOX/Projects", label: "Inbox/Projects", role: "", depth: 1, selectable: true },
    { name: "Sent", label: "Sent", role: "sent", depth: 0, selectable: true },
    { name: "Sent/2024", label: "Sent/2024", role: "", depth: 1, selectable: true },
    { name: "Reports", label: "Reports", role: "", depth: 0, selectable: true },
    { name: "Reports-old", label: "Reports-old", role: "", depth: 0, selectable: true },
    { name: "Reports/Sales", label: "Reports/Sales", role: "", depth: 1, selectable: true },
    { name: "Reports/Sales/2026", label: "Reports/Sales/2026", role: "", depth: 2, selectable: true },
    { name: "Reports/HR", label: "Reports/HR", role: "", depth: 1, selectable: true },
    { name: "Clients/Fabrikam", label: "Clients/Fabrikam", role: "", depth: 1, selectable: true },
  ];
  outlook.special = { sent: "Sent" };
  outlook.unread = { "Reports/Sales": 3, "Reports/Sales/2026": 1, "INBOX/Projects": 2 };
  accounts = [outlook];
  localStorage.removeItem("athena-lite.mail.openFolders");
  sources[0].emit("mail", { changed: "accounts" }, "40");
  await tick(500);
  const group = () => folders().querySelector(".mail-group");
  const names = () => [...group().querySelectorAll(".mail-box-name")].map(text);
  assert.deepEqual(names(), ["Reports", "Reports-old", "Clients"], "only the top level, a look-alike name is not a child");
  const reports = group().querySelector('[data-box="a1:Reports"]').closest(".mail-box-row");
  assert.equal(text(reports.querySelector(".n")), "4", "a folded folder shows the unread mail inside it");
  assert.equal(group().querySelector('[data-box="a1:Clients"]'), null, "a parent with no mail of its own only folds");
  const twisty = reports.querySelector(".mail-twisty");
  assert.equal(twisty.getAttribute("aria-expanded"), "false");
  assert.equal(twisty.getAttribute("aria-label"), "Show folders in Reports");
  click(twisty);
  await tick();
  assert.deepEqual(names(), ["Reports", "Sales", "HR", "Reports-old", "Clients"], "children by their own name, in the server's order");
  const sales = group().querySelector('[data-box="a1:Reports/Sales"]').closest(".mail-box-row");
  assert.equal(sales.style.getPropertyValue("--depth").trim(), "1");
  assert.equal(text(sales.querySelector(".n")), "4", "its own 3 and 1 folded inside");
  assert.equal(group().querySelector('[data-box="a1:Reports/Sales"]').getAttribute("title"), "Reports/Sales");
  assert.equal(text(group().querySelector('[data-box="a1:Reports"]').closest(".mail-box-row").querySelector(".n") ?? { textContent: "" }), "", "unfolded: only its own count");
  assert.deepEqual(JSON.parse(localStorage.getItem("athena-lite.mail.openFolders")), ["a1:Reports"]);
  // One account: subfolders of Inbox and Sent sit under those boxes.
  const boxes = () => folders().querySelector(".mail-boxes");
  const inboxRow = boxes().querySelector('[data-box="inbox"]').closest(".mail-box-row");
  assert.equal(inboxRow.querySelector(".mail-twisty").getAttribute("aria-label"), "Show folders in Inbox");
  click(inboxRow.querySelector(".mail-twisty"));
  await tick();
  const projects = boxes().querySelector('[data-box="a1:INBOX/Projects"]');
  assert.equal(text(projects.querySelector(".mail-box-name")), "Projects");
  assert.ok(boxes().querySelector('[data-box="a1:INBOX/Projects"]').closest(".mail-box-row").previousElementSibling.querySelector('[data-box="inbox"]'), "right under Inbox");
  assert.ok(boxes().querySelector('[data-box="sent"]').closest(".mail-box-row").querySelector("button.mail-twisty"), "Sent has its own subfolder");
  // Opening a folder inside a folded one keeps it in view; the choice survives a reload.
  click(group().querySelector('[data-box="a1:Reports"]').closest(".mail-box-row").querySelector(".mail-twisty"));
  await tick();
  assert.deepEqual(names(), ["Reports", "Reports-old", "Clients"]);
  click(group().querySelector('[data-box="a1:Reports"]').closest(".mail-box-row").querySelector(".mail-twisty"));
  await tick();
  click(group().querySelector('[data-box="a1:Reports/Sales"]'));
  await tick();
  assert.equal(group().querySelector('[data-box="a1:Reports/Sales"]').getAttribute("aria-current"), "page");
  assert.deepEqual(JSON.parse(localStorage.getItem("athena-lite.mail.openFolders")).sort(), ["a1:Reports", "a1:inbox"]);
});

await test("with several accounts, each keeps its Inbox subfolders in its own group", async () => {
  const outlook = structuredClone(WORK);
  outlook.folders = [
    { name: "INBOX", label: "Inbox", role: "inbox", depth: 0, selectable: true },
    { name: "INBOX/Projects", label: "Inbox/Projects", role: "", depth: 1, selectable: true },
  ];
  accounts = [outlook, structuredClone(HOME)];
  localStorage.setItem("athena-lite.mail.account", "");
  sources[0].emit("mail", { changed: "accounts" }, "41");
  await tick(500);
  click(folders().querySelector(".mail-acct"));
  click(byText(".mail-acct-menu .menu-item", "All accounts"));
  await tick();
  const work = folders().querySelector(".mail-group");
  assert.deepEqual([...work.querySelectorAll(".mail-box-name")].map(text), ["Inbox"]);
  assert.equal(folders().querySelector(".mail-boxes button.mail-twisty"), null, "the shared Inbox box does not fold");
  click(work.querySelector(".mail-twisty"));
  await tick();
  assert.deepEqual([...folders().querySelector(".mail-group").querySelectorAll(".mail-box-name")].map(text), ["Inbox", "Projects"]);
  accounts = [structuredClone(WORK), structuredClone(HOME)];
  sources[0].emit("mail", { changed: "accounts" }, "42");
  await tick(500);
});

done();
