/** Settings, Connections: the list (kind, status, tools, on/off, details), the paste box that works out the kind,
 *  the confirm before a command runs, keys that go in and never come back, Check again and Remove. */

import assert from "node:assert/strict";
import { baseState, byText, calls, click, done, goTo, settle, sources, startPage, test, text } from "./_env.mjs";

const NOW = Date.now();

let list = [
  { id: "k1", name: "Tracker", kind: "mcp_url", kindLabel: "MCP link", address: "https://mcp.tracker.example/mcp", host: "mcp.tracker.example",
    keySaved: true, keyName: "", enabled: true, status: "connected", error: "", checkedAt: NOW, createdAt: NOW, running: false, toolCount: 2,
    tools: [{ name: "search_issues", title: "Search issues", description: "Find issues by words.", readOnly: true },
      { name: "create_issue", title: "", description: "Open a new issue.", readOnly: false }] },
  { id: "k2", name: "Weather", kind: "api", kindLabel: "API", address: "https://api.weather.example/v1", host: "api.weather.example",
    keySaved: false, keyName: "", enabled: true, status: "needs_key", error: "It wants a key or token.", checkedAt: NOW, createdAt: NOW, running: false,
    toolCount: 1, tools: [{ name: "request", title: "Request", description: "", readOnly: false }] },
  { id: "k3", name: "Files", kind: "mcp_command", kindLabel: "MCP command", address: "TOKEN=... npx -y @files.example/server", host: "",
    keySaved: false, keyName: "", enabled: false, status: "failed", error: "npx was not found on this computer.", checkedAt: NOW, createdAt: NOW,
    running: false, toolCount: 0, tools: [] },
];
let added = null;

const routes = {
  "GET /api/state": () => baseState(),
  "GET /api/egress/summary": () => baseState().egress,
  "GET /api/chat/sessions": () => ({ sessions: [] }),
  "GET /api/connections": () => ({ connections: list }),
  "POST /api/connections/detect": (body) => ({ found: { kind: "mcp_command", address: "npx -y @notes.example/server", name: "Notes",
    runs: { program: "npx", found: "/usr/local/bin/npx", args: ["-y", "@notes.example/server"], variables: ["NOTES_TOKEN"], folder: "", proxy: true }, text: body.text } }),
  "POST /api/connections": (body) => {
    if (body.kind === "mcp_command" && body.confirmed !== true) throw { status: 400, kind: "bad-request", message: "Adding a command runs a program on this computer. Confirm it first." };
    added = { id: "k9", name: body.name || "Notes", kind: body.kind, kindLabel: { mcp_url: "MCP link", mcp_command: "MCP command", api: "API" }[body.kind],
      address: body.text, host: "", keySaved: Boolean(body.key), keyName: "", enabled: true, status: "connected", error: "", checkedAt: NOW, createdAt: NOW,
      running: true, toolCount: 3, tools: [] };
    list = [...list, added];
    return { connection: added };
  },
  "PATCH /api/connections/k1": (body) => {
    list = list.map((c) => (c.id === "k1" ? { ...c, enabled: body.enabled ?? c.enabled } : c));
    return { connection: list[0] };
  },
  "PATCH /api/connections/k2": (body) => {
    list = list.map((c) => (c.id === "k2" ? { ...c, keySaved: Boolean(body.key), status: body.key ? "connected" : "needs_key", error: body.key ? "" : c.error } : c));
    return { connection: list.find((c) => c.id === "k2") };
  },
  "POST /api/connections/k3/refresh": () => ({ connection: list.find((c) => c.id === "k3") }),
  "DELETE /api/connections/k3": () => { list = list.filter((c) => c.id !== "k3"); return { ok: true }; },
};

await startPage({ routes, hash: "#/settings/connections" });
const pane = () => document.querySelector(".spane");
const rowOf = (name) => [...pane().querySelectorAll(".conn")].find((n) => text(n.querySelector(".t")) === name);

const { guessKind } = await import(new URL("../static/js/views/connections.js", import.meta.url).href);

await test("the paste box tells links, commands and API addresses apart", () => {
  assert.equal(guessKind("https://mcp.tracker.example/mcp"), "mcp_url");
  assert.equal(guessKind("http://127.0.0.1:8931/mcp"), "mcp_url");
  assert.equal(guessKind("https://tools.example/sse"), "mcp_url");
  assert.equal(guessKind("https://api.weather.example/v1"), "api");
  assert.equal(guessKind("api.weather.example/v1"), "api");
  assert.equal(guessKind("npx -y @notes.example/server"), "mcp_command");
  assert.equal(guessKind("TOKEN=abc uvx notes-server"), "mcp_command");
  assert.equal(guessKind("   "), "");
});

