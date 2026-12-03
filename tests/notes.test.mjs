/** Notes: the folders, the grouped list, opening a note, typing saves, pin, move, delete with a confirm,
 *  search, new folders, live updates that refresh the list without repainting the open note, [[links]],
 *  the narrow layout, and markdown in and out of the editor. */

import assert from "node:assert/strict";
import { baseState, byText, calls, click, done, settle, sources, startPage, test, text } from "./_env.mjs";

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const now = Date.now();
const today = new Date(new Date(now).setHours(10, 41, 0, 0)).getTime();
const earlyToday = new Date(new Date(now).setHours(0, 5, 0, 0)).getTime();
const yesterday = today - DAY;
const lastWeek = today - 3 * DAY;
const longAgo = today - 40 * DAY;

let disk = {};
let mtimeSeq = 1000;
function note(path, body, updatedAt, extra = {}) {
  const parts = path.split("/");
  const title = parts.at(-1).replace(/\.md$/, "");
  const line = body.split("\n").map((l) => l.replace(/^[#>\-*\s[\]x]+/, "").trim()).find(Boolean) ?? "";
  return { path, title, folder: parts.slice(1, -1).join("/"), line, pinned: false, created: updatedAt, updatedAt, mtime: (mtimeSeq += 1), body, ...extra };
}
function reset() {
  disk = {};
  for (const n of [
    note("Notes/Site visits/Linden Street site visit.md", "Second fix on floors 3 and 4 is done.\n\n### Snags\n\n- [x] Unit 12: kitchen socket loose\n- [ ] Unit 14: hallway light switch upside down\n\nSee [[Call with Brightline Supply]] for the new prices.\n", today, { pinned: true }),
    note("Notes/Suppliers/Call with Brightline Supply.md", "Cable prices go up 6% from January.\n", today - HOUR),
    note("Notes/Ideas for the Q1 newsletter.md", "Short piece on EV chargers at home.\n", yesterday),
    note("Notes/Van servicing dates.md", "Van 2 due on Dec 4.\n", lastWeek, { pinned: true }),
    note("Notes/Quote checklist.md", "Site address, access, parking, materials.\n", longAgo),
  ]) disk[n.path] = n;
}
reset();
let folders = ["Meetings", "Site visits", "Suppliers"];
const summary = ({ body, ...rest }) => rest;
const listing = () => {
  const notes = Object.values(disk).sort((a, b) => b.updatedAt - a.updatedAt).map(summary);
  return {
    vault: true, notes, total: notes.length, pinned: notes.filter((n) => n.pinned).length,
    folders: folders.map((f) => ({ path: f, name: f, count: notes.filter((n) => n.folder === f).length })),
  };
};
const fail = (status, kind, message) => Object.assign(new Error(message), { status, kind });
let conflictNext = false;

const routes = {
  "GET /api/state": () => baseState(),
  "GET /api/egress/summary": () => baseState().egress,
  "GET /api/chat/sessions": () => ({ sessions: [] }),
  "GET /api/notes": () => listing(),
  "GET /api/notes/note": (_b, url) => {
    const found = disk[url.searchParams.get("path")];
    if (!found) throw fail(404, "not-found", "That note is not in the Notes folder.");
    return { note: { ...found } };
  },
  "POST /api/notes": (body) => {
    const path = `Notes/${body.folder ? `${body.folder}/` : ""}${body.title || "Untitled"}.md`;
    disk[path] = note(path, body.body || "", Date.now());
    return { note: { ...disk[path] } };
  },
  "PUT /api/notes/note": (body) => {
    const found = disk[body.path];
    if (conflictNext) {
      conflictNext = false;
      throw fail(409, "conflict", "This note changed since it was opened. Reload it first.");
    }
    if (body.expectedMtime !== null && body.expectedMtime !== undefined && body.expectedMtime !== found.mtime) {
      throw fail(409, "conflict", "This note changed since it was opened. Reload it first.");
    }
    Object.assign(found, { body: body.body, mtime: (mtimeSeq += 1), updatedAt: Date.now(), line: body.body.split("\n").find(Boolean) ?? "" });
    return { note: summary(found) };
  },
  "POST /api/notes/pin": (body) => {
    Object.assign(disk[body.path], { pinned: body.pinned, mtime: (mtimeSeq += 1) });
    return { note: summary(disk[body.path]) };
  },
  "POST /api/notes/rename": (body) => {
    const old = disk[body.path];
    const path = `${body.path.split("/").slice(0, -1).join("/")}/${body.title}.md`;
    delete disk[body.path];
    disk[path] = { ...old, path, title: body.title, mtime: (mtimeSeq += 1) };
    return { note: summary(disk[path]) };
  },
  "POST /api/notes/move": (body) => {
    const old = disk[body.path];
    const path = `Notes/${body.folder ? `${body.folder}/` : ""}${old.title}.md`;
    delete disk[body.path];
    disk[path] = { ...old, path, folder: body.folder, mtime: (mtimeSeq += 1) };
    return { note: summary(disk[path]) };
  },
  "POST /api/notes/trash": (body) => {
    delete disk[body.path];
    return { path: body.path, trashedAs: `.trash/${body.path.split("/").at(-1)}` };
  },
  "GET /api/notes/search": (_b, url) => {
    const q = url.searchParams.get("q").toLowerCase();
    const results = Object.values(disk).filter((n) => n.title.toLowerCase().includes(q) || n.body.toLowerCase().includes(q))
      .map((n) => ({ ...summary(n), snippet: n.body.split("\n")[0], hits: [] }));
    return { results };
  },
  "GET /api/notes/resolve": (_b, url) => {
    const target = url.searchParams.get("target");
    const hit = Object.values(disk).find((n) => n.title === target);
    if (hit) return { path: hit.path, note: true };
    if (target === "Supplier review") return { path: "Projects/Supplier review.md", note: false };
    return { path: null, note: false };
  },
  "POST /api/notes/folders": (body) => {
    folders = [...folders, body.name].sort();
    return { folder: { path: body.name, name: body.name, count: 0 } };
  },
  "POST /api/notes/folders/delete": (body) => {
    folders = folders.filter((f) => f !== body.folder);
    return { path: body.folder };
  },
};

const { window, document } = await startPage({ routes, hash: "#/notes" });
// jsdom draws nothing, so ranges have no boxes; ProseMirror asks for them when it scrolls.
window.Range.prototype.getClientRects = () => [];
window.Range.prototype.getBoundingClientRect = () => ({ top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 });
document.elementFromPoint = () => null;
await settle(40);

const N = await import(new URL("../static/js/views/notes.js", import.meta.url).href);
const MD = await import(new URL("../static/js/editor/markdown.js", import.meta.url).href);
const { schema } = await import(new URL("../static/js/editor/schema.js", import.meta.url).href);
const view = () => document.querySelector(".notes-view");
const itemsText = () => [...document.querySelectorAll(".nt-items > *")].map((n) => (n.classList.contains("nt-group") ? `# ${text(n)}` : text(n.querySelector(".nt-item-title"))));
const editor = () => document.querySelector(".nt-body")?.noteEditor;
const lastCall = (method, path) => calls.filter((c) => c.method === method && c.path === path).at(-1);
const countCalls = (method, path) => calls.filter((c) => c.method === method && c.path === path).length;
const live = (topic, data) => sources[0].emit(topic, data, String(Date.now()));
async function openFirst(title) {
  if (!byText(".nt-item", title)) click(byText(".nt-folder", "All notes"));
  click(byText(".nt-item", title));
  await new Promise((resolve) => setTimeout(resolve, 0));
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  await settle(40);
}

await test("the rail has Notes between Calendar and Agents, with the pen", () => {
  const labels = [...document.querySelectorAll("#rail .nav")].map(text);
  assert.deepEqual(labels.slice(0, 5), ["Chat", "Mail", "Calendar", "Notes", "Agents"]);
  const link = document.querySelector('#rail .nav[data-area="notes"]');
  assert.equal(link.getAttribute("href"), "#/notes");
  assert.equal(link.getAttribute("aria-current"), "page");
  assert.ok(link.querySelector("svg.i path"), "the pen icon");
  assert.equal(document.title, "Notes · Project Athena");
});

await test("the folders: All notes, Pinned, each folder with its count, and New folder", () => {
  const rows = [...view().querySelectorAll(".nt-folders .nt-folder")].map(text);
  assert.deepEqual(rows, ["All notes5", "Pinned2", "Meetings0", "Site visits1", "Suppliers1", "New folder"]);
  assert.equal(view().querySelector(".nt-folder[aria-current='page']").textContent.startsWith("All notes"), true);
  assert.equal(text(view().querySelector(".nt-folders h6")), "Folders");
});

await test("the list groups notes by Today, Yesterday, Previous 7 days and Earlier", () => {
  assert.deepEqual(itemsText(), ["# Today", "Linden Street site visit", "Call with Brightline Supply", "# Yesterday",
    "Ideas for the Q1 newsletter", "# Previous 7 days", "Van servicing dates", "# Earlier", "Quote checklist"]);
  const first = byText(".nt-item", "Linden Street site visit");
  assert.ok(first.querySelector(".nt-item-top svg[aria-label='Pinned']"), "a star when pinned");
  assert.equal(byText(".nt-item", "Call with Brightline Supply").querySelector("svg"), null);
  assert.equal(text(first.querySelector(".p")), "Second fix on floors 3 and 4 is done.");
  assert.equal(first.getAttribute("href"), "#/notes/Site%20visits/Linden%20Street%20site%20visit.md");
  assert.equal(N.groupOf(earlyToday, now), "Today");
  assert.equal(N.groupOf(today - 8 * DAY, today), "Earlier");
  assert.equal(N.shortTime(lastWeek, today), new Date(lastWeek).toLocaleDateString("en-US", { weekday: "short" }));
  assert.equal(text(byText(".nt-item", "Quote checklist").querySelector(".t")), new Date(longAgo).toLocaleDateString("en-US", { month: "short", day: "numeric" }));
  assert.match(text(view().querySelector(".nt-pane")), /Pick a note, or start a new one\./);
});

await test("a folder or Pinned narrows the list", () => {
  click(byText(".nt-folder", "Pinned"));
  assert.deepEqual(itemsText(), ["# Today", "Linden Street site visit", "# Previous 7 days", "Van servicing dates"]);
  click(byText(".nt-folder", "Meetings"));
  assert.equal(text(view().querySelector(".nt-list-empty")), "No notes in this folder yet.");
  click(byText(".nt-folder", "All notes"));
  assert.equal(itemsText().length, 9);
});

await test("opening a note shows its bar, where it is, its title and the rich text", async () => {
  await openFirst("Linden Street site visit");
  const pane = view().querySelector(".nt-pane");
  assert.ok(byText(".nt-item.on", "Linden Street site visit"), "the open note is marked in the list");
  assert.equal(pane.querySelector(".nt-title").value, "Linden Street site visit");
  assert.equal(text(pane.querySelector(".nt-where")), `Site visits · Today ${N.shortTime(today, now)}`);
  const tools = [...pane.querySelectorAll(".nt-bar button")].map((b) => b.getAttribute("aria-label"));
  assert.deepEqual(tools, ["Back to the list", "Unpin this note", "Heading", "Bold", "Italic", "List", "Checklist", "Link", "Move or delete this note"]);
  assert.equal(pane.querySelector(".nt-pin").getAttribute("aria-pressed"), "true");
  assert.equal(text(pane.querySelector(".nt-saved")), "Saved");
  const body = pane.querySelector(".nt-editor");
  assert.equal(body.getAttribute("contenteditable"), "true");
  assert.equal(text(body.querySelector("h3")), "Snags");
  const tasks = [...body.querySelectorAll("li.nt-task")];
  assert.equal(tasks.length, 2);
  assert.equal(tasks[0].getAttribute("data-checked"), "true");
  assert.ok(tasks[0].classList.contains("done"));
  assert.equal(text(body.querySelector(".wikilink")), "[[Call with Brightline Supply]]");
  assert.ok(!body.textContent.includes("created"), "no front matter in the editor");
});

await test("typing saves after a pause, with the text as markdown and the stale-write check", async () => {
  const ed = editor();
  const before = countCalls("PUT", "/api/notes/note");
  const opened = disk["Notes/Site visits/Linden Street site visit.md"].mtime;
  ed.view.dispatch(ed.view.state.tr.insertText(" Book the inspection.", ed.view.state.doc.content.size - 1));
  assert.equal(text(view().querySelector(".nt-saved")), "Edited");
  await settle(40);
  assert.equal(countCalls("PUT", "/api/notes/note"), before, "not on every key");
  await settle(N.SAVE_DELAY_MS + 100);
  const put = lastCall("PUT", "/api/notes/note");
  assert.equal(countCalls("PUT", "/api/notes/note"), before + 1);
  assert.equal(put.body.path, "Notes/Site visits/Linden Street site visit.md");
  assert.equal(put.body.expectedMtime, opened);
  assert.equal(put.body.body, "Second fix on floors 3 and 4 is done.\n\n### Snags\n\n- [x] Unit 12: kitchen socket loose\n"
    + "- [ ] Unit 14: hallway light switch upside down\n\nSee [[Call with Brightline Supply]] for the new prices. Book the inspection.\n");
  assert.equal(text(view().querySelector(".nt-saved")), "Saved");
});

await test("a conflict says Not saved and offers Reload or Keep mine", async () => {
  const ed = editor();
  conflictNext = true;
  ed.view.dispatch(ed.view.state.tr.insertText("!", ed.view.state.doc.content.size - 1));
  await settle(N.SAVE_DELAY_MS + 100);
  assert.equal(text(view().querySelector(".nt-saved")), "Not saved");
  const notice = view().querySelector(".nt-notice");
  assert.equal(notice.hidden, false);
  assert.match(text(notice), /This note changed in another app or a chat\./);
  click(byText(".nt-notice button", "Keep mine"));
  await settle(40);
  const put = lastCall("PUT", "/api/notes/note");
  assert.equal(put.body.expectedMtime, null, "Keep mine saves over it");
  assert.ok(put.body.body.endsWith("Book the inspection.!\n"));
  assert.equal(text(view().querySelector(".nt-saved")), "Saved");
  assert.equal(view().querySelector(".nt-notice").hidden, true);
});

await test("leaving a note saves what was typed at once", async () => {
  const ed = editor();
  const before = countCalls("PUT", "/api/notes/note");
  ed.view.dispatch(ed.view.state.tr.insertText(" Done.", ed.view.state.doc.content.size - 1));
  await openFirst("Call with Brightline Supply");
  assert.equal(countCalls("PUT", "/api/notes/note"), before + 1);
  assert.ok(lastCall("PUT", "/api/notes/note").body.body.endsWith("Done.\n"));
  assert.equal(view().querySelector(".nt-title").value, "Call with Brightline Supply");
});

await test("the pin in the bar pins the note and the list shows the star", async () => {
  click(view().querySelector(".nt-pin"));
  await settle(40);
  assert.deepEqual(lastCall("POST", "/api/notes/pin").body, { path: "Notes/Suppliers/Call with Brightline Supply.md", pinned: true });
  assert.equal(view().querySelector(".nt-pin").getAttribute("aria-label"), "Unpin this note");
  assert.ok(byText(".nt-item", "Call with Brightline Supply").querySelector("svg[aria-label='Pinned']"));
  assert.equal(text(byText(".nt-folder", "Pinned").querySelector(".n")), "3");
});

await test("the toolbar formats the text: bold, heading and checklist", async () => {
  const ed = editor();
  const { TextSelection } = await import(new URL("../static/vendor/prosemirror/prosemirror.js", import.meta.url).href);
  const state = ed.view.state;
  ed.view.dispatch(state.tr.setSelection(TextSelection.create(state.doc, 1, 6)));
  const bold = view().querySelector(".nt-tool[aria-label='Bold']");
  click(bold);
  assert.equal(bold.getAttribute("aria-pressed"), "true");
  assert.ok(ed.getMarkdown().startsWith("**Cable** prices"));
  click(view().querySelector(".nt-tool[aria-label='Heading']"));
  assert.ok(ed.getMarkdown().startsWith("## **Cable** prices"));
  click(view().querySelector(".nt-tool[aria-label='Heading']"));
  click(view().querySelector(".nt-tool[aria-label='Checklist']"));
  assert.ok(ed.getMarkdown().startsWith("- [ ] **Cable** prices"));
  assert.equal(view().querySelector(".nt-tool[aria-label='Checklist']").getAttribute("aria-pressed"), "true");
  click(view().querySelector(".nt-tool[aria-label='Checklist']"));
  assert.ok(ed.getMarkdown().startsWith("- **Cable** prices"));
});

await test("the title renames the note after a pause", async () => {
  const title = view().querySelector(".nt-title");
  title.value = "Brightline call";
  title.dispatchEvent(new window.Event("input", { bubbles: true }));
  await settle(N.RENAME_DELAY_MS + 100);
  assert.deepEqual(lastCall("POST", "/api/notes/rename").body, { path: "Notes/Suppliers/Call with Brightline Supply.md", title: "Brightline call" });
  assert.equal(window.location.hash, "#/notes/Suppliers/Brightline%20call.md");
  assert.ok(byText(".nt-item", "Brightline call"));
});

await test("More: move to a folder", async () => {
  click(view().querySelector(".nt-tool[aria-label='Move or delete this note']"));
  click(byText(".nt-menu .menu-item", "Move to a folder"));
  const choices = [...view().querySelectorAll(".nt-menu .menu-item")].map(text);
  assert.deepEqual(choices, ["Notes", "Meetings", "Site visits", "Suppliers"]);
  assert.equal(byText(".nt-menu .menu-item", "Suppliers").disabled, true, "where it is now");
  click(byText(".nt-menu .menu-item", "Meetings"));
  await settle(40);
  assert.deepEqual(lastCall("POST", "/api/notes/move").body, { path: "Notes/Suppliers/Brightline call.md", folder: "Meetings" });
  assert.equal(text(view().querySelector(".nt-where")).split(" · ")[0], "Meetings");
  assert.equal(window.location.hash, "#/notes/Meetings/Brightline%20call.md");
  assert.equal(text(byText(".nt-folder", "Meetings").querySelector(".n")), "1");
});

await test("Escape closes the note's menu", () => {
  click(view().querySelector(".nt-tool[aria-label='Move or delete this note']"));
  assert.ok(view().querySelector(".nt-menu"));
  view().querySelector(".nt-bar").dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  assert.equal(view().querySelector(".nt-menu"), null);
});

await test("More: delete asks first, then moves the note to the Vault's trash", async () => {
  click(view().querySelector(".nt-tool[aria-label='Move or delete this note']"));
  click(byText(".nt-menu .menu-item", "Delete note"));
  assert.equal(text(view().querySelector(".nt-menu .menu-note")), "Move Brightline call to the Vault's trash? You can get it back from there.");
  click(byText(".nt-menu button", "Cancel"));
  assert.equal(view().querySelector(".nt-menu"), null);
  assert.equal(countCalls("POST", "/api/notes/trash"), 0, "nothing deleted yet");
  click(view().querySelector(".nt-tool[aria-label='Move or delete this note']"));
  click(byText(".nt-menu .menu-item", "Delete note"));
  click(byText(".nt-menu button", "Delete"));
  await settle(60);
  assert.deepEqual(lastCall("POST", "/api/notes/trash").body, { path: "Notes/Meetings/Brightline call.md" });
  assert.equal(byText(".nt-item", "Brightline call"), null);
  assert.equal(text(document.querySelector(".toast")), "Moved to the Vault's trash");
  assert.equal(window.location.hash, "#/notes");
});

await test("search shows the matching notes, and Escape brings the list back", async () => {
  const input = view().querySelector(".nt-search-input");
  input.value = "van";
  input.dispatchEvent(new window.Event("input", { bubbles: true }));
  await settle(300);
  assert.equal(lastCall("GET", "/api/notes/search").query, "?q=van");
  assert.deepEqual(itemsText(), ["# 1 note", "Van servicing dates"]);
  input.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  assert.equal(itemsText()[0], "# Today");
});

await test("New folder and New note", async () => {
  click(byText(".nt-folder", "New folder"));
  await settle();
  const input = view().querySelector(".nt-folder-input");
  assert.equal(input.getAttribute("aria-label"), "New folder name");
  input.value = "Quotes";
  input.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  await settle(40);
  assert.deepEqual(lastCall("POST", "/api/notes/folders").body, { name: "Quotes" });
  assert.equal(view().querySelector(".nt-folder[aria-current='page']").textContent.startsWith("Quotes"), true, "the new folder is picked");
  click(view().querySelector(".nt-new"));
  await settle(60);
  assert.deepEqual(lastCall("POST", "/api/notes").body, { title: "Untitled", folder: "Quotes" });
  assert.equal(view().querySelector(".nt-title").value, "Untitled");
  assert.equal(document.activeElement, view().querySelector(".nt-title"), "ready to type the title");
  assert.equal(window.location.hash, "#/notes/Quotes/Untitled.md");
  assert.ok(view().querySelector(".nt-editor.is-empty"));
  assert.equal(view().querySelector(".nt-editor").getAttribute("data-placeholder"), "Start writing");
});

await test("a live change refreshes the list but never repaints the note being typed in", async () => {
  await openFirst("Ideas for the Q1 newsletter");
  const ed = editor();
  const dom = view().querySelector(".nt-editor");
  ed.view.dispatch(ed.view.state.tr.insertText(" Draft", ed.view.state.doc.content.size - 1));
  // Saved, so nothing is waiting, but it was typed in just now.
  await settle(N.SAVE_DELAY_MS + 100);
  const gets = countCalls("GET", "/api/notes");
  // A chat adds a note and changes the open one.
  disk["Notes/Harbor Mill callout.md"] = note("Notes/Harbor Mill callout.md", "Water in a junction box.\n", Date.now());
  Object.assign(disk["Notes/Ideas for the Q1 newsletter.md"], { body: "Rewritten by a chat.\n", mtime: (mtimeSeq += 1), updatedAt: Date.now() });
  live("notes", { change: "created", path: "Notes/Harbor Mill callout.md" });
  live("notes", { change: "saved", path: "Notes/Ideas for the Q1 newsletter.md" });
  await settle(400);
  assert.equal(countCalls("GET", "/api/notes"), gets + 1, "one refresh for both events");
  assert.ok(byText(".nt-item", "Harbor Mill callout"), "the new note is in the list");
  assert.equal(view().querySelector(".nt-editor"), dom, "the same editor");
  assert.ok(ed.getMarkdown().includes("Short piece on EV chargers at home. Draft"), "the text being typed stays");
  assert.match(text(view().querySelector(".nt-notice")), /This note changed in another app or a chat\./);
  click(byText(".nt-notice button", "Reload"));
  await settle(40);
  assert.equal(editor().getMarkdown(), "Rewritten by a chat.\n", "Reload shows the new text");
  assert.equal(view().querySelector(".nt-notice").hidden, true);
});

await test("a live change to a note not in use reloads it quietly; Vault events under Notes count too", async () => {
  await openFirst("Quote checklist");
  const gets = countCalls("GET", "/api/notes");
  Object.assign(disk["Notes/Quote checklist.md"], { body: "Changed in Obsidian.\n", mtime: (mtimeSeq += 1) });
  live("vault", { changed: "Projects/Other.md" });
  await settle(400);
  assert.equal(countCalls("GET", "/api/notes"), gets, "a file outside Notes is not a note");
  live("vault", { changed: "Notes/Quote checklist.md" });
  await settle(400);
  assert.equal(countCalls("GET", "/api/notes"), gets + 1);
  assert.equal(editor().getMarkdown(), "Changed in Obsidian.\n");
  assert.equal(view().querySelector(".nt-notice").hidden, true);
});

await test("a [[link]] opens the note it names, or the file in the Vault", async () => {
  await openFirst("Linden Street site visit");
  const link = view().querySelector(".nt-editor .wikilink");
  link.dispatchEvent(new window.MouseEvent("mousedown", { bubbles: true, cancelable: true }));
  const ed = editor();
  const pos = ed.view.posAtDOM(link.firstChild, 3);
  const handled = ed.view.someProp("handleClick", (f) => f(ed.view, pos, { target: link, preventDefault() {}, shiftKey: false, altKey: false }));
  assert.equal(handled, true);
  await settle(40);
  assert.equal(lastCall("GET", "/api/notes/resolve").query.startsWith("?target=Call%20with%20Brightline%20Supply"), true);
  // The note it named was renamed and deleted above: nothing by that name now.
  assert.equal(text(document.querySelector(".toast")), "There is no note called Call with Brightline Supply yet.");
  ed.view.dispatch(ed.view.state.tr.insertText(" [[Supplier review]]", ed.view.state.doc.content.size - 1));
  const vaultLink = [...view().querySelectorAll(".nt-editor .wikilink")].at(-1);
  ed.view.someProp("handleClick", (f) => f(ed.view, ed.view.posAtDOM(vaultLink.firstChild, 3), { target: vaultLink, preventDefault() {} }));
  await settle(60);
  assert.equal(window.location.hash, "#/vault/Projects/Supplier%20review.md");
});

await test("a narrow window stacks the list and the note, with a back arrow", async () => {
  window.location.hash = "#/notes/Van%20servicing%20dates.md";
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  await settle(60);
  const grid = view().querySelector(".notes");
  assert.ok(grid.classList.contains("has-open"));
  const back = view().querySelector(".nt-back");
  click(back);
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  await settle(40);
  assert.equal(window.location.hash, "#/notes");
  assert.ok(!view().querySelector(".notes").classList.contains("has-open"));
});

await test("markdown round trip: what is opened is what is saved", () => {
  const samples = [
    "Second fix on floors 3 and 4.\n\n### Snags\n\n- [x] Unit 12: socket loose\n- [ ] Unit 14: switch\n\nSee [[Call with Brightline Supply|the call]] and ![[plan.png]].\n",
    "Line one\nLine two\nLine three\n",
    "* star bullet\n* second\n\n1. one\n2. two\n",
    "*em* and _em_ and **strong** and __strong__ and ~~gone~~ and `code`\n",
    "2 * 3 = 6, C:\\Jobs\\Linden, snake_case, ~5 minutes, a [bracket] here\n",
    "> A quote\n> second line\n",
    "```js\nconst fans = 4;\n```\n\n~~~\nplain fence\n~~~\n",
    "| Item | Qty |\n| --- | ---: |\n| Fans | 4 |\n| Cable | 50 |\n",
    "[Brightline](https://brightline.example/prices) and <https://harbor.example>\n",
    "***\n\nAfter the rule\n",
    "- loose one\n\n- loose two\n",
    "> [!note] Callout\n> body\n",
    "![van](attachments/van%202.png)\n",
    "# Heading\n\n###### Small heading\n\nPrice is $5 & up <br> ok\n",
    "- Parent\n  - Child\n    - Grandchild\n",
    "3) third\n4) fourth\n",
  ];
  for (const sample of samples) assert.equal(MD.serializeMarkdown(MD.parseMarkdown(sample)), sample);
  // Normalized but the same note: reading it again gives the same text.
  for (const messy of ["Total: 5\n- item\n", "# Title #\n", "Setext\n===\n", "a  \nb\n", "\n\n\nToo many\n\n\n\nblank lines\n"]) {
    const once = MD.serializeMarkdown(MD.parseMarkdown(messy));
    assert.equal(MD.serializeMarkdown(MD.parseMarkdown(once)), once, messy);
  }
});

await test("text typed in the editor stays text when saved", () => {
  const n = schema.nodes;
  const p = (...parts) => n.paragraph.create(null, parts);
  const doc = n.doc.create(null, [
    p(schema.text("*not emphasis* and [x](y) and a \\ backslash")),
    p(schema.text("a"), n.hard_break.create(), schema.text("- not a list"), n.hard_break.create(), schema.text("# not a heading")),
    n.bullet_list.create(null, [n.list_item.create(null, p(schema.text("[ ] not a box")))]),
  ]);
  const saved = MD.serializeMarkdown(doc);
  assert.ok(MD.parseMarkdown(saved).eq(doc), saved);
  const plain = n.doc.create(null, [p(schema.text("Order 2 * 4 fans, see [[Linden]] at C:\\Jobs"))]);
  assert.equal(MD.serializeMarkdown(plain), "Order 2 * 4 fans, see [[Linden]] at C:\\Jobs\n", "no escaping where none is needed");
  assert.equal(MD.serializeMarkdown(n.doc.create(null, [n.paragraph.create()])), "", "an empty note is an empty file");
});

await test("without a Vault, the page says where notes are kept", async () => {
  routes["GET /api/notes"] = () => ({ vault: false, notes: [], folders: [], total: 0, pinned: 0 });
  window.location.hash = "#/chat";
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  await settle(20);
  window.location.hash = "#/notes";
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  await settle(60);
  assert.match(text(view().querySelector(".nt-pane")), /Notes are kept in your Vault, in its Notes folder\./);
  assert.equal(view().querySelector(".nt-pane a.btn").getAttribute("href"), "#/settings/general");
  assert.equal(view().querySelector(".nt-new").disabled, true);
  assert.equal(view().querySelectorAll(".nt-folder").length, 0);
});

done();
