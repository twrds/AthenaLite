/**
 * The workflow editor: a canvas, a floating tool bar and a card.
 *
 * Steps sit where you put them. Link them by drawing: from the dot on a
 * step's right edge, or with a tool (Then, Only when, Send back, Pick one);
 * draw a box round the steps that run once per task (For each task). A tool
 * goes back to Select after one use; double-click a tool to keep it, and Esc
 * always returns to Select. The card on the right shows what is selected, in
 * Basics and Advanced. Save sends `flowmodel.savePayload`, positions too.
 *
 * Run asks what to work on, saves first when needed, starts the run and opens
 * the run view, where the canvas shows each step's state.
 */

import { api } from "../api.js";
import { h, mount } from "../dom.js";
import { icon } from "../icons.js";
import { toast } from "../ui.js";
import { cardFor } from "./flowcard.js";
import { summaryCard, takeSummary } from "./flowfile.js";
import { LINK_TOOLS, createCanvas } from "./flowcanvas.js";
import {
  NODE_H, NODE_W, addStep, boxTasks, connect, duplicateStep, fromWorkflow, labelOf, nodeOf, problemsOf, removeEdge, removePick,
  removeSendBack, removeStep, removeTasks, restore, savePayload, snapshot,
} from "./flowmodel.js";

/** The tools, in the order the bar shows them. `key` is the shortcut. */
export const TOOLS = [
  { id: "select", icon: "cursor", name: "Select", key: "v", hint: "" },
  { id: "add", icon: "plus", name: "Add a step", key: "a", hint: "" },
  { id: "then", icon: "arrow", name: "Then", key: "l", hint: "Drag from one step to the step that comes next" },
  { id: "when", icon: "branch", name: "Only when", key: "i", hint: "Drag from a step to the step that runs only in one case" },
  { id: "back", icon: "sendback", name: "Send back", key: "b", hint: "Drag from the step that checks to the step that redoes the work" },
  { id: "pick", icon: "pick", name: "Pick one", key: "p", hint: "Drag from the step that chooses to each step it may pick" },
  { id: "each", icon: "repeat", name: "For each task", key: "t", hint: "Drag a box round the steps that run once for each task" },
];
const MAX_UNDO = 60;

export function workflowHash(id, what = "", runId = "") {
  return `#/agents/workflows/${encodeURIComponent(id)}${what ? `/${what}` : ""}${runId ? `/${encodeURIComponent(runId)}` : ""}`;
}

