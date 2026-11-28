/**
 * Memory: Settings, Memory (About you, Terms, Notes, Removed, importing
 * terms), the lines under an answer ("Used memory", "Saved to memory" with
 * Undo), and what an agent learned. The files are Vault/Memory/*.md; this
 * page reads and changes them through /api/memory (src/memory.py).
 */

import { api } from "../api.js";
import { h, mount } from "../dom.js";
import { icon } from "../icons.js";
import * as store from "../store.js";
import { errorLine, seg, switchEl, toast } from "../ui.js";

const LABELS = { about: "About you", terms: "Terms", notes: "Notes", agent: "Agent" };
const FILE_OF = { about: "About me.md", terms: "Terms.md", notes: "Notes.md" };
const EVERY = [3, 6, 10, 20];

export const vaultHash = (path) => `#/vault/${String(path).split("/").map(encodeURIComponent).join("/")}`;
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const day = (ms) => (ms ? new Date(ms).toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "");

/** "You, Nov 12 · used 4 times", with a link to the chat a line came from. */
export function whereLine(line) {
  const from = {
    you: "You", chat: "From a chat", learned: "Learned in a chat", agent: "From an agent run", import: "Imported", file: "Written in the file",
  }[line.source] ?? "Written in the file";
  const when = day(line.created);
  const parts = [];
  if (line.session && (line.source === "chat" || line.source === "learned")) {
    parts.push(h("a", { href: `#/chat/${line.session}`, text: from }));
  } else {
    parts.push(from);
  }
  if (when) parts.push(`, ${when}`);
  if (line.used) parts.push(` · used ${plural(line.used, "time")}`);
  return parts;
}

/** What a saved line says: "Snag, a defect..." for a term, the line for the rest. */
function savedText(entry) {
  if (entry.kind === "terms" && entry.term) return [h("b", { text: entry.term }), `, ${entry.meaning || ""}`];
  if (entry.kind === "terms") {
    const found = /^\*\*(.+?)\*\*:\s*(.*)$/.exec(entry.text || "");
    if (found) return [h("b", { text: found[1] }), `, ${found[2].replace(/\s+Also:.*$/, "")}`];
  }
  return entry.text || "";
}

/* ---------- Under an answer ---------- */

/**
 * The memory lines under one answer: what it used (a button that opens the
 * list) and what was saved or taken out, with Undo. `onUndo(entry)` takes a
 * saved line back.
 */
export function memoryLines(memory, { onUndo, open = false, onToggle } = {}) {
  const used = memory?.used ?? [];
  const saved = (memory?.saved ?? []).filter((s) => s.action !== "forgot" || s.text);
  if (!used.length && !saved.length) return null;
  const rows = [];
  if (used.length) {
    const terms = used.filter((u) => u.kind === "terms").map((u) => u.term).filter(Boolean);
    const about = used.filter((u) => u.kind === "about").length;
    const notes = used.filter((u) => u.kind === "notes" || u.kind === "agent").length;
    const bits = [terms.length > 3 ? plural(terms.length, "term") : terms.join(", "), about ? plural(about, "line about you", "lines about you") : "",
      notes ? plural(notes, "note") : ""].filter(Boolean);
    const words = bits.length > 1 ? `${bits.slice(0, -1).join(", ")} and ${bits.at(-1)}` : bits[0];
    rows.push(h("div", { class: "mem-line mem-used-line" }, icon("spark", { size: 14 }), h("span", { text: "Used memory:" }),
      h("button", { class: "linkbtn", type: "button", "aria-expanded": String(open), text: words, onclick: () => onToggle?.(!open) })));
    if (open) {
      rows.push(h("ul", { class: "mem-used" }, used.map((u) => h("li", null,
        h("span", { class: "k", text: LABELS[u.kind] ?? "Note" }),
        h("span", { text: u.kind === "terms" && u.term ? `${u.term}: ${u.meaning}` : u.text })))));
    }
  }
  for (const entry of saved) {
    const forgot = entry.action === "forgot";
    rows.push(h("div", { class: `mem-line mem-saved${entry.undone ? " undone" : ""}`, dataset: { id: entry.id } },
      icon(forgot ? "trash" : "check", { size: 14 }),
      h("span", { text: entry.undone ? "Taken back:" : forgot ? "Taken out of memory:" : entry.learned ? "Learned:" : "Saved to memory:" }),
      h("span", { class: "mem-text" }, savedText(entry)),
      !forgot && !entry.undone && onUndo ? h("button", { class: "linkbtn", type: "button", text: "Undo", onclick: () => onUndo(entry) }) : null,
      !entry.undone ? h("a", { class: "linkbtn", href: "#/settings/memory", text: forgot ? "Removed" : "Edit" }) : null));
  }
  return h("div", { class: "mem-lines" }, rows);
}

