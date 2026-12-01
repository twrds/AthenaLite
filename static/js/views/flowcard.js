/**
 * The card on the right of the workflow editor: what is selected, in two
 * tabs. Basics holds what a person needs to make the workflow work; Advanced
 * holds the rest.
 *
 * The card never saves. A change goes through `ctx.change(fn)`, which records
 * an undo step, marks the workflow unsaved and repaints; text fields write as
 * you type through `ctx.quiet(fn)`, which repaints the canvas but not the
 * card under the caret, and `ctx.commit()` closes that undo step.
 */

import { h } from "../dom.js";
import { icon } from "../icons.js";
import {
  DECISION, INSERTS, choicesOf, fieldsOf, hasDecision, insertName, labelOf, listOwners, nodeOf, reaches, whenWords,
} from "./flowmodel.js";

const FIELD_KINDS = [["text", "Text"], ["number", "A number"], ["boolean", "Yes or no"], ["words", "One of some words"]];

/* ---------- Small parts ---------- */

function field(label, control, hint = "") {
  return h("div", { class: "field wf-field" }, h("span", { text: label }), control, hint ? h("span", { class: "ag-hint", text: hint }) : null);
}

function textBox(label, value, onInput, { area = false, rows = 3, placeholder = "", mono = false } = {}) {
  const input = area
    ? h("textarea", { class: `input wf-area${mono ? " wf-mono" : ""}`, rows: String(rows), "aria-label": label, placeholder, spellcheck: mono ? "false" : null })
    : h("input", { class: "input", type: "text", "aria-label": label, placeholder });
  input.value = value ?? "";
  input.addEventListener("input", () => onInput(input.value));
  return input;
}

function chip(text, on, onclick, label = "") {
  return h("button", { class: `wf-chip${on ? " on" : ""}`, type: "button", "aria-pressed": String(Boolean(on)), "aria-label": label || null, onclick, text });
}

function choose(label, options, value, onchange) {
  const el = h("select", { class: "input wf-select", "aria-label": label },
    options.map(([v, t]) => h("option", { value: String(v), text: t, selected: String(v) === String(value ?? "") ? true : null })));
  el.addEventListener("change", () => onchange(el.value));
  return el;
}

function note(text, warn = false) {
  return h("p", { class: `wf-note${warn ? " warn" : ""}`, text });
}

/** Words and controls in a line. Spaces between them keep it one sentence for a screen reader. */
function sentence(...parts) {
  return h("div", { class: "wf-sentence" }, parts.flatMap((p, i) => [i ? " " : null, typeof p === "string" ? h("span", { text: p }) : p]));
}

function linkRows(rows) {
  return h("ul", { class: "wf-links" }, rows.map(([to, how]) => h("li", null, h("span", { class: "wf-link-to", text: to }), how ? h("span", { class: "faint", text: how }) : null)));
}

/** Words as chips, with a box to add more (comma separated). */
export function wordsEditor(words, onChange, { label = "words", placeholder = "Add a word" } = {}) {
  const input = h("input", { class: "input wf-word-in", type: "text", "aria-label": `Add a word to ${label}`, placeholder });
  const add = () => {
    const parts = input.value.split(",").map((w) => w.trim()).filter(Boolean);
    if (parts.length) onChange([...new Set([...words, ...parts])]);
  };
  input.addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); add(); } });
  input.addEventListener("change", add);
  return h("div", { class: "wf-words" },
    words.map((w) => h("span", { class: "chip wf-word" }, h("span", { text: w }),
      h("button", { type: "button", "aria-label": `Remove ${w}`, onclick: () => onChange(words.filter((x) => x !== w)) }, icon("close", { size: 12 })))),
    input);
}

function setFields(node, fields) {
  if (Object.keys(fields).length) node.answer = { fields };
  else delete node.answer;
}

/* ---------- What to do, with insert chips ---------- */

