/**
 * Workflows: the library side, the editor (flowedit.js) and a run.
 *
 * Routes, inside the Agents page: #/agents/workflows (the library, first
 * workflow selected), #/agents/workflows/<id>, #/agents/workflows/<id>/edit,
 * #/agents/workflows/<id>/run/<runId>. The sidebar's switch goes back to the
 * agents. Needs you is the same list as on the agents side.
 *
 * A run is drawn on the canvas, read-only, with each step's state; the card
 * on the right is the selected step: what it answered, its Python output, or
 * its agent run, live, with the agents' own run view (agents.js runThread).
 * The `agents` live topic tells the page when to look again.
 */

import { api } from "../api.js";
import { fullDateTime, h, mount } from "../dom.js";
import { icon } from "../icons.js";
import { renderMarkdown } from "../markdown.js";
import { errorLine, toast } from "../ui.js";
import { kindSwitch, runThread, statusChip, took, whenShort } from "./agents.js";
import { STEP_WORDS, createCanvas } from "./flowcanvas.js";
import { editorScreen, workflowHash } from "./flowedit.js";
import { fromWorkflow, labelOf, layers, whenWords } from "./flowmodel.js";
import { vaultHash } from "./vault.js";

const LIVE = new Set(["working", "needs_you"]);

/** "1 working now. 1 needs you." */
export function workflowLine(flows, needs) {
  const working = flows.filter((f) => f.running).length;
  const waiting = needs.filter((n) => n.kind === "ok").length;
  const now = working ? `${working} working now.` : "Nothing working right now.";
  return waiting ? `${now} ${waiting} ${waiting === 1 ? "needs" : "need"} you.` : now;
}

const orWords = (words) => (words.length < 2 ? words.join("") : `${words.slice(0, -1).join(", ")} or ${words.at(-1)}`);
const andWords = (words) => (words.length < 2 ? words.join("") : `${words.slice(0, -1).join(", ")} and ${words.at(-1)}`);
const times = (n) => `${n} ${n === 1 ? "time" : "times"}`;

/** The sentences under the steps picture: conditions, send backs, picks, the task list. */
export function stepSentences(flow, agents = []) {
  const model = fromWorkflow(flow);
  const name = (id) => labelOf(model, id, agents);
  const out = [];
  for (const e of model.edges) {
    const picked = model.picks.some((p) => p.by === e.from && p.nodes.includes(e.to));
    if (e.when && !picked) out.push(`${name(e.to)} runs only ${whenWords(e) === "otherwise" ? `when no other link from ${name(e.from)} applies` : `${whenWords(e)} (from ${name(e.from)})`}.`);
  }
  for (const b of model.sendBack) out.push(`${name(b.node)} can send work back to ${name(b.to)} up to ${times(b.times)}.`);
  for (const p of model.picks) out.push(`${name(p.by)} picks one of ${orWords(p.nodes.map(name))}.`);
  if (model.forEach) {
    out.push(`For each task on ${name(model.forEach.list)}'s list, ${andWords(model.forEach.nodes.map(name))} run once. Up to ${model.forEach.most} tasks.`);
  }
  return out;
}

/** A small read-only picture of the steps, stage by stage. */
export function stepsPicture(flow, agents = []) {
  const model = fromWorkflow(flow);
  const stages = layers(model);
  if (!stages.length) return h("p", { class: "faint small", text: "No steps yet. Edit it to add the first one." });
  const chip = (id) => {
    const node = model.nodes.find((n) => n.id === id);
    const python = node?.kind === "python";
    const label = labelOf(model, id, agents);
    return h("span", { class: `wf-pic-step${python ? " py" : ""}`, dataset: { node: id } },
      h("span", { class: `wf-ava${python ? " py" : ""}`, "aria-hidden": "true" }, h("span", { text: python ? "Py" : label.slice(0, 1).toUpperCase() })),
      h("span", { text: label }));
  };
  const picture = h("ol", { class: "wf-pic", "aria-label": "Steps in order" });
  stages.forEach((ids, i) => {
    picture.append(h("li", { class: `wf-pic-stage${ids.length > 1 ? " many" : ""}` },
      i ? h("span", { class: "wf-pic-arrow", "aria-hidden": "true" }, icon("chevron", { size: 14 })) : null,
      h("span", { class: "wf-pic-col" }, ids.map(chip))));
  });
  const words = stepSentences(flow, agents);
  return h("div", { class: "card wf-pic-box" }, picture,
    words.length ? h("ul", { class: "wf-pic-words" }, words.map((text) => h("li", null, icon("repeat", { size: 13 }), h("span", { text })))) : null);
}