/** The editor for one workflow. `shared.agents` is the agent list, kept fresh by the page. */
export function editorScreen(flowId, shared) {
  const E = { flow: null, model: null, sel: null, tab: "basics", tool: "select", locked: false, dirty: false, saving: false,
    undo: [], redo: [], quietSnap: null, naming: "", pop: "", error: "" };
  const agents = () => shared.agents ?? [];
  const bar = h("header", { class: "bar wf-bar" });
  const tools = h("div", { class: "wf-tools", role: "toolbar", "aria-label": "Tools" });
  const hint = h("div", { class: "wf-hintline", role: "status", "aria-live": "polite" });
  const cardSlot = h("div", { class: "wf-card-slot" });
  const popSlot = h("div", { class: "wf-pop-slot" });
  const canvas = createCanvas({
    model: () => E.model,
    agents,
    tool: () => E.tool,
    sel: () => E.sel,
    select: (sel) => select(sel),
    problemOf: (id) => problems().find((p) => p.id === id) ?? null,
    snapshot: () => snapshot(E.model),
    onMoved: (before) => { E.undo.push(before); E.redo = []; E.dirty = true; paintBar(); },
    onLink: (kind, from, to) => link(kind, from, to),
    onBox: (ids) => box(ids),
    inset: () => (E.sel ? 384 : 0),
  });
  // What an import just made, shown once on top of the canvas (static/js/views/flowfile.js).
  const imported = takeSummary(flowId);
  const doneSlot = h("div", { class: "wfi-done-slot" });
  const stage = h("div", { class: "wf-stage" }, canvas.el, hint, tools, popSlot, cardSlot, doneSlot);
  const node = h("div", { class: "ag-screen wf-editor" }, bar, stage);

  const problems = () => (E.model ? problemsOf(E.model, agents()) : []);
  const name = (id) => labelOf(E.model, id, agents());
  const say = (text) => toast(text);

  /* ---------- Changes ---------- */

  function change(fn) {
    commit();
    E.undo.push(snapshot(E.model));
    if (E.undo.length > MAX_UNDO) E.undo.shift();
    E.redo = [];
    fn();
    E.dirty = true;
    paint();
  }

  function quiet(fn) {
    if (!E.quietSnap) E.quietSnap = snapshot(E.model);
    fn();
    E.dirty = true;
    canvas.paint();
    paintBar();
  }

  function commit() {
    if (!E.quietSnap) return;
    E.undo.push(E.quietSnap);
    E.quietSnap = null;
    E.redo = [];
  }

  function undo() {
    commit();
    const snap = E.undo.pop();
    if (!snap) return;
    E.redo.push(snapshot(E.model));
    restore(E.model, snap);
    if (E.sel?.type === "node" && !nodeOf(E.model, E.sel.id)) E.sel = null;
    E.dirty = true;
    paint();
  }

  function redo() {
    const snap = E.redo.pop();
    if (!snap) return;
    E.undo.push(snapshot(E.model));
    restore(E.model, snap);
    E.dirty = true;
    paint();
  }

  function select(sel) {
    commit();
    if (JSON.stringify(sel) !== JSON.stringify(E.sel)) { E.tab = "basics"; E.naming = ""; }
    E.sel = sel;
    paint();
  }

  /* ---------- Painting ---------- */

  function paint() {
    if (!E.model) {
      mount(bar, h("a", { class: "icon-btn", href: "#/agents/workflows", title: "Back to workflows", "aria-label": "Back to workflows" }, icon("back")),
        h("h1", { id: "view-title", text: "Workflow" }));
      mount(cardSlot);
      canvas.el.hidden = true;
      if (E.error) mount(popSlot, h("div", { class: "wf-fail" }, h("p", { class: "error", role: "alert", text: E.error })));
      return;
    }
    canvas.el.hidden = false;
    paintBar();
    paintTools();
    canvas.paint();
    paintCard();
  }

  function paintBar() {
    if (!E.model) return;
    const m = E.model;
    const found = problems();
    const title = h("input", { class: "wf-name", type: "text", id: "view-title", "aria-label": "Workflow name", placeholder: "Name this workflow", value: m.name, spellcheck: "false" });
    title.addEventListener("input", () => quiet(() => { m.name = title.value; }));
    title.addEventListener("change", commit);
    const saveBtn = h("button", { class: `btn sm${E.dirty ? " primary" : ""}`, type: "button", disabled: !E.dirty || E.saving ? true : null,
      text: E.saving ? "Saving..." : E.dirty ? "Save" : "Saved", title: "Save (Cmd or Ctrl S)", onclick: save });
    const fix = found.length ? h("div", { class: "menu-wrap" },
      h("button", { class: "btn sm ghost wf-fix", type: "button", "aria-haspopup": "dialog", "aria-expanded": String(E.pop === "fix"),
        onclick: (event) => { event.stopPropagation(); togglePop("fix"); } }, icon("alert", { size: 14 }), found.length === 1 ? "1 thing to fix" : `${found.length} things to fix`),
      E.pop === "fix" ? fixPop(found) : null) : null;
    const settingsOn = E.sel?.type === "flow";
    mount(bar,
      h("button", { class: "icon-btn", type: "button", title: "Back to the workflow", "aria-label": "Back to the workflow", onclick: leave }, icon("back")),
      title, saveBtn, h("span", { class: "sp" }), fix,
      h("button", { class: "icon-btn", type: "button", "aria-label": "Undo", title: "Undo (Cmd or Ctrl Z)", disabled: !E.undo.length && !E.quietSnap ? true : null, onclick: undo }, icon("undo")),
      h("button", { class: "icon-btn", type: "button", "aria-label": "Redo", title: "Redo (Shift Cmd or Ctrl Z)", disabled: !E.redo.length ? true : null, onclick: redo }, icon("redo")),
      h("button", { class: `btn sm${settingsOn ? " on" : ""}`, type: "button", "aria-pressed": String(settingsOn), onclick: () => select(settingsOn ? null : { type: "flow" }) },
        icon("settings", { size: 14 }), "Workflow settings"),
      h("div", { class: "menu-wrap" },
        h("button", { class: "btn sm primary", type: "button", "aria-haspopup": "dialog", "aria-expanded": String(E.pop === "run"), disabled: m.enabled === false ? true : null,
          title: m.enabled === false ? "Turn it on to run it" : null, onclick: (event) => { event.stopPropagation(); togglePop("run"); } }, icon("play", { size: 14 }), "Run"),
        E.pop === "run" ? runPop() : null));
  }

  function paintTools() {
    const groups = [["select"], ["add"], ["then", "when", "back", "pick"], ["each"]];
    const buttons = [];
    groups.forEach((group, i) => {
      if (i) buttons.push(h("span", { class: "wf-tool-gap", "aria-hidden": "true" }));
      for (const id of group) {
        const tool = TOOLS.find((t) => t.id === id);
        const on = E.tool === id;
        buttons.push(h("button", {
          class: `wf-tool${on ? " on" : ""}${on && E.locked ? " locked" : ""}`, type: "button", "aria-pressed": id === "add" ? null : String(on),
          "aria-haspopup": id === "add" ? "dialog" : null, "aria-label": `${tool.name} (${tool.key.toUpperCase()})`, title: `${tool.name} (${tool.key.toUpperCase()})`,
          dataset: { tool: id },
          onclick: (event) => { event.stopPropagation(); pickTool(id, false); },
          ondblclick: () => { if (LINK_TOOLS.includes(id) || id === "each") pickTool(id, true); },
        }, icon(tool.icon)));
      }
    });
    mount(tools, buttons);
    const tool = TOOLS.find((t) => t.id === E.tool);
    const pending = canvas.view.linkFrom ? `From ${name(canvas.view.linkFrom)}: now pick the step it goes to.` : "";
    const picked = E.tool === "each" && canvas.view.picked.size;
    hint.hidden = !tool?.hint;
    mount(hint, tool?.hint ? [
      h("span", { text: pending || tool.hint }),
      picked ? h("button", { class: "btn sm", type: "button", text: "Make the box", onclick: () => canvas.boxPicked() }) : null,
      h("span", { class: "faint", text: E.locked ? "Esc to stop" : "Once, then back to Select. Esc to stop." }),
    ] : []);
  }

  function pickTool(id, lock) {
    if (id === "add") { togglePop("add"); return; }
    E.tool = id;
    E.locked = lock && id !== "select";
    canvas.reset();
    paintTools();
    canvas.paint();
  }

  function doneWithTool() {
    canvas.reset();
    if (!E.locked) E.tool = "select";
  }

  function paintCard() {
    const ctx = {
      model: E.model, agents: agents(), tab: E.tab, naming: E.naming,
      change, quiet, commit, say,
      setTab: (tab) => { commit(); E.tab = tab; paintCard(); },
      close: () => select(null),
      remove: removeSelected,
      duplicate: (id) => { let copy = null; change(() => { copy = duplicateStep(E.model, id); }); if (copy) select({ type: "node", id: copy.id }); },
      startNaming: (n) => { E.naming = n.id; paintCard(); },
      stopNaming: () => { E.naming = ""; paintCard(); },
      newAgent: (n, agentName) => newAgent(n, agentName),
      renamed: (value) => { const input = bar.querySelector(".wf-name"); if (input && input.value !== value) input.value = value; },
    };
    const card = cardFor(E.sel, ctx);
    mount(cardSlot, card);
    stage.classList.toggle("has-card", Boolean(card));
  }

  /* ---------- Popovers ---------- */

  function togglePop(name) {
    E.pop = E.pop === name ? "" : name;
    paintBar();
    paintPop();
  }

  function paintPop() {
    mount(popSlot, E.pop === "add" ? addPop() : null);
  }

  function center() {
    const v = canvas.view;
    const n = E.model.nodes.length;
    const w = canvas.el.clientWidth || 900, hgt = canvas.el.clientHeight || 600;
    return {
      x: (w / 2 - (E.sel ? 180 : 0) - v.pan.x) / v.zoom - NODE_W / 2 + (n % 4) * 28,
      y: (hgt / 2 - 40 - v.pan.y) / v.zoom - NODE_H / 2 + (n % 4) * 28,
    };
  }

  function addPop() {
    const find = h("input", { class: "input", type: "search", placeholder: "Find an agent", "aria-label": "Find an agent", autocomplete: "off" });
    const list = h("div", { class: "wf-pop-list", role: "menu", "aria-label": "Add a step" });
    const add = (opts) => {
      E.pop = "";
      paintPop();
      let made = null;
      change(() => { made = addStep(E.model, { ...opts, at: center() }); });
      E.tool = "select";
      select({ type: "node", id: made.id });
      if (opts.naming) { E.naming = made.id; paintCard(); }
    };
    const item = (title, line, onclick, mark) => h("button", { class: "menu-item wf-pop-item", type: "button", role: "menuitem", onclick },
      h("span", { class: `wf-ava${mark === "Py" ? " py" : ""}`, "aria-hidden": "true" }, mark === "+" ? icon("plus", { size: 13 }) : h("span", { text: mark })),
      h("span", { class: "ag-new-text" }, h("span", { class: "ag-new-name", text: title }), line ? h("span", { class: "faint small", text: line }) : null));
    const fill = () => {
      const q = find.value.trim().toLowerCase();
      const shown = agents().filter((a) => a.enabled !== false && (!q || `${a.name} ${a.description}`.toLowerCase().includes(q)));
      mount(list,
        h("div", { class: "menu-label", text: shown.length ? "Your agents" : q ? "No agent by that name" : "No agents yet" }),
        shown.slice(0, 40).map((a) => item(a.name, a.description, () => add({ agentId: a.id }), a.name.slice(0, 1).toUpperCase())),
        item("New agent", "Name it now, set it up later", () => add({ naming: true }), "+"),
        h("div", { class: "menu-group" }, item("Python step", "Code in a contained folder, no agent", () => add({ kind: "python" }), "Py")));
    };
    find.addEventListener("input", fill);
    find.addEventListener("keydown", (event) => {
      if (event.key === "Enter") list.querySelector(".wf-pop-item")?.click();
      if (event.key === "Escape") togglePop("");
    });
    fill();
    setTimeout(() => find.focus(), 0);
    return h("div", { class: "menu wf-pop wf-pop-add", role: "dialog", "aria-label": "Add a step", onclick: (event) => event.stopPropagation() }, find, list);
  }

  function fixPop(found) {
    return h("div", { class: "menu right wf-pop-fix", role: "dialog", "aria-label": "Things to fix", onclick: (event) => event.stopPropagation() },
      found.map((p) => h("button", { class: "menu-item", type: "button", onclick: () => {
        E.pop = "";
        if (p.edge) select({ type: "edge", from: p.edge[0], to: p.edge[1] });
        else if (p.id) select({ type: "node", id: p.id });
        else paintBar();
      } }, icon("alert", { size: 14 }), h("span", { text: p.text }))));
  }

  function runPop() {
    const area = h("textarea", { class: "input ag-task", rows: "3", placeholder: "The request for this run", "aria-label": "What should it work on?" });
    const start = h("button", { class: "btn sm primary", type: "button", text: "Start", disabled: true, onclick: () => startRun(area.value) });
    area.addEventListener("input", () => { start.disabled = !area.value.trim(); });
    area.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && area.value.trim()) { event.preventDefault(); startRun(area.value); }
      if (event.key === "Escape") togglePop("");
    });
    setTimeout(() => area.focus(), 0);
    return h("div", { class: "menu right ag-pop", role: "dialog", "aria-label": "What should it work on?", onclick: (event) => event.stopPropagation() },
      h("label", { class: "ag-pop-title", text: "What should it work on?" }),
      area,
      h("p", { class: "ag-hint", text: E.dirty ? "It saves first. The steps light up as they work." : "The steps light up as they work." }),
      h("div", { class: "acts" }, h("button", { class: "btn sm ghost", type: "button", text: "Cancel", onclick: () => togglePop("") }), start));
  }

  /* ---------- Doing ---------- */

  function link(kind, from, to) {
    let result = null;
    change(() => { result = connect(E.model, kind, from, to); });
    doneWithTool();
    if (!result || result.made === "nothing") { paint(); return; }
    const a = name(from), b = name(to);
    if (result.turned === "backward") say(`${b} comes before ${a}, so this became a send back.`);
    else if (result.turned === "forward") say(`Send back goes to an earlier step. ${b} comes after ${a}, so this became a link.`);
    if (result.addedDecision) say(`${a} now answers accept or again, so it can send the work back.`);
    E.sel = result.made === "edge" ? { type: "edge", from, to } : result.made === "pick" ? { type: "pick", from } : { type: "back", from };
    E.tab = "basics";
    paint();
  }

  function box(ids) {
    let made = null;
    change(() => { made = boxTasks(E.model, ids); });
    doneWithTool();
    if (made.problem) {
      say(made.problem);
      E.undo.pop();
    } else {
      E.sel = { type: "tasks" };
      say(made.nodes.length === 1 ? `This step runs once for each task on ${name(made.owner)}'s list.` : `These ${made.nodes.length} steps run once for each task on ${name(made.owner)}'s list.`);
    }
    paint();
  }

  function removeSelected() {
    const s = E.sel;
    if (!s || s.type === "flow") return;
    change(() => {
      if (s.type === "node") removeStep(E.model, s.id);
      else if (s.type === "edge") removeEdge(E.model, s.from, s.to);
      else if (s.type === "back") removeSendBack(E.model, s.from);
      else if (s.type === "pick") removePick(E.model, s.from);
      else if (s.type === "tasks") removeTasks(E.model);
    });
    E.sel = null;
    paint();
  }

  async function newAgent(n, agentName) {
    try {
      const { agent } = await api.post("/api/agents", { name: agentName });
      shared.agents = [...agents().filter((a) => a.id !== agent.id), agent];
      E.naming = "";
      change(() => { n.agentId = agent.id; });
      say(`${agent.name} is made. Give it instructions in its editor when you like.`);
    } catch (error) {
      toast(error.message);
    }
  }

  async function save() {
    commit();
    const m = E.model;
    if (!m.name.trim()) {
      toast("Give the workflow a name first.");
      bar.querySelector(".wf-name")?.focus();
      return false;
    }
    E.saving = true;
    paintBar();
    try {
      const { workflow } = await api.patch(`/api/workflows/${encodeURIComponent(flowId)}`, savePayload(m));
      E.flow = workflow;
      E.dirty = false;
      shared.changed?.();
      toast("Saved.");
      return true;
    } catch (error) {
      toast(error.message);
      return false;
    } finally {
      E.saving = false;
      paintBar();
    }
  }

  async function startRun(text) {
    const request = String(text || "").trim();
    if (!request) return;
    const found = problems();
    if (found.length) {
      E.pop = "";
      toast(`One thing to fix first: ${found[0].text}`);
      if (found[0].id) select({ type: "node", id: found[0].id }); else paint();
      return;
    }
    if (E.dirty && !(await save())) return;
    try {
      const { run } = await api.post(`/api/workflows/${encodeURIComponent(flowId)}/run`, { request });
      E.pop = "";
      location.hash = workflowHash(flowId, "run", run.id);
    } catch (error) {
      toast(error.message);
    }
  }

  function leave() {
    commit();
    if (E.dirty && !window.confirm("Leave without saving your changes?")) return;
    E.dirty = false;
    location.hash = workflowHash(flowId);
  }

  /* ---------- Keys ---------- */

  const onKey = (event) => {
    if (!node.isConnected || !E.model) return;
    const typing = event.target.closest?.("input, textarea, select, [contenteditable='true']");
    const mod = event.metaKey || event.ctrlKey;
    const key = event.key.toLowerCase();
    if (mod && key === "s") { event.preventDefault(); save(); return; }
    if (typing) return;
    if (mod && key === "z") { event.preventDefault(); if (event.shiftKey) redo(); else undo(); return; }
    if (mod) return;
    if (event.key === "Escape") {
      if (E.pop) { togglePop(""); return; }
      if (E.tool !== "select") { E.locked = false; pickTool("select", false); return; }
      if (E.sel) select(null);
      return;
    }
    if ((event.key === "Backspace" || event.key === "Delete") && E.sel && E.sel.type !== "flow") {
      event.preventDefault();
      removeSelected();
      return;
    }
    const tool = TOOLS.find((t) => t.key === key);
    if (tool) { event.preventDefault(); pickTool(tool.id, false); }
  };
  document.addEventListener("keydown", onKey);
  const onDocClick = (event) => {
    if (E.pop && !event.target.closest?.(".menu-wrap, .wf-pop, .wf-tools")) togglePop("");
  };
  document.addEventListener("click", onDocClick);
  // Keep the hint line in step with a pending link or box.
  canvas.el.addEventListener("pointerup", () => setTimeout(paintTools, 0));
  canvas.el.addEventListener("keyup", () => paintTools());

  (async () => {
    try {
      if (!shared.agents) shared.agents = (await api.get("/api/agents")).agents ?? [];
      const { workflow } = await api.get(`/api/workflows/${encodeURIComponent(flowId)}`);
      E.flow = workflow;
      E.model = fromWorkflow(workflow);
      if (imported) mount(doneSlot, summaryCard(imported, workflow.name, () => mount(doneSlot)));
    } catch (error) {
      E.error = error.message;
    }
    paint();
    requestAnimationFrame(() => { if (E.model?.nodes.length && canvas.el.clientWidth) canvas.fit(); });
  })();
  paint();

  return {
    el: node,
    /** The editor keeps its own copy while open: live updates only refresh the agent list. */
    refresh: async () => {
      try {
        shared.agents = (await api.get("/api/agents")).agents ?? shared.agents;
        if (E.model) { canvas.paint(); paintBar(); }
      } catch { /* keep what is shown */ }
    },
    dispose: () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("click", onDocClick);
    },
    state: E,
  };
}