/** The prompt as text with its inserts shown as named chips. The model keeps `{{name}}`. */
function promptBox(node, ctx) {
  const box = h("div", { class: "input wf-rich", contenteditable: "true", role: "textbox", "aria-multiline": "true", "aria-label": "What to do", spellcheck: "true" });
  for (const part of String(node.prompt ?? "").split(/(\{\{\s*\w+\s*\}\})/)) {
    const m = part.match(/^\{\{\s*(\w+)\s*\}\}$/);
    if (m) box.append(insertChip(m[1]));
    else if (part) box.append(document.createTextNode(part));
  }
  const read = () => {
    let out = "";
    const walk = (el) => {
      for (const child of el.childNodes) {
        if (child.nodeType === 3) out += child.textContent;
        else if (child.dataset?.insert) out += `{{${child.dataset.insert}}}`;
        else if (child.nodeName === "BR") out += "\n";
        else if (child.nodeName === "DIV" || child.nodeName === "P") { if (out && !out.endsWith("\n")) out += "\n"; walk(child); }
        else walk(child);
      }
    };
    walk(box);
    return out;
  };
  box.addEventListener("input", () => ctx.quiet(() => { node.prompt = read(); }));
  box.addEventListener("blur", () => ctx.commit());
  const insert = (name) => (event) => {
    event.preventDefault();
    const piece = insertChip(name);
    const sel = window.getSelection?.();
    if (sel && sel.rangeCount && box.contains(sel.anchorNode)) {
      const range = sel.getRangeAt(0);
      range.deleteContents();
      range.insertNode(piece);
      range.setStartAfter(piece);
      range.collapse(true);
    } else {
      box.append(" ", piece);
    }
    ctx.quiet(() => { node.prompt = read(); });
    ctx.commit();
  };
  return h("div", { class: "field wf-field" },
    h("span", { text: "What to do" }),
    box,
    h("div", { class: "wf-insert" }, h("span", { class: "faint small", text: "Insert" }),
      INSERTS.map(([name, words]) => h("button", { class: "wf-chip sm", type: "button", "aria-label": `Insert ${words}`, text: words, onmousedown: insert(name), onclick: (e) => { if (e.detail === 0) insert(name)(e); } }))),
    h("span", { class: "ag-hint", text: "The answers of the steps before are handed over even when you leave them out." }));
}

function insertChip(name) {
  return h("span", { class: "wf-insert-chip", contenteditable: "false", dataset: { insert: name }, text: insertName(name) });
}

/* ---------- Answers ---------- */

function answerBasics(node, ctx) {
  const choices = choicesOf(node);
  if (!choices.length) {
    return field("It answers with",
      h("div", { class: "wf-chips" },
        chip("Its own words", true, () => {}),
        chip("A choice of words", false, () => ctx.change(() => { setFields(node, { ...fieldsOf(node), choice: [] }); }))),
      node.kind === "python" ? "Print a JSON object to give answer fields." : "A choice lets a link go one way or another on the answer.");
  }
  return h("div", { class: "wf-group" }, choices.map(({ name, words }) => field(
    name === DECISION ? "It decides with one of" : `It answers ${name.replace(/_/g, " ")} with one of`,
    wordsEditor(words, (next) => ctx.change(() => { setFields(node, { ...fieldsOf(node), [name]: next }); }), { label: name }),
    name === DECISION ? "Used to send work back: again sends it back." : "")));
}

function answerAdvanced(node, ctx) {
  const rows = Object.entries(fieldsOf(node)).map(([name, kind]) => ({ name, kind: Array.isArray(kind) ? "words" : kind, words: Array.isArray(kind) ? kind : [] }));
  const write = (next) => ctx.change(() => {
    const out = {};
    for (const row of next) {
      const name = String(row.name ?? "").trim();
      if (name) out[name] = row.kind === "words" ? row.words : row.kind;
    }
    setFields(node, out);
  });
  return field("Answer fields", h("div", { class: "wf-group" },
    rows.map((row, i) => {
      const name = h("input", { class: "input", type: "text", "aria-label": "Field name", value: row.name, spellcheck: "false" });
      name.addEventListener("change", () => write(rows.map((r, j) => (j === i ? { ...r, name: name.value.trim() } : r))));
      return h("div", { class: "wf-answer-row" },
        h("div", { class: "wf-answer-line" }, name,
          choose("Field kind", FIELD_KINDS, row.kind, (kind) => write(rows.map((r, j) => (j === i ? { ...r, kind } : r)))),
          h("button", { class: "icon-btn", type: "button", "aria-label": `Remove ${row.name}`, title: "Remove", onclick: () => write(rows.filter((_r, j) => j !== i)) }, icon("close", { size: 14 }))),
        row.kind === "words" ? wordsEditor(row.words, (words) => write(rows.map((r, j) => (j === i ? { ...r, words } : r))), { label: row.name }) : null);
    }),
    h("button", { class: "btn sm", type: "button", onclick: () => write([...rows, { name: `field${rows.length + 1}`, kind: "text", words: [] }]) }, icon("plus", { size: 14 }), "Add a field")),
  node.kind === "python" ? "Filled from the JSON object the code prints." : "The step ends its answer with these fields as well as words.");
}

