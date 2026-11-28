/**
 * Settings, Connections: MCP links, MCP commands and API addresses the chat and
 * agents can use. One paste box works out which kind it is; a command shows
 * exactly what will run and waits for a confirm. Keys go in and never come back.
 */

import { api } from "../api.js";
import { h, mount } from "../dom.js";
import { icon } from "../icons.js";
import * as store from "../store.js";
import { errorLine, seg, switchEl, toast } from "../ui.js";

const KINDS = [
  { value: "mcp_url", label: "MCP link" },
  { value: "mcp_command", label: "MCP command" },
  { value: "api", label: "API address" },
];

const STATUS = { connected: "Connected", needs_key: "Needs a key", failed: "Failed", "": "Not checked" };

/** What a pasted text looks like, the same rules as src/connections.py `detect`. */
export function guessKind(text) {
  const value = (text || "").trim();
  if (!value) return "";
  const url = /^https?:\/\//i.test(value) || (!/\s/.test(value) && /^(localhost|\d{1,3}(\.\d{1,3}){3}|[a-z0-9-]+(\.[a-z0-9-]+)+)(:\d+)?(\/\S*)?$/i.test(value));
  if (!url) return "mcp_command";
  try {
    const parsed = new URL(/^https?:\/\//i.test(value) ? value : `https://${value}`);
    const segments = parsed.pathname.toLowerCase().split("/").filter(Boolean);
    const mcp = segments.some((s) => s === "mcp" || s === "sse" || s.startsWith("mcp") || s.endsWith("-mcp")) || parsed.hostname.toLowerCase().startsWith("mcp.");
    return mcp ? "mcp_url" : "api";
  } catch {
    return "api";
  }
}

function plural(count, word) {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

/** "MCP link · mcp.github.example · 6 tools" */
export function connectionLine(c) {
  const where = c.kind === "mcp_command" ? (c.running ? "running now" : "starts when used") : c.host;
  const tools = c.kind === "api" ? "1 tool" : c.status === "connected" || c.toolCount ? plural(c.toolCount, "tool") : "";
  return [c.kindLabel, where, tools].filter(Boolean).join(" · ");
}

function addCard({ onAdded }) {
  const st = { kind: "", kindChosen: false, busy: false, error: "", plan: null };
  const text = h("input", { class: "input", placeholder: "Paste an MCP link, a command or an API address", "aria-label": "Link, command or address", spellcheck: "false", autocomplete: "off" });
  const name = h("input", { class: "input", placeholder: "Found on its own", "aria-label": "Name", autocomplete: "off" });
  const key = h("input", { class: "input", type: "password", placeholder: "Optional", "aria-label": "Key or token", autocomplete: "new-password" });
  const keyName = h("input", { class: "input", placeholder: "Authorization", "aria-label": "Sent as", spellcheck: "false", autocomplete: "off" });
  const body = h("div");
  const field = (label, input, hint = "") => h("label", { class: "field" }, h("span", { text: label }), input, hint ? h("span", { class: "field-hint", text: hint }) : null);

  const reset = () => {
    for (const input of [text, name, key, keyName]) input.value = "";
    Object.assign(st, { kind: "", kindChosen: false, busy: false, error: "", plan: null });
    render();
  };

  text.addEventListener("input", () => {
    const had = Boolean(st.kind);
    if (!st.kindChosen) st.kind = guessKind(text.value);
    if (!text.value.trim()) Object.assign(st, { kind: "", kindChosen: false });
    st.plan = null;
    st.error = "";
    if (had !== Boolean(st.kind)) render();
    else paintKind();
  });

  const kindHolder = h("div", { class: "conn-kind" });
  const paintKind = () => {
    mount(kindHolder, st.kind ? [
      h("span", { class: "faint small", text: "This is" }),
      seg(KINDS, st.kind, (value) => { st.kind = value; st.kindChosen = true; st.plan = null; render(); }, "Kind of connection"),
    ] : null);
    keyName.placeholder = st.kind === "mcp_command" ? "API_KEY" : "Authorization";
  };

  const add = async (confirmed = false) => {
    st.busy = true;
    st.error = "";
    render();
    try {
      const { connection } = await api.post("/api/connections", {
        text: text.value.trim(), kind: st.kind, name: name.value.trim(), key: key.value, keyName: keyName.value.trim(), confirmed,
      }, { timeoutMs: 180_000 });
      const said = connection.status === "connected" ? `Added ${connection.name}${connection.kind === "api" ? "." : `, ${plural(connection.toolCount, "tool")}.`}`
        : connection.status === "needs_key" ? `Added ${connection.name}. It needs a key.` : `Added ${connection.name}, but it did not connect.`;
      toast(said);
      reset();
      onAdded?.();
    } catch (error) {
      st.busy = false;
      st.error = error.message;
      render();
    }
  };

  const submit = async (event) => {
    event.preventDefault();
    if (!text.value.trim()) {
      st.error = "Paste a link, a command or an address first.";
      render();
      return;
    }
    if (st.kind !== "mcp_command") {
      add(false);
      return;
    }
    // A command runs a program here: show exactly what, and wait for the OK.
    st.busy = true;
    st.error = "";
    render();
    try {
      const { found } = await api.post("/api/connections/detect", { text: text.value.trim() });
      st.plan = found.runs ?? null;
      if (!name.value.trim()) name.placeholder = found.name;
    } catch (error) {
      st.error = error.message;
    }
    st.busy = false;
    render();
  };

  const planCard = () => {
    const p = st.plan;
    return h("div", { class: "conn-plan", role: "group", "aria-label": "What will run" },
      h("div", { class: "conn-plan-t" }, icon("alert", { size: 15 }), h("span", { text: "This runs a program on this computer" })),
      h("dl", { class: "conn-plan-list" },
        h("dt", { text: "Program" }), h("dd", { class: "mono", text: p.found || p.program }),
        p.found ? null : [h("dt", { text: "" }), h("dd", { class: "conn-plan-warn", text: `${p.program} was not found here. It will fail until it is installed.` })],
        h("dt", { text: "Arguments" }), h("dd", { class: "mono", text: p.args.length ? p.args.join(" ") : "None" }),
        p.variables.length ? [h("dt", { text: "Variables" }), h("dd", { class: "mono", text: p.variables.join(", ") })] : null,
        h("dt", { text: "Runs in" }), h("dd", { text: "A folder of its own, started when a tool is used and stopped when idle" }),
        h("dt", { text: "Network" }), h("dd", { text: "Through the network guard. What it fetches is listed in Privacy." })),
      h("div", { class: "actions" },
        h("button", { class: "btn ghost sm", type: "button", text: "Cancel", onclick: () => { st.plan = null; render(); } }),
        h("button", { class: "btn primary sm", type: "button", disabled: st.busy || null, text: st.busy ? "Starting..." : "Run and add", onclick: () => add(true) })));
  };

  // The paste box and its button stay put, so typing never loses focus.
  const addBtn = h("button", { class: "btn primary", type: "submit", text: "Add" });
  const rest = h("div");
  mount(body, h("div", { class: "cal-add-t", text: "Add a connection" }), h("div", { class: "inline" }, text, addBtn), kindHolder, rest);

  const render = () => {
    paintKind();
    const advanced = (() => { try { return localStorage.getItem("athena-lite-advanced") === "1"; } catch { return false; } })();
    addBtn.hidden = Boolean(st.plan);
    addBtn.disabled = st.busy;
    addBtn.textContent = st.busy ? (st.kind === "mcp_command" ? "Checking..." : "Connecting...") : "Add";
    mount(rest,
      st.kind ? h("div", { class: "conn-fields" },
        field("Name", name),
        field("Key or token", key, st.kind === "mcp_command" ? "Given to the program as a variable." : "Sent with each request. Saved encrypted."),
        advanced ? field("Sent as", keyName, st.kind === "mcp_command" ? "The variable's name." : "The header's name. Authorization sends Bearer and the key.") : null) : null,
      st.plan ? planCard() : null,
      st.error ? errorLine(st.error) : null);
  };
  render();
  const offAdv = store.on("advanced", render);
  return { el: h("form", { class: "pad conn-add", onsubmit: submit, "aria-label": "Add a connection" }, body), dispose: offAdv };
}

function detailPanel(c, { onChanged }) {
  const st = { busy: "", error: "" };
  const body = h("div", { class: "conn-detail" });
  const keyInput = h("input", { class: "input", type: "password", placeholder: c.keySaved ? "A key is saved. Type a new one to replace it." : "Key or token", "aria-label": `Key for ${c.name}`, autocomplete: "new-password" });

  const run = async (what, fn) => {
    st.busy = what;
    st.error = "";
    render();
    try {
      await fn();
    } catch (error) {
      st.error = error.message;
    }
    st.busy = "";
    render();
  };

  const saveKey = (event) => {
    event.preventDefault();
    run("key", async () => {
      const { connection } = await api.patch(`/api/connections/${c.id}`, { key: keyInput.value }, { timeoutMs: 180_000 });
      keyInput.value = "";
      toast(connection.status === "connected" ? "Key saved. Connected." : "Key saved.");
      onChanged?.();
    });
  };

  const render = () => mount(body,
    h("div", { class: "conn-addr" },
      h("span", { class: "faint", text: c.kind === "mcp_command" ? "Command" : c.kind === "api" ? "Address" : "Link" }),
      h("span", { class: "mono", title: c.address, text: c.address })),
    c.error ? errorLine(c.error) : null,
    c.kind === "api"
      ? h("p", { class: "conn-note", text: "One tool sends requests under this address, with the key added. GET runs on its own; other methods ask first." })
      : c.tools.length ? h("ul", { class: "conn-tools", "aria-label": `Tools of ${c.name}` }, c.tools.map((t) => h("li", null,
        h("span", { class: "conn-tool-name", text: t.title || t.name }),
        t.readOnly ? h("span", { class: "chip", text: "Reads only" }) : null,
        t.description ? h("span", { class: "conn-tool-desc", text: t.description }) : null)))
        : h("p", { class: "conn-note", text: "No tools yet. Check again once it connects." }),
    h("form", { class: "inline conn-key", onsubmit: saveKey }, keyInput,
      h("button", { class: "btn sm", type: "submit", disabled: st.busy === "key" || null, text: st.busy === "key" ? "Saving..." : c.keySaved ? "Replace key" : "Save key" }),
      c.keySaved ? h("button", { class: "btn sm ghost", type: "button", text: "Remove key", onclick: () => run("key", async () => {
        await api.patch(`/api/connections/${c.id}`, { key: "" }, { timeoutMs: 180_000 });
        toast("Key removed.");
        onChanged?.();
      }) }) : null),
    st.error ? errorLine(st.error) : null,
    h("div", { class: "actions conn-acts" },
      h("button", { class: "btn sm", type: "button", disabled: st.busy || null, text: st.busy === "check" ? "Checking..." : "Check again",
        onclick: () => run("check", async () => {
          const { connection } = await api.post(`/api/connections/${c.id}/refresh`, undefined, { timeoutMs: 180_000 });
          toast(connection.status === "connected" ? `${connection.name} is connected.` : `${connection.name}: ${STATUS[connection.status] ?? connection.status}.`);
          onChanged?.();
        }) }),
      h("button", { class: "btn sm ghost", type: "button", text: "Remove", "aria-label": `Remove ${c.name}`, onclick: async () => {
        if (!window.confirm(`Remove ${c.name}? Chats and agents can no longer use it.`)) return;
        run("remove", async () => {
          await api.del(`/api/connections/${c.id}`);
          toast("Removed.");
          onChanged?.();
        });
      } })));
  render();
  return body;
}

export function connectionsSection() {
  const body = h("div");
  let list = null;
  let error = "";
  const open = new Set();

  const load = async () => {
    try {
      list = (await api.get("/api/connections")).connections ?? [];
      error = "";
    } catch (e) {
      list = list ?? [];
      error = e.message;
    }
    render();
  };

  const row = (c) => {
    const expanded = open.has(c.id);
    return h("div", { class: `conn${expanded ? " open" : ""}`, dataset: { id: c.id } },
      h("div", { class: "srow" },
        icon("plug"),
        h("div", { class: "txt" },
          h("div", { class: "t", text: c.name }),
          h("div", { class: "s", text: connectionLine(c) })),
        h("span", { class: "sp" }),
        h("span", { class: `chip conn-status st-${c.status || "none"}` }, h("span", { class: "dot", "aria-hidden": "true" }), STATUS[c.status] ?? c.status),
        h("button", { class: "icon-btn conn-more", type: "button", "aria-expanded": String(expanded), "aria-label": `${expanded ? "Hide" : "Show"} details of ${c.name}`,
          title: expanded ? "Hide details" : "Details", onclick: () => { if (open.has(c.id)) open.delete(c.id); else open.add(c.id); render(); } }, icon("down")),
        switchEl({ on: c.enabled, label: `Use ${c.name}`, onChange: async (on) => {
          await api.patch(`/api/connections/${c.id}`, { enabled: on });
          await load();
        } })),
      expanded ? detailPanel(c, { onChanged: load }) : null);
  };

  // Made once, so a live update never clears what is being typed.
  const form = addCard({ onAdded: () => load() });
  const adder = h("div", { class: "group" }, h("div", { class: "card" }, form.el));
  const render = () => mount(body,
    h("p", { class: "lede", text: "Tools and services the chat and agents can use." }),
    h("div", { class: "group" }, h("div", { class: "card" },
      list === null ? h("p", { class: "pad faint", style: { margin: 0 }, text: "Loading..." })
        : list.length === 0 ? h("p", { class: "pad faint empty-line", text: "No connections yet. Paste one below." })
          : list.map(row))),
    error ? errorLine(error) : null,
    adder);

  render();
  load();
  let timer = 0;
  const offLive = store.on("live:connections", () => {
    clearTimeout(timer);
    timer = setTimeout(load, 200);
  });
  return {
    el: h("section", null, h("h1", { class: "title", style: { fontSize: "26px" }, text: "Connections" }), body),
    dispose: () => { offLive(); form.dispose(); clearTimeout(timer); },
  };
}