await test("Connections sits between Calendar and Skills and lists each connection", async () => {
  const nav = [...document.querySelectorAll(".snav .nav")].map(text);
  assert.deepEqual(nav.slice(2, 5), ["Calendar", "Connections", "Skills"]);
  assert.equal(text(pane().querySelector("h1")), "Connections");
  assert.equal(text(pane().querySelector(".lede")), "Tools and services the chat and agents can use.");
  assert.equal(text(rowOf("Tracker").querySelector(".s")), "MCP link · mcp.tracker.example · 2 tools");
  assert.equal(text(rowOf("Weather").querySelector(".s")), "API · api.weather.example · 1 tool");
  assert.equal(text(rowOf("Files").querySelector(".s")), "MCP command · starts when used");
  assert.equal(text(rowOf("Tracker").querySelector(".conn-status")), "Connected");
  assert.equal(text(rowOf("Weather").querySelector(".conn-status")), "Needs a key");
  assert.equal(text(rowOf("Files").querySelector(".conn-status")), "Failed");
  assert.equal(rowOf("Files").querySelector(".switch").getAttribute("aria-checked"), "false");
  assert.equal(rowOf("Tracker").querySelector(".switch").getAttribute("aria-checked"), "true");
  // Each row has an icon, its details button and its switch, in that order.
  const row = rowOf("Tracker").querySelector(".srow");
  assert.ok(row.firstElementChild.matches("svg.i"));
  assert.ok(row.lastElementChild.matches(".switch"));
  assert.equal(row.querySelector(".conn-more").getAttribute("aria-expanded"), "false");
});

await test("details show the tools, which only read, and never the key", async () => {
  click(rowOf("Tracker").querySelector(".conn-more"));
  await settle();
  const detail = rowOf("Tracker").querySelector(".conn-detail");
  assert.ok(detail);
  assert.equal(rowOf("Tracker").querySelector(".conn-more").getAttribute("aria-expanded"), "true");
  assert.deepEqual([...detail.querySelectorAll(".conn-addr span")].map(text), ["Link", "https://mcp.tracker.example/mcp"]);
  const tools = [...detail.querySelectorAll(".conn-tools li")].map((li) => [...li.children].map(text));
  assert.deepEqual(tools, [["Search issues", "Reads only", "Find issues by words."], ["create_issue", "Open a new issue."]]);
  assert.equal(detail.querySelector(".conn-key input").type, "password");
  assert.equal(detail.querySelector(".conn-key input").value, "");
  assert.match(detail.querySelector(".conn-key input").placeholder, /A key is saved/);
  assert.equal(text(byText(".conn-key button", "Replace key", detail)), "Replace key");
});

await test("the switch turns a connection off and on", async () => {
  click(rowOf("Tracker").querySelector(".switch"));
  await settle();
  assert.deepEqual(calls.filter((c) => c.path === "/api/connections/k1").at(-1).body, { enabled: false });
});

await test("a connection that needs a key takes one in its details", async () => {
  click(rowOf("Weather").querySelector(".conn-more"));
  await settle();
  const detail = rowOf("Weather").querySelector(".conn-detail");
  assert.match(text(detail), /It wants a key or token\./);
  assert.match(text(detail), /One tool sends requests under this address, with the key added\. GET runs on its own; other methods ask first\./);
  const input = detail.querySelector(".conn-key input");
  input.value = "test-key-123";
  detail.querySelector(".conn-key").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(60);
  assert.deepEqual(calls.filter((c) => c.path === "/api/connections/k2").at(-1).body, { key: "test-key-123" });
  assert.equal(text(document.querySelector(".toast")), "Key saved. Connected.");
  assert.equal(text(rowOf("Weather").querySelector(".conn-status")), "Connected");
});

await test("a failed connection says why; Check again and Remove work", async () => {
  click(rowOf("Files").querySelector(".conn-more"));
  await settle();
  const detail = rowOf("Files").querySelector(".conn-detail");
  assert.match(text(detail.querySelector(".error")), /npx was not found on this computer\./);
  assert.deepEqual([...detail.querySelectorAll(".conn-addr span")].map(text), ["Command", "TOKEN=... npx -y @files.example/server"]);
  assert.match(text(detail), /No tools yet\. Check again once it connects\./);
  click(byText("button", "Check again", detail));
  await settle(60);
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/api/connections/k3/refresh"));
  window.confirm = () => true;
  click(rowOf("Files").querySelector(".conn-detail [aria-label='Remove Files']"));
  await settle(60);
  assert.ok(calls.some((c) => c.method === "DELETE" && c.path === "/api/connections/k3"));
  assert.equal(rowOf("Files"), undefined);
});