/* ---------- Steps ---------- */

function goesNext(node, ctx) {
  const { model, agents } = ctx;
  const name = (id) => labelOf(model, id, agents);
  const outs = [
    ...model.edges.filter((e) => e.from === node.id).map((e) => [name(e.to), model.picks.some((p) => p.by === node.id && p.nodes.includes(e.to)) ? "if it picks it" : whenWords(e)]),
    ...model.sendBack.filter((b) => b.node === node.id).map((b) => [name(b.to), `sends back, up to ${b.times} ${b.times === 1 ? "time" : "times"}`]),
  ];
  const returns = model.sendBack.filter((b) => b.to === node.id).map((b) => name(b.node));
  return [
    field("Goes next", outs.length ? linkRows(outs)
      : model.nodes.length > 1 && !model.edges.some((e) => e.to === node.id) ? note("Not linked yet. Drag from the dot on its right edge to the step that comes next.", true)
        : note("Nothing comes after it. Its answer is the workflow's answer.")),
    returns.length ? note(`${returns.join(" and ")} can send work back here to be redone.`) : null,
  ];
}

function agentStepCard(node, ctx) {
  const { model, agents } = ctx;
  const body = [];
  if (ctx.tab === "basics") {
    const usable = agents.filter((a) => a.enabled !== false || a.id === node.agentId);
    body.push(field("Name", textBox("Step name", node.label, (v) => ctx.quiet(() => { node.label = v; }),
      { placeholder: agents.find((a) => a.id === node.agentId)?.name || "Step" })));
    if (ctx.naming === node.id) {
      const name = h("input", { class: "input", type: "text", "aria-label": "New agent name", placeholder: "Report checker" });
      const make = () => { if (name.value.trim()) ctx.newAgent(node, name.value.trim()); else name.focus(); };
      name.addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); make(); } if (event.key === "Escape") ctx.stopNaming(); });
      setTimeout(() => name.focus(), 0);
      body.push(field("New agent", h("div", { class: "wf-inline" }, name, h("button", { class: "btn sm primary", type: "button", text: "Make it", onclick: make }),
        h("button", { class: "btn sm ghost", type: "button", text: "Cancel", onclick: () => ctx.stopNaming() })),
      "It starts reading the Vault. Give it instructions and abilities in its editor later."));
    } else {
      body.push(field("Who does it", choose("Who does it",
        [["", "Pick an agent"], ...usable.map((a) => [a.id, a.enabled === false ? `${a.name} (off)` : a.name]), ["__new", "New agent..."]],
        node.agentId, (value) => { if (value === "__new") ctx.startNaming(node); else ctx.change(() => { node.agentId = value; }); })));
    }
    body.push(promptBox(node, ctx));
    body.push(answerBasics(node, ctx));
    body.push(...goesNext(node, ctx));
  } else {
    body.push(answerAdvanced(node, ctx));
    body.push(field("Edit as text", textBox("What to do as text", node.prompt, (v) => ctx.quiet(() => { node.prompt = v; }), { area: true, rows: 5, mono: true }),
      `The same text with its inserts written out: ${INSERTS.map(([k]) => `{{${k}}}`).join(" ")}`));
    const agent = agents.find((a) => a.id === node.agentId);
    if (agent) body.push(field("The agent", h("a", { class: "btn sm", href: `#/agents/${encodeURIComponent(agent.id)}/edit` }, icon("pen", { size: 14 }), `Edit ${agent.name}`),
      "Its instructions, model and what it can use apply to this step."));
  }
  return card({ title: labelOf(model, node.id, agents), kind: "Agent step" }, body, [
    h("button", { class: "btn sm", type: "button", text: "Duplicate", onclick: () => ctx.duplicate(node.id) }),
    h("button", { class: "btn sm ghost", type: "button", text: "Remove", onclick: () => ctx.remove() }),
  ], ctx);
}

