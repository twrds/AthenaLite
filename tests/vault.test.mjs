/** Vault: tree, notes with [[links]], editing, search, links panel, Ask about this. */

import assert from "node:assert/strict";
import { baseState, byText, calls, click, done, settle, sources, startPage, test, text } from "./_env.mjs";

const NOTE = "---\ntags: [suppliers, q4]\n---\n# Supplier review\n\nReview of [[Nordvik Bakery]] and [[Price list|prices]].\n\n`[[not a link]]`\n";
let mtime = 100;
let conflictNext = false;

const files = {
  "Projects/Supplier review.md": () => ({
    path: "Projects/Supplier review.md", name: "Supplier review.md", ext: ".md", kind: "markdown", size: 120, mtime,
    text: NOTE, frontmatter: { tags: ["suppliers", "q4"] }, body: "# Supplier review\n\nReview of [[Nordvik Bakery]] and [[Price list|prices]].\n\n`[[not a link]]`\n",
    title: "Supplier review", obsidianUri: "obsidian://open?path=%2Fhome%2Fexample%2FVault%2FProjects%2FSupplier%20review.md",
  }),
  "Projects/Nordvik Bakery.md": () => ({
    path: "Projects/Nordvik Bakery.md", name: "Nordvik Bakery.md", ext: ".md", kind: "markdown", size: 40, mtime: 5,
    text: "Supplier of rye.", frontmatter: {}, body: "Supplier of rye.", title: "Nordvik Bakery", obsidianUri: "obsidian://open?path=x",
  }),
  "Images/logo.png": () => ({ path: "Images/logo.png", name: "logo.png", ext: ".png", kind: "image", size: 10, mtime: 1, title: "logo.png", obsidianUri: "obsidian://open?path=y" }),
  "Docs/spec.pdf": () => ({ path: "Docs/spec.pdf", name: "spec.pdf", ext: ".pdf", kind: "pdf", size: 10, mtime: 1, title: "spec.pdf", obsidianUri: "obsidian://open?path=z" }),
};

const trees = {
  "": [{ name: "Projects", path: "Projects", kind: "dir" }, { name: "Inbox.md", path: "Inbox.md", kind: "file", ext: "md" }],
  Projects: [{ name: "Nordvik Bakery.md", path: "Projects/Nordvik Bakery.md", kind: "file", ext: ".md" },
    { name: "Supplier review.md", path: "Projects/Supplier review.md", kind: "file", ext: ".md" }],
  Images: [{ name: "logo.png", path: "Images/logo.png", kind: "file", ext: ".png" }],
  Docs: [{ name: "spec.pdf", path: "Docs/spec.pdf", kind: "file", ext: ".pdf" }],
};

const routes = {
  "GET /api/state": () => baseState(),
  "GET /api/egress/summary": () => baseState().egress,
  "GET /api/chat/sessions": () => ({ sessions: [] }),
  "GET /api/vault/tree": (_, url) => ({ path: url.searchParams.get("path"), name: "Work notes", entries: trees[url.searchParams.get("path")] ?? [] }),
  "GET /api/vault/file": (_, url) => files[url.searchParams.get("path")](),
  "PUT /api/vault/file": (body) => {
    if (conflictNext) {
      conflictNext = false;
      throw { status: 409, kind: "conflict", message: "The file changed." };
    }
    mtime = 200;
    return { path: body.path, mtime };
  },
  "GET /api/vault/resolve": (_, url) => ({ path: url.searchParams.get("target") === "Nordvik Bakery" ? "Projects/Nordvik Bakery.md" : null }),
  "GET /api/vault/links": () => ({ backlinks: [{ path: "Inbox.md", title: "Inbox" }], outlinks: [{ target: "Nordvik Bakery", path: "Projects/Nordvik Bakery.md" }, { target: "Price list", path: null }] }),
  "GET /api/vault/graph": () => ({ links: { nodes: [
    { id: "Projects/Supplier review.md", title: "Supplier review" }, { id: "Projects/Nordvik Bakery.md", title: "Nordvik Bakery" }, { id: "Inbox.md", title: "Inbox" }],
  edges: [{ source: "Inbox.md", target: "Projects/Supplier review.md" }, { source: "Projects/Supplier review.md", target: "Projects/Nordvik Bakery.md" }] },
  graphify: { nodes: [{ id: "n0", label: "Supplier review.md" }, { id: "n0b", label: "Supplier review" }, { id: "n1", label: "Late deliveries" },
    { id: "n2", label: "Nordvik Bakery.md" }, { id: "n3", label: "Nordvik Bakery" }], edges: [] } }),
  "GET /api/vault/status": () => ({ index: { files: 12, notes: 9 }, graph: { state: "ready", nodes: 40 }, graphModel: "auto" }),
  "GET /api/vault/search": (_, url) => ({ results: url.searchParams.get("q") === "rye"
    ? [{ path: "Projects/Nordvik Bakery.md", title: "Nordvik Bakery", snippet: "Supplier of rye." }] : [] }),
};