/** "3 steps: Read, Write, Check" */
export function stepsWords(steps = []) {
  return steps.length ? `${steps.length} ${steps.length === 1 ? "step" : "steps"}: ${steps.join(", ")}` : "Add the steps yourself";
}

/**
 * The template gallery: a Blank card first, then each template. A template
 * whose needs are not set up is dimmed, says what to set up, and cannot be used.
 */
export function templateGallery(templates, { onBlank, onUse, label = "Templates" }) {
  const card = ({ slug, name, line, steps, needs, ready, why, use }) => h("li", {
    class: `wf-tpl${ready ? "" : " off"}`, dataset: { slug }, title: ready ? null : why,
  },
  h("h3", { class: "wf-tpl-name", text: name }),
  h("p", { class: "wf-tpl-line", text: line }),
  h("p", { class: "wf-tpl-steps", text: steps }),
  h("p", { class: "wf-tpl-needs", text: needs }),
  ready ? null : h("p", { class: "wf-tpl-why", text: why }),
  h("div", { class: "wf-tpl-foot" },
    h("button", { class: `btn sm${slug === "blank" ? " primary" : ""}`, type: "button", text: "Use", "aria-label": `Use ${name}`,
      disabled: ready ? null : true, title: ready ? null : why,
      onclick: async (event) => { const button = event.currentTarget; button.disabled = true; try { await use(); } finally { button.disabled = false; } } })));
  return h("ul", { class: "wf-gallery", "aria-label": label },
    card({ slug: "blank", name: "Blank", line: "Start from an empty canvas.", steps: stepsWords([]), needs: "Needs nothing", ready: true, why: "", use: onBlank }),
    templates.map((t) => card({
      slug: t.slug, name: t.name, line: t.description, steps: stepsWords(t.steps ?? []),
      needs: t.needs?.length ? `Needs ${andWords(t.needs.map((n) => n.label))}` : "Needs nothing",
      ready: t.ready, why: t.setup, use: () => onUse(t.slug),
    })));
}

/** One route inside the workflows side. */
export function workflowScreen(parts, shared) {
  const [id = "", what = "", runId = ""] = parts;
  if (id && what === "edit") return editorScreen(id, shared);
  if (id && what === "run" && runId) return runScreen(id, runId, shared);
  return libraryScreen(id, shared);
}

async function loadAgents(shared) {
  try {
    shared.agents = (await api.get("/api/agents")).agents ?? [];
  } catch {
    shared.agents = shared.agents ?? [];
  }
}

/* ---------- Library ---------- */