function pythonStepCard(node, ctx) {
  const { model, agents } = ctx;
  const body = [];
  if (ctx.tab === "basics") {
    body.push(field("Name", textBox("Step name", node.label, (v) => ctx.quiet(() => { node.label = v; }), { placeholder: "Python" })));
    body.push(field("Python code", textBox("Python code", node.code, (v) => ctx.quiet(() => { node.code = v; }), { area: true, rows: 9, mono: true }),
      "Runs in a contained folder with the run folder's files and workflow.json. No web, no shell. Files it makes go to the run folder."));
    body.push(field("Vault files", textBox("Vault files", (node.vaultFiles ?? []).join("\n"), (v) => ctx.quiet(() => {
      const paths = v.split("\n").map((line) => line.trim()).filter(Boolean);
      if (paths.length) node.vaultFiles = paths; else delete node.vaultFiles;
    }), { area: true, rows: 2, mono: true, placeholder: "Campaigns/Inputs" }),
      "Folders or files it may read, one per line. They are copied in under vault/, like vault/Campaigns/Inputs."));
    const seconds = h("input", { class: "input wf-num", type: "number", min: "5", max: "600", "aria-label": "Time limit in seconds" });
    seconds.value = String(node.timeout ?? 60);
    seconds.addEventListener("change", () => ctx.change(() => { node.timeout = Math.max(5, Math.min(600, Number(seconds.value) || 60)); }));
    body.push(field("Time limit", sentence(seconds, "seconds"), "It stops when the time is up, and the step fails."));
    body.push(answerBasics(node, ctx));
    body.push(...goesNext(node, ctx));
  } else {
    body.push(answerAdvanced(node, ctx));
    body.push(note("workflow.json holds request, previous, answers, fields, feedback, task and date."));
  }
  return card({ title: labelOf(model, node.id, agents), kind: "Python step" }, body, [
    h("button", { class: "btn sm", type: "button", text: "Duplicate", onclick: () => ctx.duplicate(node.id) }),
    h("button", { class: "btn sm ghost", type: "button", text: "Remove", onclick: () => ctx.remove() }),
  ], ctx);
}

/* ---------- Links ---------- */

function edgeCard(edge, ctx) {
  const { model, agents } = ctx;
  const from = nodeOf(model, edge.from);
  const a = labelOf(model, edge.from, agents);
  const b = labelOf(model, edge.to, agents);
  const picked = model.picks.some((p) => p.by === edge.from && p.nodes.includes(edge.to));
  const w = edge.when ?? null;
  const mode = !w ? "always" : w.otherwise ? "otherwise" : "ok" in w ? (w.ok ? "ok" : "fail") : "when";
  const choices = choicesOf(from);
  const yesNo = Object.entries(fieldsOf(from)).filter(([, k]) => k === "boolean").map(([n]) => n);
  const body = [];
  if (ctx.tab === "basics") {
    body.push(field("From and to", h("p", { class: "wf-fromto" }, h("b", { text: a }), " to ", h("b", { text: b }))));
    if (picked) {
      body.push(note(`${a} picks one of its steps. Only the one it picks runs.`));
    } else {
      body.push(field("Goes", h("div", { class: "wf-chips" },
        chip("Always", mode === "always", () => ctx.change(() => { delete edge.when; })),
        chip("Only when", mode === "when", () => ctx.change(() => { edge.when = { field: choices[0]?.name ?? yesNo[0] ?? "", is: "" }; })),
        chip("Otherwise", mode === "otherwise", () => ctx.change(() => { edge.when = { otherwise: true }; })),
        from?.kind === "python" ? chip("When it succeeds", mode === "ok", () => ctx.change(() => { edge.when = { ok: true }; })) : null,
        from?.kind === "python" ? chip("When it fails", mode === "fail", () => ctx.change(() => { edge.when = { ok: false }; })) : null)));
      if (mode === "when") {
        const names = [...choices.map((c) => c.name), ...yesNo];
        if (!names.length) {
          body.push(note(`${a} answers in its own words, so there is nothing to check yet. Give it a choice of words:`, true));
          body.push(wordsEditor([], (next) => ctx.change(() => {
            setFields(from, { ...fieldsOf(from), choice: next });
            edge.when = { field: "choice", is: next[0] };
            ctx.say(`${a} now answers with one of: ${next.join(", ")}.`);
          }), { label: a, placeholder: "data, words, other" }));
        } else {
          const name = names.includes(w.field) ? w.field : names[0];
          const words = yesNo.includes(name) ? [["true", "yes"], ["false", "no"]] : (choices.find((c) => c.name === name)?.words ?? []).map((x) => [x, x]);
          body.push(sentence(`When ${a} answers`,
            names.length > 1 ? choose("Which answer", names.map((n) => [n, n.replace(/_/g, " ")]), name, (value) => ctx.change(() => { edge.when = { field: value, is: "" }; }))
              : h("b", { text: name.replace(/_/g, " ") }),
            "with",
            choose("Which word", [["", "pick a word"], ...words], w.is === true ? "true" : w.is === false ? "false" : w.is,
              (value) => ctx.change(() => { edge.when = { field: name, is: yesNo.includes(name) ? value === "true" : value }; }))));
        }
      }
      body.push(note(mode === "always" ? `${b} runs every time ${a} is done.`
        : mode === "otherwise" ? `${b} runs when none of the other links from ${a} apply.`
          : mode === "ok" ? `${b} runs when the Python step ends without an error.`
            : mode === "fail" ? `${b} runs when the Python step fails, and the run goes on.`
              : `${b} runs only in this case. Other links from ${a} can take the other cases.`));
    }
  } else {
    const others = model.edges.filter((e) => e.from === edge.from && e.to !== edge.to);
    body.push(field(`Other links from ${a}`, others.length ? linkRows(others.map((e) => [labelOf(model, e.to, agents), whenWords(e)])) : note("None.")));
  }
  return card({ title: `${a} to ${b}`, kind: picked ? "Pick one" : edge.when ? "Only when" : "Then" }, body,
    [h("button", { class: "btn sm ghost", type: "button", text: "Remove the link", onclick: () => ctx.remove() })], ctx);
}