const { document } = await startPage({ routes, hash: "#/vault" });
const tree = () => document.querySelector(".tree-list");
const pane = () => document.querySelector(".note-pane");

await test("the Vault opens on its tree, an empty page and the index status", async () => {
  await settle(40);
  assert.deepEqual([...tree().querySelectorAll(".tn")].map(text), ["Projects", "Inbox"]);
  assert.equal(tree().querySelector(".tn").getAttribute("aria-expanded"), "false");
  assert.match(text(pane()), /Pick a file in Work notes\./);
  assert.match(text(document.querySelector(".vault-status")), /12 files indexed.*Knowledge graph ready · 40 nodes/);
  assert.equal(document.querySelector('.side [aria-current="page"]').dataset.area, "vault");
});

await test("folders open in place", async () => {
  click(byText(".tn", "Projects"));
  await settle();
  assert.deepEqual([...tree().querySelectorAll(".tn")].map(text), ["Projects", "Nordvik Bakery", "Supplier review", "Inbox"]);
});

await test("a note shows its title, properties, and [[links]] as links", async () => {
  const treeNode = tree();
  click(byText(".tn", "Supplier review"));
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  await settle(60);
  assert.equal(window.location.hash, "#/vault/Projects/Supplier%20review.md");
  assert.equal(tree(), treeNode, "the tree is kept, not rebuilt");
  assert.equal(text(pane().querySelector(".note-title")), "Supplier review");
  assert.equal(pane().querySelector(".note-body h1"), null, "the title heading is not shown twice");
  assert.equal(text(pane().querySelector(".crumbs")), "Projects");
  assert.deepEqual([...pane().querySelectorAll(".props .tag")].map(text), ["suppliers", "q4"]);
  const links = [...pane().querySelectorAll(".note-body a.wl")];
  assert.deepEqual(links.map(text), ["Nordvik Bakery", "prices"]);
  assert.equal(links[1].dataset.target, "Price list");
  assert.match(text(pane().querySelector(".note-body code")), /\[\[not a link\]\]/);
  assert.equal(pane().querySelector('a[href^="obsidian://open"]').textContent.trim(), "Open in Obsidian");
  assert.equal(byText(".tn", "Supplier review").getAttribute("aria-selected"), "true");
});

await test("the side shows the graph, what links here and what it links to", () => {
  const aside = document.querySelector(".vault-aside");
  assert.equal(aside.querySelectorAll(".gnode").length, 3);
  assert.equal(aside.querySelectorAll("line").length, 2);
  assert.match(text(aside), /Linked here\s*Inbox/);
  assert.match(text(aside), /Links\s*Nordvik BakeryPrice list/);
  assert.ok(aside.querySelector(".blink.missing"));
  assert.deepEqual([...aside.querySelectorAll(".blink.plain")].map(text), ["Late deliveries", "Nordvik Bakery"]);
});