function libraryScreen(selectedId, shared) {
  const data = { workflows: [], needs: [], examples: [], loaded: false, error: "" };
  const runsOf = new Map();
  const ui = { search: "", pop: "", request: "", busy: false, copySearch: "", gallery: false };
  const lede = h("span", { class: "faint small ag-lede" });
  const searchInput = h("input", { class: "input ag-search", type: "search", placeholder: "Search workflows", "aria-label": "Search workflows", autocomplete: "off", spellcheck: "false" });
  const newBtn = h("button", { class: "icon-btn", type: "button", title: "New workflow", "aria-label": "New workflow", "aria-haspopup": "menu" }, icon("plus"));
  const newMenu = h("div", { class: "menu ag-new", hidden: true, role: "menu", "aria-label": "New workflow" });
  const fileInput = h("input", { type: "file", accept: ".json,application/json", hidden: true, "aria-label": "Workflow file" });
  const list = h("nav", { class: "ag-list", "aria-label": "Workflows" });
  const main = h("div", { class: "page ag-main" });
  const node = h("div", { class: "ag-screen" },
    h("header", { class: "bar" }, h("h1", { id: "view-title", text: "Workflows" }), lede, h("span", { class: "sp" })),
    h("div", { class: "ag-lib" },
      h("aside", { class: "ag-side" },
        kindSwitch("workflows"),
        h("div", { class: "ag-side-head" }, searchInput, h("div", { class: "menu-wrap" }, newBtn, newMenu), fileInput),
        list),
      main));
  const selected = () => data.workflows.find((f) => f.id === selectedId) ?? null;
  const agents = () => shared.agents ?? [];

  async function load() {
    try {
      Object.assign(data, await api.get("/api/workflows"), { loaded: true, error: "" });
    } catch (error) {
      data.error = error.message;
      data.loaded = true;
    }
    if (!selectedId && data.workflows.length) {
      selectedId = data.workflows[0].id;
      history.replaceState(null, "", workflowHash(selectedId));
    }
  }

  async function loadRuns() {
    if (!selectedId) return;
    try {
      const { runs } = await api.get(`/api/workflows/${encodeURIComponent(selectedId)}`);
      runsOf.set(selectedId, runs);
    } catch { /* the list stays as it was */ }
  }

  function paint() {
    lede.textContent = data.loaded && !data.error ? workflowLine(data.workflows, data.needs) : "";
    paintList();
    paintMain();
  }

  function paintList() {
    if (!data.loaded) { mount(list, h("p", { class: "faint small ag-none", text: "Loading..." })); return; }
    const q = ui.search.trim().toLowerCase();
    const shown = data.workflows.filter((f) => !q || `${f.name} ${f.description}`.toLowerCase().includes(q));
    if (!data.workflows.length) { mount(list, h("p", { class: "faint small ag-none", text: "No workflows yet." })); return; }
    if (!shown.length) { mount(list, h("p", { class: "faint small ag-none", text: "Nothing matches that search." })); return; }
    mount(list, shown.map((f) => h("a", {
      class: `ag-item${f.id === selectedId ? " on" : ""}${f.enabled ? "" : " off"}`, href: workflowHash(f.id),
      "aria-current": f.id === selectedId ? "page" : null, dataset: { id: f.id },
    },
    h("span", { class: "ag-item-text" }, h("span", { class: "ag-item-name", text: f.name }), h("span", { class: "ag-item-line", text: f.description || stepCount(f) })),
    f.starred ? h("span", { class: "ag-star", role: "img", "aria-label": "Starred" }, icon("star", { size: 13 })) : null,
    f.proposed ? h("span", { class: "chip", text: "Proposed by Claude" }) : f.enabled ? null : h("span", { class: "chip", text: "Off" }),
    f.running ? h("span", { class: "dot", role: "img", "aria-label": "Running now" }) : null)));
  }

  function stepCount(f) {
    const n = f.graph?.nodes?.length ?? 0;
    return n ? `${n} ${n === 1 ? "step" : "steps"}` : "No steps yet";
  }

  function paintMain() {
    if (data.error) { mount(main, h("div", { class: "ag-wrap" }, errorLine(data.error))); return; }
    if (!data.loaded) { mount(main, h("p", { class: "faint small", text: "Loading..." })); return; }
    const flow = selected();
    const wide = ui.gallery || !data.workflows.length;
    // Needs you lives on Home (#/agents).
    mount(main, h("div", { class: `ag-wrap${wide ? " wf-wide" : ""}` },
      ui.gallery && data.workflows.length ? galleryMain() : flow ? detail(flow) : emptyMain()));
  }

  const gallery = (label) => templateGallery(data.examples, { onBlank: () => create({}), onUse: (slug) => create({ example: slug }), label });

  function emptyMain() {
    if (data.workflows.length) return h("div", { class: "empty fade" }, h("p", { text: "Pick a workflow on the left to see it here." }));
    return h("div", { class: "wf-start fade" },
      h("h2", { class: "title", text: "No workflows yet" }),
      h("p", { class: "lede", text: "A workflow hands a task from one step to the next: your agents, and Python. Start blank or from a template." }),
      gallery("Start a workflow"));
  }

  function galleryMain() {
    return h("section", { class: "wf-start fade", "aria-labelledby": "wf-gallery-h" },
      h("div", { class: "wf-start-head" },
        h("div", null,
          h("h2", { class: "title", id: "wf-gallery-h", text: "Start from a template" }),
          h("p", { class: "lede", text: "Each template makes the agents it needs. Change any step after." })),
        h("button", { class: "icon-btn", type: "button", title: "Close", "aria-label": "Close the templates", onclick: () => { ui.gallery = false; paintMain(); } }, icon("close"))),
      gallery("Templates"));
  }

  function detail(flow) {
    const runs = runsOf.get(flow.id);
    const canRun = flow.enabled && !flow.problems.length;
    const runWrap = h("div", { class: "menu-wrap" },
      h("button", {
        class: "btn", type: "button", disabled: canRun ? null : true, title: !flow.enabled ? "Turn it on to run it" : flow.problems.length ? "Fix it first" : null,
        "aria-haspopup": "dialog", "aria-expanded": String(ui.pop === "run"), onclick: (event) => { event.stopPropagation(); togglePop("run"); },
      }, icon("play"), "Run"),
      ui.pop === "run" ? runPop(flow) : null);
    const moreWrap = h("div", { class: "menu-wrap" },
      h("button", { class: "icon-btn", type: "button", title: "More", "aria-label": `More for ${flow.name}`, "aria-haspopup": "menu",
        "aria-expanded": String(ui.pop === "more"), onclick: (event) => { event.stopPropagation(); togglePop("more"); } }, icon("more")),
      ui.pop === "more" ? moreMenu(flow) : null);
    return h("article", { class: "ag-detail fade", "aria-labelledby": "wf-name" },
      h("div", { class: "ag-head" },
        h("div", { class: "ag-head-text" },
          h("h2", { class: "title", id: "wf-name" }, h("span", { text: flow.name }),
            flow.proposed ? h("span", { class: "chip", text: "Proposed by Claude" }) : flow.enabled ? null : h("span", { class: "chip", text: "Off" })),
          flow.description ? h("p", { class: "lede", text: flow.description }) : null),
        h("div", { class: "ag-acts" }, runWrap,
          h("a", { class: "btn primary", href: workflowHash(flow.id, "edit") }, icon("pen"), "Edit"),
          moreWrap)),
      h("section", { class: "ag-sect", "aria-labelledby": "wf-steps-h" },
        h("h3", { id: "wf-steps-h", text: "Steps" }),
        stepsPicture(flow, agents()),
        flow.problems.length && flow.graph.nodes.length ? h("div", { class: "wf-problems" },
          h("p", { class: "wf-note warn", text: flow.problems.length === 1 ? "1 thing to fix before it can run:" : `${flow.problems.length} things to fix before it can run:` }),
          h("ul", null, flow.problems.slice(0, 5).map((p) => h("li", { text: p.text })))) : null),
      h("section", { class: "ag-sect", "aria-labelledby": "wf-runs-h" },
        h("h3", { id: "wf-runs-h", text: "Recent runs" }),
        runs === undefined ? h("p", { class: "faint small", text: "Loading runs..." })
          : runs.length ? h("div", { class: "card ag-runs" }, runs.slice(0, 10).map((run) => runRow(flow, run)))
            : h("p", { class: "faint small", text: `${flow.name} has not run yet.` })));
  }

  function runRow(flow, run) {
    const facts = [whenShort(run.createdAt), run.endedAt && run.createdAt ? took(run.endedAt - run.createdAt) : ""].filter(Boolean).join(" · ");
    const answer = run.result?.answer;
    return h("div", { class: "ag-run", dataset: { run: run.id } },
      statusChip(run.status),
      h("a", { class: "ag-run-task", href: workflowHash(flow.id, "run", run.id), text: run.request.split("\n")[0], title: run.request }),
      h("span", { class: "faint small ag-run-when", text: facts, title: run.createdAt ? fullDateTime(run.createdAt) : null }),
      answer ? h("a", { class: "btn sm ghost", href: vaultHash(answer.rel), text: "Open the answer" }) : null);
  }

  function runPop(flow) {
    const area = h("textarea", { class: "input ag-task", rows: "3", placeholder: "The request for this run", "aria-label": "What should it work on?" });
    area.value = ui.request;
    const start = h("button", { class: "btn sm primary", type: "button", text: "Start", disabled: ui.request.trim() ? null : true, onclick: () => startRun(flow, area.value) });
    area.addEventListener("input", () => { ui.request = area.value; start.disabled = !area.value.trim() || ui.busy; });
    area.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && area.value.trim()) { event.preventDefault(); startRun(flow, area.value); }
      if (event.key === "Escape") togglePop("");
    });
    setTimeout(() => area.focus(), 0);
    return h("div", { class: "menu right ag-pop", role: "dialog", "aria-label": "What should it work on?", onclick: (event) => event.stopPropagation() },
      h("label", { class: "ag-pop-title", text: "What should it work on?" }),
      area,
      h("div", { class: "acts" }, h("button", { class: "btn sm ghost", type: "button", text: "Cancel", onclick: () => togglePop("") }), start));
  }

  function moreMenu(flow) {
    const item = (text, iconName, onclick, extra = "") => h("button", { class: `menu-item${extra}`, type: "button", role: "menuitem",
      onclick: () => { togglePop(""); onclick(); } }, icon(iconName, { size: 14 }), text);
    return h("div", { class: "menu right", role: "menu", "aria-label": `More for ${flow.name}`, onclick: (event) => event.stopPropagation() },
      item(flow.starred ? "Remove star" : "Star", "star", () => patch(flow, { starred: !flow.starred })),
      item("Duplicate", "copy", () => duplicate(flow, false)),
      item(flow.enabled ? "Turn off" : "Turn on", "dash", () => patch(flow, { enabled: !flow.enabled })),
      h("a", { class: "menu-item", role: "menuitem", href: `/api/workflows/${encodeURIComponent(flow.id)}/export`, download: `${flow.name}.workflow.json`,
        onclick: () => togglePop("") }, icon("out", { size: 14 }), "Export"),
      item("Delete", "trash", () => remove(flow), " danger"));
  }

  function togglePop(name) {
    ui.pop = ui.pop === name ? "" : name;
    paintMain();
  }

  async function startRun(flow, text) {
    const request = String(text || "").trim();
    if (!request || ui.busy) return;
    ui.busy = true;
    try {
      const { run } = await api.post(`/api/workflows/${encodeURIComponent(flow.id)}/run`, { request });
      ui.pop = "";
      ui.request = "";
      location.hash = workflowHash(flow.id, "run", run.id);
    } catch (error) {
      toast(error.message);
    } finally {
      ui.busy = false;
    }
  }

  async function patch(flow, fields) {
    try {
      await api.patch(`/api/workflows/${encodeURIComponent(flow.id)}`, fields);
      await refresh();
    } catch (error) {
      toast(error.message);
    }
  }

  async function duplicate(flow, edit) {
    try {
      const { workflow } = await api.post(`/api/workflows/${encodeURIComponent(flow.id)}/duplicate`, {});
      location.hash = workflowHash(workflow.id, edit ? "edit" : "");
    } catch (error) {
      toast(error.message);
    }
  }

  async function remove(flow) {
    if (!window.confirm(`Delete ${flow.name}? Its runs go too. What its runs made stays in the Vault.`)) return;
    try {
      await api.del(`/api/workflows/${encodeURIComponent(flow.id)}`);
      selectedId = "";
      location.hash = "#/agents/workflows";
    } catch (error) {
      toast(error.message);
    }
  }

  async function create(body) {
    try {
      const { workflow } = await api.post("/api/workflows", body);
      location.hash = workflowHash(workflow.id, "edit");
    } catch (error) {
      toast(error.message);
    }
  }

  function openNew(view = "new") {
    if (!newMenu.hidden && view === "new") { newMenu.hidden = true; return; }
    const option = (name, line, onclick, ready = true, noteText = "") => h("button", {
      class: "menu-item ag-new-item", type: "button", role: "menuitem", "aria-disabled": ready ? null : "true",
      onclick: (event) => { event.stopPropagation(); if (!ready) return; onclick(); },
    }, h("span", { class: "ag-new-text" }, h("span", { class: "ag-new-name", text: name }), h("span", { class: "faint small", text: ready ? line : noteText })));
    if (view === "copy") {
      const find = h("input", { class: "input", type: "search", placeholder: "Search workflows", "aria-label": "Search workflows to copy" });
      find.value = ui.copySearch;
      const holder = h("div");
      const fill = () => {
        const q = ui.copySearch.trim().toLowerCase();
        const shown = data.workflows.filter((f) => !q || f.name.toLowerCase().includes(q));
        mount(holder, shown.length ? shown.map((f) => option(f.name, stepCount(f), () => { newMenu.hidden = true; duplicate(f, true); }))
          : h("p", { class: "menu-note", text: "Nothing matches that." }));
      };
      find.addEventListener("input", () => { ui.copySearch = find.value; fill(); });
      find.addEventListener("click", (event) => event.stopPropagation());
      fill();
      mount(newMenu, h("div", { class: "menu-label", text: "Copy which workflow?" }), find, holder);
      setTimeout(() => find.focus(), 0);
      newMenu.hidden = false;
      return;
    }
    mount(newMenu,
      option("Blank", "Add the steps yourself.", () => { newMenu.hidden = true; create({}); }),
      data.examples.length ? option("From a template", "Start from a ready-made workflow.", () => { newMenu.hidden = true; openGallery(); }) : null,
      h("div", { class: "menu-group" },
        data.workflows.length ? option("Copy an existing workflow", "Start from one you have.", () => openNew("copy")) : null,
        option("Import from a file", "A workflow exported from Athena Lite.", () => { newMenu.hidden = true; fileInput.click(); })));
    newMenu.hidden = false;
  }

  function openGallery() {
    ui.pop = "";
    ui.gallery = true;
    paintMain();
    main.querySelector(".wf-gallery button:not([disabled])")?.focus();
  }

  fileInput.addEventListener("change", async () => {
    const file = fileInput.files?.[0];
    fileInput.value = "";
    if (!file) return;
    let workflow;
    try {
      workflow = JSON.parse(await file.text());
    } catch {
      toast("That file is not an Athena Lite workflow.");
      return;
    }
    try {
      const { workflow: made } = await api.post("/api/workflows/import", { workflow });
      location.hash = workflowHash(made.id);
      toast(`Imported ${made.name}.`);
    } catch (error) {
      toast(error.message);
    }
  });
  newBtn.addEventListener("click", (event) => { event.stopPropagation(); openNew(); });
  searchInput.addEventListener("input", () => { ui.search = searchInput.value; paintList(); });
  const onDocClick = (event) => {
    if (!event.target.closest?.(".menu-wrap")) {
      newMenu.hidden = true;
      if (ui.pop) togglePop("");
    }
  };
  document.addEventListener("click", onDocClick);

  async function refresh() {
    await Promise.all([load(), loadAgents(shared)]);
    await loadRuns();
    if (!ui.pop) paint();
    else { lede.textContent = workflowLine(data.workflows, data.needs); paintList(); }
  }

  paint();
  refresh();
  return { el: node, refresh, dispose: () => document.removeEventListener("click", onDocClick) };
}