function backCard(from, ctx) {
  const { model, agents } = ctx;
  const entry = model.sendBack.find((b) => b.node === from);
  if (!entry) return null;
  const node = nodeOf(model, from);
  const a = labelOf(model, from, agents);
  const earlier = model.nodes.filter((n) => n.id !== from && reaches(model, n.id, from));
  const body = [];
  if (ctx.tab === "basics") {
    body.push(sentence("When", h("b", { text: a }), "says it isn't right, send the work back to",
      choose("Send back to", earlier.map((n) => [n.id, labelOf(model, n.id, agents)]), entry.to, (value) => ctx.change(() => { entry.to = value; })),
      "at most",
      choose("Times", [1, 2, 3, 4, 5, 6, 7, 8, 9].map((n) => [n, String(n)]), entry.times, (value) => ctx.change(() => { entry.times = Number(value); })),
      entry.times === 1 ? "time." : "times."));
    body.push(note("After the last try the work goes on, and the run says it was not accepted."));
  } else {
    body.push(note(node?.kind === "python"
      ? `${a} decides with "decision" in the JSON it prints: again sends the work back, with "reason".`
      : hasDecision(node) ? `${a} decides with its answer: accept or again. Again sends the work back, with what was wrong.`
        : `${a} decides with accept or again.`));
  }
  return card({ title: "Send back", kind: "A loop for fixing work" }, body,
    [h("button", { class: "btn sm ghost", type: "button", text: "Remove the send back", onclick: () => ctx.remove() })], ctx);
}

function pickCard(by, ctx) {
  const { model, agents } = ctx;
  const pick = model.picks.find((p) => p.by === by);
  if (!pick) return null;
  const a = labelOf(model, by, agents);
  const body = ctx.tab === "basics"
    ? [sentence(h("b", { text: a }), "picks one of:"), linkRows(pick.nodes.map((id) => [labelOf(model, id, agents), ""])),
      note("Draw another Pick one link to add a choice. Only the step it picks runs.")]
    : [note(`${a} names its pick in its answer. When it gives no clear pick, the first one runs and the run says so.`)];
  return card({ title: "Pick one", kind: `${a} chooses` }, body,
    [h("button", { class: "btn sm ghost", type: "button", text: "Remove the pick", onclick: () => ctx.remove() })], ctx);
}