await test("pasting a link picks MCP link, shows name and key, and adds it", async () => {
  const input = pane().querySelector("[aria-label='Link, command or address']");
  assert.equal(input.placeholder, "Paste an MCP link, a command or an API address");
  assert.equal(pane().querySelector(".conn-kind .seg"), null);
  input.focus();
  input.value = "https://mcp.notes.example/mcp";
  input.dispatchEvent(new window.Event("input"));
  await settle();
  assert.equal(document.activeElement, input, "typing never takes the focus away from the paste box");
  const pressed = () => text(pane().querySelector(".conn-kind .seg [aria-pressed='true']"));
  assert.equal(pressed(), "MCP link");
  const labels = [...pane().querySelectorAll(".conn-fields .field > span:first-child")].map(text);
  assert.deepEqual(labels, ["Name", "Key or token"]);
  assert.match(text(pane().querySelector(".conn-fields")), /Sent with each request\. Saved encrypted\./);
  // Typed more: still a link. Changed by hand: the choice sticks.
  input.value = "https://api.notes.example/v2";
  input.dispatchEvent(new window.Event("input"));
  assert.equal(pressed(), "API address");
  click(byText(".conn-kind .seg button", "MCP link"));
  input.value = "https://api.notes.example/v2/";
  input.dispatchEvent(new window.Event("input"));
  assert.equal(pressed(), "MCP link");
  pane().querySelector("[aria-label='Key or token']").value = "test-key-123";
  pane().querySelector("form.conn-add").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(60);
  const sent = calls.filter((c) => c.method === "POST" && c.path === "/api/connections").at(-1).body;
  assert.equal(sent.kind, "mcp_url");
  assert.equal(sent.text, "https://api.notes.example/v2/");
  assert.equal(sent.key, "test-key-123");
  assert.equal(sent.confirmed, false);
  assert.equal(text(document.querySelector(".toast")), "Added Notes, 3 tools.");
  assert.equal(pane().querySelector("[aria-label='Link, command or address']").value, "");
  assert.ok(rowOf("Notes"));
});

await test("a command shows exactly what will run and runs only after Run and add", async () => {
  list = list.filter((c) => c.id !== "k9");
  const input = pane().querySelector("[aria-label='Link, command or address']");
  input.value = "NOTES_TOKEN=abc npx -y @notes.example/server";
  input.dispatchEvent(new window.Event("input"));
  await settle();
  assert.equal(text(pane().querySelector(".conn-kind .seg [aria-pressed='true']")), "MCP command");
  assert.match(text(pane().querySelector(".conn-fields")), /Given to the program as a variable\./);
  const before = calls.filter((c) => c.method === "POST" && c.path === "/api/connections").length;
  pane().querySelector("form.conn-add").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(60);
  assert.equal(calls.filter((c) => c.method === "POST" && c.path === "/api/connections").length, before, "nothing is added before the confirm");
  const plan = pane().querySelector(".conn-plan");
  assert.equal(text(plan.querySelector(".conn-plan-t")), "This runs a program on this computer");
  const pairs = Object.fromEntries([...plan.querySelectorAll("dt")].map((dt) => [text(dt), text(dt.nextElementSibling)]));
  assert.equal(pairs.Program, "/usr/local/bin/npx");
  assert.equal(pairs.Arguments, "-y @notes.example/server");
  assert.equal(pairs.Variables, "NOTES_TOKEN");
  assert.equal(pairs.Network, "Through the network guard. What it fetches is listed in Privacy.");
  assert.doesNotMatch(text(plan), /abc/);
  click(byText(".conn-plan button", "Run and add"));
  await settle(60);
  const sent = calls.filter((c) => c.method === "POST" && c.path === "/api/connections").at(-1).body;
  assert.equal(sent.kind, "mcp_command");
  assert.equal(sent.confirmed, true);
  assert.equal(pane().querySelector(".conn-plan"), null);
});

await test("Cancel on the confirm runs nothing", async () => {
  const input = pane().querySelector("[aria-label='Link, command or address']");
  input.value = "npx -y @other.example/server";
  input.dispatchEvent(new window.Event("input"));
  pane().querySelector("form.conn-add").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(60);
  const before = calls.filter((c) => c.method === "POST" && c.path === "/api/connections").length;
  click(byText(".conn-plan button", "Cancel"));
  await settle();
  assert.equal(pane().querySelector(".conn-plan"), null);
  assert.equal(calls.filter((c) => c.method === "POST" && c.path === "/api/connections").length, before);
});

await test("a live update repaints the list and keeps what is being typed", async () => {
  const input = pane().querySelector("[aria-label='Link, command or address']");
  input.value = "https://mcp.half.example/mcp";
  list = list.map((c) => (c.id === "k1" ? { ...c, name: "Tracker two" } : c));
  sources[0].emit("connections", { id: "k1", change: "started" }, "9");
  await settle(300);
  assert.ok(rowOf("Tracker two"));
  assert.equal(pane().querySelector("[aria-label='Link, command or address']").value, "https://mcp.half.example/mcp");
});

await test("with no connections the list says so", async () => {
  list = [];
  await goTo("#/settings/models");
  await goTo("#/settings/connections");
  await settle(40);
  assert.equal(text(pane().querySelector(".card .empty-line")), "No connections yet. Paste one below.");
});

done();