/* ---------- Settings, Memory ---------- */

export function memorySection() {
  const body = h("div");
  const st = { data: null, error: "", tab: "about", editing: null, importing: null, busy: false };
  let lastTab = "about";

  const load = async () => {
    try {
      st.data = await api.get("/api/memory");
      st.error = "";
    } catch (error) {
      st.error = error.message;
    }
    render();
  };

  const act = async (fn, done = "") => {
    st.busy = true;
    try {
      await fn();
      if (done) toast(done);
      st.editing = null;
      await load();
    } catch (error) {
      toast(error.message);
    } finally {
      st.busy = false;
      render();
    }
  };

  const setPref = async (change) => {
    await api.patch("/api/prefs", change);
    store.setPrefs(change);
    await load();
  };

  const switches = () => {
    const s = st.data.settings;
    return h("div", { class: "group" }, h("div", { class: "card" },
      h("div", { class: "srow" },
        h("div", { class: "txt" }, h("div", { class: "t", text: "Use memory" }), h("div", { class: "s", text: "Chats and agents get what fits the question." })),
        h("span", { class: "sp" }),
        switchEl({ on: s.use, label: "Use memory", onChange: (on) => setPref({ memoryUse: on }) })),
      h("div", { class: "srow" },
        h("div", { class: "txt" }, h("div", { class: "t", text: "Learn from chats" }),
          h("div", { class: "s", text: "Saves facts and terms you mention. Each one shows in the chat, with Undo." })),
        h("span", { class: "sp" }),
        switchEl({ on: s.use && s.learn, label: "Learn from chats", disabled: !s.use, onChange: (on) => setPref({ memoryLearn: on }) })),
      advancedOn() && s.use && s.learn ? h("div", { class: "srow" },
        h("div", { class: "txt" }, h("div", { class: "t", text: "Look back over a chat every" }),
          h("div", { class: "s", text: "How often the chat's own model reads your recent messages for things to keep." })),
        h("span", { class: "sp" }),
        h("select", { class: "input", style: { width: "150px" }, "aria-label": "Look back over a chat every",
          onchange: (event) => setPref({ memoryEvery: Number(event.target.value) }).catch((e) => toast(e.message)) },
        [...new Set([...EVERY, s.every])].sort((a, b) => a - b).map((n) => h("option", { value: String(n), selected: n === s.every || null, text: `${n} messages` })))) : null));
  };

  const tabs = () => {
    const d = st.data;
    const count = (k) => (d[k] ?? []).length;
    const options = [
      { value: "about", label: count("about") ? `About you ${count("about")}` : "About you" },
      { value: "terms", label: count("terms") ? `Terms ${count("terms")}` : "Terms" },
      { value: "notes", label: count("notes") ? `Notes ${count("notes")}` : "Notes" },
      { value: "removed", label: "Removed" },
    ];
    const file = FILE_OF[st.tab] ? `${d.folder}/${FILE_OF[st.tab]}` : `${d.folder}/Removed.md`;
    return h("div", { class: "mem-tabs" },
      seg(options, st.tab, (value) => { st.tab = value; st.editing = null; st.importing = null; render(); }, "Memory"),
      h("span", { class: "sp" }),
      h("a", { class: "more mem-open", href: vaultHash(file), text: "Open in Vault" }));
  };

  const editRow = (line) => {
    const input = h("input", { class: "input", value: line.text, "aria-label": "Line", autocomplete: "off" });
    queueMicrotask(() => input.focus());
    return h("form", { class: "srow mem-add mem-edit", onsubmit: (event) => {
      event.preventDefault();
      act(() => api.patch(`/api/memory/lines/${line.kind}/${line.id}`, { text: input.value }), "Saved.");
    } }, input,
    h("button", { class: "btn sm primary", type: "submit", text: "Save" }),
    h("button", { class: "btn sm ghost", type: "button", text: "Cancel", onclick: () => { st.editing = null; render(); } }));
  };

  const acts = (line) => h("div", { class: "acts" },
    h("button", { class: "btn sm ghost", type: "button", text: "Edit", "aria-label": `Edit: ${line.term || line.text}`,
      onclick: () => { st.editing = line.id; render(); } }),
    h("button", { class: "btn sm ghost", type: "button", text: "Delete", "aria-label": `Delete: ${line.term || line.text}`,
      onclick: () => act(() => api.del(`/api/memory/lines/${line.kind}/${line.id}`), "Moved to Removed.") }));

  const lineRows = (kind) => {
    const lines = st.data[kind] ?? [];
    const placeholder = kind === "about" ? 'Add a line: "I work in Eastern time"' : 'Add a note: "Invoices over $5,000 go to Tomas"';
    const input = h("input", { class: "input", placeholder, "aria-label": kind === "about" ? "Add a line about you" : "Add a note", autocomplete: "off" });
    return h("div", { class: "card mem-list" },
      lines.length ? null : h("p", { class: "pad faint mem-empty", text: kind === "about"
        ? "Nothing yet. Tell Athena about yourself in a chat, or add a line here."
        : "Nothing yet. Notes are facts that last: where things go, who handles what." }),
      lines.map((line) => (st.editing === line.id ? editRow(line) : h("div", { class: "srow mem-row", dataset: { id: line.id } },
        h("div", { class: "txt" }, h("div", { class: "t", text: line.text }), h("div", { class: "s" }, whereLine(line))),
        acts(line)))),
      h("form", { class: "srow mem-add", onsubmit: (event) => {
        event.preventDefault();
        if (!input.value.trim()) return;
        act(() => api.post("/api/memory/lines", { kind, text: input.value }));
      } }, input, h("button", { class: "btn sm", type: "submit", disabled: st.busy || null, text: "Add" })));
  };

  const termEdit = (line) => {
    const term = h("input", { class: "input", value: line.term, "aria-label": "Term", autocomplete: "off" });
    const meaning = h("input", { class: "input", value: line.meaning, "aria-label": "What it means", autocomplete: "off" });
    const also = h("input", { class: "input", value: (line.also ?? []).join(", "), placeholder: "Other spellings, with commas", "aria-label": "Other spellings" });
    queueMicrotask(() => meaning.focus());
    return h("form", { class: "srow term-edit", onsubmit: (event) => {
      event.preventDefault();
      act(() => api.patch(`/api/memory/lines/terms/${line.id}`, {
        term: term.value, meaning: meaning.value, also: also.value.split(",").map((a) => a.trim()).filter(Boolean),
      }), "Saved.");
    } }, term, meaning, also,
    h("div", { class: "acts" },
      h("button", { class: "btn sm primary", type: "submit", text: "Save" }),
      h("button", { class: "btn sm ghost", type: "button", text: "Cancel", onclick: () => { st.editing = null; render(); } })));
  };

  const termRows = () => {
    const lines = st.data.terms ?? [];
    const term = h("input", { class: "input", placeholder: "Term", "aria-label": "Term", autocomplete: "off" });
    const meaning = h("input", { class: "input", placeholder: "What it means here", "aria-label": "What it means", autocomplete: "off" });
    return h("div", { class: "card mem-list" },
      lines.length ? null : h("p", { class: "pad faint mem-empty", text: "No terms yet. Add the words your work uses, or import a list." }),
      lines.map((line) => (st.editing === line.id ? termEdit(line) : h("div", { class: "srow term", dataset: { id: line.id } },
        h("div", null, h("div", { class: "name", text: line.term }), line.also?.length ? h("div", { class: "also", text: `Also: ${line.also.join(", ")}` }) : null),
        h("div", { class: "txt" }, h("div", { class: "t", text: line.meaning }), h("div", { class: "s" }, whereLine(line))),
        acts(line)))),
      h("form", { class: "srow term-add", onsubmit: (event) => {
        event.preventDefault();
        if (!term.value.trim() || !meaning.value.trim()) return;
        act(() => api.post("/api/memory/lines", { kind: "terms", term: term.value, meaning: meaning.value }));
      } }, term, meaning, h("button", { class: "btn sm", type: "submit", disabled: st.busy || null, text: "Add" })));
  };

  const importBox = () => {
    const imp = st.importing;
    if (imp.terms) {
      const fresh = imp.terms.filter((t) => !t.exists).length;
      const same = imp.terms.length - fresh;
      return h("div", { class: "card mem-import" },
        h("div", { class: "srow" }, h("div", { class: "txt" }, h("div", { class: "t", text: `${plural(imp.terms.length, "term")} found` }),
          h("div", { class: "s", text: same ? `${plural(fresh, "new term")}; ${plural(same, "term")} already here will be replaced.` : "All of them are new." }))),
        h("div", { class: "mem-import-list" }, imp.terms.slice(0, 200).map((t) => h("div", { class: "term mem-import-row" },
          h("div", { class: "name", text: t.term }), h("div", { class: "t", text: t.meaning }),
          t.exists ? h("span", { class: "chip", text: "Replaces" }) : h("span")))),
        imp.terms.length > 200 ? h("p", { class: "pad faint small", style: { margin: 0 }, text: `And ${imp.terms.length - 200} more.` }) : null,
        h("div", { class: "srow mem-import-acts" }, h("span", { class: "sp" }),
          h("button", { class: "btn sm ghost", type: "button", text: "Cancel", onclick: () => { st.importing = null; render(); } }),
          h("button", { class: "btn sm primary", type: "button", disabled: st.busy || null, text: `Add ${plural(imp.terms.length, "term")}`,
            onclick: () => act(async () => {
              const { result } = await api.post("/api/memory/import", { terms: imp.terms });
              st.importing = null;
              toast(`Added ${result.added}, replaced ${result.changed}${result.skipped ? `, skipped ${result.skipped}` : ""}.`);
            }) })));
    }
    const text = h("textarea", { class: "input mem-import-text", rows: 5, "aria-label": "Terms to import",
      placeholder: "One term per line, like:\nPO: purchase order\nCallout: an unplanned visit, billed by the hour" });
    const file = h("input", { type: "file", accept: ".csv,.tsv,.txt,.xlsx,.xlsm", hidden: true, onchange: async () => {
      const picked = file.files?.[0];
      if (!picked) return;
      try {
        st.importing = await api.upload("/api/memory/import/file", picked);
        render();
      } catch (error) {
        toast(error.message);
      }
    } });
    return h("div", { class: "card mem-import" },
      h("div", { class: "pad" }, text, imp.error ? errorLine(imp.error) : null),
      h("div", { class: "srow mem-import-acts" },
        h("button", { class: "btn sm", type: "button", onclick: () => file.click() }, icon("upload", { size: 14 }), "Pick a CSV or Excel file"), file,
        h("span", { class: "sp" }),
        h("button", { class: "btn sm ghost", type: "button", text: "Cancel", onclick: () => { st.importing = null; render(); } }),
        h("button", { class: "btn sm primary", type: "button", text: "Read the list", onclick: async () => {
          try {
            st.importing = await api.post("/api/memory/import/preview", { text: text.value });
          } catch (error) {
            st.importing = { error: error.message };
          }
          render();
        } })));
  };

  const removedRows = () => {
    const items = st.data.removed ?? [];
    return h("div", { class: "card mem-list" },
      items.length ? null : h("p", { class: "pad faint mem-empty", text: "Nothing removed. Lines you delete or replace show here, so you can put them back." }),
      items.map((item) => h("div", { class: "srow mem-row", dataset: { id: item.id } },
        h("div", { class: "txt" }, h("div", { class: "t", text: item.text.replace(/\*\*/g, "") }),
          h("div", { class: "s", text: `${item.kind === "agent" ? `Notes of ${item.agent}` : LABELS[item.kind]}${item.removedOn ? `, removed ${day(new Date(`${item.removedOn}T12:00:00`).getTime())}` : ""}` })),
        h("div", { class: "acts" }, h("button", { class: "btn sm ghost", type: "button", text: "Restore", "aria-label": `Restore: ${item.text}`,
          onclick: () => act(() => api.post(`/api/memory/removed/${item.id}/restore`), "Restored.") })))));
  };

  const foot = () => {
    const d = st.data;
    if (st.tab === "about") {
      const lines = d.about.length;
      const past = lines - d.aboutSent;
      return h("div", { class: "mem-foot" }, h("span", { text: lines
        ? `Sent with every chat: ${plural(d.aboutSent, "line")}, ${Math.min(d.aboutChars, d.aboutBudget).toLocaleString("en-US")} of ${d.aboutBudget.toLocaleString("en-US")} characters.${past > 0 ? ` ${plural(past, "line")} past that stay in the file.` : ""}`
        : "Sent with every chat, up to 1,500 characters." }));
    }
    if (st.tab === "terms") {
      return h("div", { class: "mem-foot" },
        h("span", { text: d.terms.length && d.termsWhole ? `All ${plural(d.terms.length, "term")} go with every chat while the list is short.`
          : d.terms.length ? "Chats get the terms the question mentions, up to 15." : "Short lists go with every chat; long ones by the words of the question." }),
        h("span", { class: "sp" }),
        st.importing ? null : h("button", { class: "btn sm", type: "button", onclick: () => { st.importing = {}; render(); } }, icon("upload", { size: 14 }), "Import a list"));
    }
    if (st.tab === "notes") return h("div", { class: "mem-foot" }, h("span", { text: "Chats get the notes that fit the question, up to 6." }));
    return null;
  };

  const render = () => {
    if (st.error && !st.data) {
      mount(body, errorLine(st.error));
      return;
    }
    if (!st.data) {
      mount(body, h("p", { class: "faint", text: "Loading..." }));
      return;
    }
    if (!st.data.vault) {
      mount(body, h("div", { class: "group" }, h("div", { class: "card" }, h("div", { class: "srow" },
        h("div", { class: "txt" }, h("div", { class: "t", text: "Memory lives in the Vault" }), h("div", { class: "s", text: "Choose a Vault first. Memory is kept there as files you can read." })),
        h("span", { class: "sp" }), h("a", { class: "btn sm", href: "#/settings/general", text: "Settings, General" })))));
      return;
    }
    const list = st.tab === "terms" ? termRows() : st.tab === "removed" ? removedRows() : lineRows(st.tab);
    mount(body, switches(),
      h("div", { class: "group" }, tabs(), list, st.tab === "terms" && st.importing ? importBox() : null, foot()));
    lastTab = st.tab;
  };

  render();
  load();
  const offLive = store.on("live:memory", () => { if (!st.editing && !st.importing) load(); });
  const offAdv = store.on("advanced", render);
  return {
    el: h("section", { class: "memory-settings" }, h("h1", { class: "title", style: { fontSize: "26px" }, text: "Memory" }),
      h("p", { class: "lede", text: "What Athena keeps about you and your work, as files in Vault/Memory." }), body),
    dispose: () => { offLive(); offAdv(); void lastTab; },
  };
}