function tasksCard(ctx) {
  const { model, agents } = ctx;
  const each = model.forEach;
  if (!each) return null;
  const owners = listOwners(model, each.nodes);
  const body = [];
  if (ctx.tab === "basics") {
    body.push(field("Who writes the list", choose("Who writes the list", (owners.length ? owners : [each.list]).map((id) => [id, labelOf(model, id, agents)]), each.list,
      (value) => ctx.change(() => { each.list = value; })), "Its answer becomes the list: one task per line, or a tasks field."));
    body.push(field("Runs once per task", linkRows(each.nodes.map((id) => [labelOf(model, id, agents), ""]))));
    body.push(note("Tasks run one at a time. The steps after the box get every task's answer."));
  } else {
    const most = h("input", { class: "input wf-num", type: "number", min: "1", max: "50", "aria-label": "Most tasks" });
    most.value = String(each.most ?? 10);
    most.addEventListener("change", () => ctx.change(() => { each.most = Math.max(1, Math.min(50, Number(most.value) || 10)); }));
    body.push(field("Stop after", sentence(most, "tasks"), "A longer list is cut, and the run says so."));
  }
  return card({ title: "For each task", kind: `${each.nodes.length} ${each.nodes.length === 1 ? "step runs" : "steps run"} once per task` }, body,
    [h("button", { class: "btn sm ghost", type: "button", text: "Remove the box", onclick: () => ctx.remove() })], ctx);
}

function flowCard(ctx) {
  const { model } = ctx;
  const body = [];
  if (ctx.tab === "basics") {
    body.push(field("Name", textBox("Workflow name", model.name, (v) => ctx.quiet(() => { model.name = v; ctx.renamed?.(v); }), { placeholder: "Name this workflow" })));
    body.push(field("What it is for", textBox("Description", model.description, (v) => ctx.quiet(() => { model.description = v; }), { area: true, rows: 2, placeholder: "One or two sentences" }),
      "It shows in the library."));
    body.push(field("Where its files go", h("p", { class: "wf-mono small", text: `Vault/Workflows/${model.name || "Name"}/<date time>/` }),
      "Each run gets its own folder. Every step can read and write there, and the answer is saved there."));
  } else {
    body.push(field("On or off", h("div", { class: "wf-chips" },
      chip("On", model.enabled !== false, () => ctx.change(() => { model.enabled = true; })),
      chip("Off", model.enabled === false, () => ctx.change(() => { model.enabled = false; }))), "A workflow that is off does not run."));
    if (model.id) body.push(field("Export", h("a", { class: "btn sm", href: `/api/workflows/${encodeURIComponent(model.id)}/export`, download: `${model.name}.workflow.json` }, icon("out", { size: 14 }), "Export to a file"),
      "With the agents it uses, without their folders."));
  }
  return card({ title: model.name || "Untitled workflow", kind: "Workflow settings" }, body, [], ctx);
}

/* ---------- Shell ---------- */

function card(head, body, foot, ctx) {
  const tab = (id, text) => h("button", {
    class: "ag-tab", type: "button", role: "tab", "aria-selected": String(ctx.tab === id), tabindex: ctx.tab === id ? "0" : "-1", text,
    onclick: () => ctx.setTab(id),
  });
  return h("aside", { class: "wf-card", "aria-label": head.title },
    h("div", { class: "wf-card-head" },
      h("div", { class: "wf-card-titles" }, h("h3", { class: "wf-card-title", text: head.title }), h("span", { class: "faint small", text: head.kind })),
      h("button", { class: "icon-btn", type: "button", "aria-label": "Close the card", title: "Close", onclick: () => ctx.close() }, icon("close", { size: 14 }))),
    h("div", { class: "ag-tabs wf-card-tabs", role: "tablist", "aria-label": "Card" }, tab("basics", "Basics"), tab("advanced", "Advanced")),
    h("div", { class: "wf-card-body" }, body.filter(Boolean)),
    foot.length ? h("div", { class: "wf-card-foot" }, foot) : null);
}

/** The card for what is selected, or null. */
export function cardFor(sel, ctx) {
  if (!sel) return null;
  if (sel.type === "node") {
    const node = nodeOf(ctx.model, sel.id);
    if (!node) return null;
    return node.kind === "python" ? pythonStepCard(node, ctx) : agentStepCard(node, ctx);
  }
  if (sel.type === "edge") {
    const edge = ctx.model.edges.find((e) => e.from === sel.from && e.to === sel.to);
    return edge ? edgeCard(edge, ctx) : null;
  }
  if (sel.type === "back") return backCard(sel.from, ctx);
  if (sel.type === "pick") return pickCard(sel.from, ctx);
  if (sel.type === "tasks") return tasksCard(ctx);
  if (sel.type === "flow") return flowCard(ctx);
  return null;
}