await test("clicking a [[link]] opens its note", async () => {
  click(pane().querySelector("a.wl"));
  await settle(20);
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  await settle(60);
  assert.equal(window.location.hash, "#/vault/Projects/Nordvik%20Bakery.md");
  assert.equal(text(pane().querySelector(".note-title")), "Nordvik Bakery");
});

await test("editing saves with the time it was read, and a conflict is explained", async () => {
  window.location.hash = "#/vault/Projects/Supplier%20review.md";
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  await settle(60);
  click(byText(".note-tools button", "Edit"));
  const area = pane().querySelector(".note-editor");
  assert.equal(area.value, NOTE);
  area.value = `${NOTE}\nNew line.`;
  area.dispatchEvent(new window.KeyboardEvent("keydown", { key: "s", metaKey: true, bubbles: true, cancelable: true }));
  await settle(60);
  const put = calls.filter((c) => c.method === "PUT").at(-1).body;
  assert.deepEqual(put, { path: "Projects/Supplier review.md", text: `${NOTE}\nNew line.`, expectedMtime: 100 });
  assert.equal(pane().querySelector(".note-editor"), null, "back to reading after a save");
  conflictNext = true;
  click(byText(".note-tools button", "Edit"));
  click(byText(".note-edit button", "Save"));
  await settle(40);
  assert.match(text(document.querySelector(".toast")), /changed somewhere else/);
  assert.ok(pane().querySelector(".note-editor"), "the text stays open");
});

await test("search shows matching files and opens one", async () => {
  const input = document.querySelector('[aria-label="Search the Vault"]');
  input.value = "rye";
  input.dispatchEvent(new window.Event("input"));
  await settle(350);
  const result = tree().querySelector(".result");
  assert.match(text(result), /Nordvik Bakery.*Projects\/Nordvik Bakery\.md.*Supplier of rye\./);
  input.value = "nothing here";
  input.dispatchEvent(new window.Event("input"));
  await settle(350);
  assert.equal(text(tree()), "Nothing found.");
  input.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape" }));
  assert.ok(tree().querySelector(".tn"));
});

await test("images and PDFs are shown from the raw file", async () => {
  window.location.hash = "#/vault/Images/logo.png";
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  await settle(60);
  assert.equal(pane().querySelector("img.note-image").getAttribute("src"), "/api/vault/raw?path=Images%2Flogo.png");
  window.location.hash = "#/vault/Docs/spec.pdf";
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  await settle(60);
  assert.equal(pane().querySelector("iframe.pdf-frame").getAttribute("src"), "/api/vault/raw?path=Docs%2Fspec.pdf");
});

await test("a live change reloads the tree", async () => {
  const before = calls.filter((c) => c.path === "/api/vault/tree").length;
  trees[""] = [...trees[""], { name: "New.md", path: "New.md", kind: "file", ext: ".md" }];
  sources[0].emit("vault", { changed: "New.md" }, "30");
  await settle(500);
  assert.ok(calls.filter((c) => c.path === "/api/vault/tree").length > before);
  assert.ok(byText(".tn", "New"));
});

await test("Ask about this starts a chat with the file attached", async () => {
  window.location.hash = "#/vault/Projects/Supplier%20review.md";
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  await settle(60);
  click(byText(".note-tools button", "Ask about this"));
  await settle(60);
  assert.equal(window.location.hash, "#/chat");
  assert.match(text(document.querySelector(".composer-chips")), /Supplier review\.md/);
});

await test("an empty Vault says how to make the first note", async () => {
  const saved = trees[""];
  trees[""] = [];
  window.location.hash = "#/vault";
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  await settle(60);
  sources[0].emit("vault", { changed: "" }, "31");
  await settle(500);
  assert.equal(text(document.querySelector(".tree .sub")), "This Vault is empty. Press + to make a note.");
  trees[""] = saved;
});

done();