function advancedOn() {
  try {
    return localStorage.getItem("athena-lite-advanced") === "1";
  } catch {
    return false;
  }
}

/* ---------- Agents ---------- */

/** The Memory group in the agent editor: two switches and its own notes. */
export function agentMemoryGroup(draft, { agentId, onChange }) {
  const box = h("div", { class: "group ag-memory" });
  let notes = null;
  const load = async () => {
    if (!agentId) return;
    try {
      notes = (await api.get(`/api/memory?agent=${encodeURIComponent(agentId)}`)).agent ?? [];
    } catch {
      notes = [];
    }
    paint();
  };
  const paint = () => {
    const uses = draft.usesMemory !== false;
    mount(box, h("h3", { text: "Memory" }), h("div", { class: "card" },
      h("div", { class: "srow" },
        h("div", { class: "txt" }, h("div", { class: "t", text: "Uses your memory" }), h("div", { class: "s", text: "About you and Terms go with every run." })),
        h("span", { class: "sp" }),
        switchEl({ on: uses, label: "Uses your memory", onChange: (on) => { draft.usesMemory = on; onChange?.(); paint(); } })),
      h("div", { class: "srow" },
        h("div", { class: "txt" }, h("div", { class: "t", text: "Learns from its runs" }),
          h("div", { class: "s", text: "Keeps its own notes in Vault/Memory/Agents. Each one shows in the run, with Undo." })),
        h("span", { class: "sp" }),
        switchEl({ on: uses && Boolean(draft.learns), label: "Learns from its runs", disabled: !uses, onChange: (on) => { draft.learns = on; onChange?.(); paint(); } })),
      (notes ?? []).map((line) => h("div", { class: "srow mem-row", dataset: { id: line.id } },
        h("div", { class: "txt" }, h("div", { class: "t", text: line.text }), h("div", { class: "s" }, whereLine(line))),
        h("div", { class: "acts" }, h("button", { class: "btn sm ghost", type: "button", text: "Delete", "aria-label": `Delete: ${line.text}`,
          onclick: async () => {
            try {
              await api.del(`/api/memory/lines/agent/${line.id}?agent=${encodeURIComponent(agentId)}`);
              await load();
            } catch (error) {
              toast(error.message);
            }
          } }))))));
  };
  paint();
  load();
  return box;
}

/** What a run added to its agent's notes, with Undo. */
export function runMemory(run, { onChange } = {}) {
  const learned = run.result?.memory ?? [];
  if (!learned.length) return null;
  return memoryLines({ saved: learned }, {
    onUndo: async (entry) => {
      try {
        await api.post("/api/memory/undo", { runId: run.id, id: entry.id });
        entry.undone = true;
        onChange?.();
      } catch (error) {
        toast(error.message);
      }
    },
  });
}