/* ---------- A run ---------- */

function runScreen(flowId, runId, shared) {
  const st = { run: null, stepRuns: [], live: false, sel: null, error: "", picked: false };
  const title = h("h1", { id: "view-title", text: "Run" });
  const chipHolder = h("span");
  const actions = h("span", { class: "ag-acts" });
  const head = h("div", { class: "wf-run-head" });
  const cardSlot = h("div", { class: "wf-card-slot" });
  let model = null;
  let thread = null;
  let threadFor = "";
  const canvas = createCanvas({
    model: () => model,
    agents: () => shared.agents ?? [],
    readOnly: true,
    sel: () => st.sel,
    select: (sel) => { st.sel = sel?.type === "node" ? sel : null; st.picked = true; paint(); },
    status: (id) => st.run?.steps?.[id] ?? null,
    inset: () => 456,
  });
  const stage = h("div", { class: "wf-stage has-card" }, canvas.el, cardSlot);
  const node = h("div", { class: "ag-screen wf-runview" },
    h("header", { class: "bar" },
      h("a", { class: "icon-btn", href: workflowHash(flowId), title: "Back to the workflow", "aria-label": "Back to the workflow" }, icon("back")),
      title, chipHolder, h("span", { class: "sp" }), actions),
    head, stage);

  function paint() {
    const run = st.run;
    if (!run) {
      mount(head, st.error ? errorLine(st.error) : h("p", { class: "faint small", text: "Loading..." }));
      return;
    }
    title.textContent = run.workflowName;
    mount(chipHolder, statusChip(run.status));
    mount(actions, LIVE.has(run.status)
      ? h("button", { class: "btn sm", type: "button", onclick: stop }, icon("stop", { size: 14 }), "Stop")
      : h("button", { class: "btn sm", type: "button", onclick: again }, icon("refresh", { size: 14 }), "Run again"));
    const ids = model.nodes.map((n) => n.id);
    const done = ids.filter((id) => run.steps[id]?.status === "done").length;
    const result = run.result ?? {};
    mount(head,
      h("p", { class: "wf-run-request" }, h("span", { class: "faint", text: "Request " }), h("span", { text: run.request })),
      h("p", { class: "faint small wf-run-facts", text: [
        `${done} of ${ids.length} done`,
        run.endedAt ? `took ${took(run.endedAt - run.createdAt)}` : `started ${whenShort(run.createdAt)}`,
        run.folder ? run.folder.display : "",
      ].filter(Boolean).join(" · ") }),
      run.error ? errorLine(run.error) : null,
      (result.notes ?? []).map((text) => h("p", { class: "notice", text })),
      result.answer ? h("div", { class: "wf-run-acts" }, h("a", { class: "btn sm", href: vaultHash(result.answer.rel) }, icon("file", { size: 14 }), "Open the answer")) : null);
    canvas.paint();
    paintCard();
  }

  function paintCard() {
    const run = st.run;
    const id = st.sel?.id;
    const state = id ? run.steps[id] : null;
    if (!state) {
      thread?.dispose();
      thread = null;
      threadFor = "";
      mount(cardSlot, summaryCard(run));
      return;
    }
    const python = state.kind === "python";
    const parts = [];
    if (state.task) parts.push(h("p", { class: "wf-note", text: `Task ${state.task.index} of ${state.task.total}: ${state.task.title}` }));
    if (state.note) parts.push(h("p", { class: "wf-note", text: state.note }));
    if (state.error) parts.push(errorLine(state.error));
    if (state.tries > 1) parts.push(h("p", { class: "faint small", text: `Ran ${state.tries} times. This shows the last.` }));
    if (python) {
      if (state.answer) parts.push(h("div", { class: "field wf-field" }, h("span", { text: "Output" }), h("pre", { class: "wf-out", text: state.answer })));
      if (state.python?.stderr) parts.push(h("div", { class: "field wf-field" }, h("span", { text: "Errors" }), h("pre", { class: "wf-out", text: state.python.stderr })));
      if (Object.keys(state.fields ?? {}).length) parts.push(fieldsList(state.fields));
      if (state.files?.length) parts.push(filesList(state.files));
      if (!state.answer && !state.error && !state.files?.length) parts.push(h("p", { class: "faint small", text: STEP_WORDS[state.status] === "Not started" ? "It has not run yet." : "Nothing yet." }));
    } else if (state.runId) {
      if (threadFor !== state.runId) {
        thread?.dispose();
        thread = runThread(state.runId);
        threadFor = state.runId;
      }
      parts.push(h("div", { class: "wf-step-thread" }, thread.el));
      if (Object.keys(state.fields ?? {}).length) parts.push(fieldsList(state.fields));
      const stepRun = st.stepRuns.find((r) => r.id === state.runId);
      if (stepRun) parts.push(h("a", { class: "btn sm ghost", href: `#/agents/${encodeURIComponent(stepRun.agentId)}/run/${encodeURIComponent(stepRun.id)}`, text: "Open the agent run" }));
    } else {
      thread?.dispose();
      thread = null;
      threadFor = "";
      parts.push(h("p", { class: "faint small", text: state.status === "skipped" ? "It did not run in this run." : "It has not run yet." }));
    }
    const wordsOf = state.status === "skipped" && state.note ? state.note : STEP_WORDS[state.status] ?? state.status;
    mount(cardSlot, h("aside", { class: "wf-card", "aria-label": state.label },
      h("div", { class: "wf-card-head" },
        h("div", { class: "wf-card-titles" }, h("h3", { class: "wf-card-title", text: state.label }),
          h("span", { class: "wf-card-state" }, h("span", { class: `wf-dot d-${state.status}`, "aria-hidden": "true" }), h("span", { class: "faint small", text: `${python ? "Python step" : "Agent step"} · ${wordsOf}` }))),
        h("button", { class: "icon-btn", type: "button", "aria-label": "Close the card", title: "Close", onclick: () => { st.sel = null; st.picked = true; paint(); } }, icon("close", { size: 14 }))),
      h("div", { class: "wf-card-body" }, parts)));
  }

  function fieldsList(fields) {
    return h("div", { class: "field wf-field" }, h("span", { text: "Answer fields" }),
      h("dl", { class: "wf-fields" }, Object.entries(fields).map(([k, v]) => h("div", null, h("dt", { text: k.replace(/_/g, " ") }),
        h("dd", { text: typeof v === "string" ? v : JSON.stringify(v) })))));
  }

  function filesList(files) {
    return h("div", { class: "field wf-field" }, h("span", { text: "Files it made" }),
      h("ul", { class: "wf-links" }, files.map((f) => h("li", null, f.rel ? h("a", { href: vaultHash(f.rel), text: f.name }) : h("span", { text: f.name })))));
  }

  function summaryCard(run) {
    const result = run.result ?? {};
    const parts = [];
    if (run.tasks?.length) {
      parts.push(h("div", { class: "field wf-field" }, h("span", { text: "Tasks" }),
        h("ol", { class: "wf-tasks" }, run.tasks.map((t) => h("li", { class: `t-${t.status}` }, h("span", { text: t.title }), h("span", { class: "faint small", text: STEP_WORDS[t.status] ?? t.status }))))));
    }
    if (result.text) parts.push(h("div", { class: "field wf-field" }, h("span", { text: "The answer" }), h("div", { class: "ai wf-answer" }, renderMarkdown(result.text))));
    if (result.files?.length) parts.push(filesList(result.files));
    if (!parts.length) parts.push(h("p", { class: "faint small", text: LIVE.has(run.status) ? "Pick a step to see what it is doing." : "Pick a step to see what it did." }));
    return h("aside", { class: "wf-card", "aria-label": "This run" },
      h("div", { class: "wf-card-head" }, h("div", { class: "wf-card-titles" }, h("h3", { class: "wf-card-title", text: "This run" }),
        h("span", { class: "faint small", text: run.createdAt ? fullDateTime(run.createdAt) : "" }))),
      h("div", { class: "wf-card-body" }, parts));
  }

  async function load() {
    try {
      if (!shared.agents) await loadAgents(shared);
      const payload = await api.get(`/api/workflows/runs/${encodeURIComponent(runId)}`);
      st.run = payload.run;
      st.stepRuns = payload.stepRuns ?? [];
      st.live = payload.live;
      st.error = "";
      model = fromWorkflow({ id: flowId, name: payload.run.workflowName, graph: payload.run.graph });
      if (!st.picked) {
        const steps = payload.run.steps ?? {};
        const busy = Object.keys(steps).find((k) => steps[k].status === "needs_you") ?? Object.keys(steps).find((k) => steps[k].status === "working");
        st.sel = busy ? { type: "node", id: busy } : st.sel;
      }
    } catch (error) {
      st.error = error.message;
    }
    if (!disposed) paint();
  }

  async function stop() {
    try {
      await api.post(`/api/workflows/runs/${encodeURIComponent(runId)}/stop`, {});
      toast("Stopping...");
    } catch (error) {
      toast(error.message);
    }
  }

  async function again() {
    try {
      const { run } = await api.post(`/api/workflows/runs/${encodeURIComponent(runId)}/again`, {});
      location.hash = workflowHash(run.workflowId, "run", run.id);
    } catch (error) {
      toast(error.message);
    }
  }

  let disposed = false;
  paint();
  load().then(() => { if (canvas.el.clientWidth) canvas.fit(); });
  return {
    el: node,
    refresh: async () => { if (!disposed) await load(); thread?.refresh(); },
    dispose: () => { disposed = true; thread?.dispose(); },
  };
}
