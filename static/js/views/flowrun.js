/**
 * A workflow run, live: the canvas with each step's state, and the picked
 * step's card (what it answered, its Python output, or its agent run with the
 * agents' own run view, agents.js runThread).
 *
 * `runView` is shared by the run page (workflows.js, the card on the right of
 * the canvas) and by a chat answer that ran a workflow (`workflowCard`, the
 * step's card under the canvas). One piece of code, so the two never drift.
 *
 * The chat card animates twice: when the run starts from the chat (the steps
 * land one after another) and when it ends while the card is on screen. A
 * reload or an older chat plays nothing; reduced motion only fades it in
 * (athena.css, `.wfc`).
 */

import { api } from "../api.js";
import { fullDateTime, h, mount } from "../dom.js";
import { icon } from "../icons.js";
import { renderMarkdown } from "../markdown.js";
import * as store from "../store.js";
import { errorLine, toast } from "../ui.js";
import { runThread, took, whenShort } from "./agents.js";
import { STEP_WORDS, createCanvas } from "./flowcanvas.js";
import { workflowHash } from "./flowedit.js";
import { fromWorkflow, layers } from "./flowmodel.js";
import { vaultHash } from "./vault.js";

export const LIVE = new Set(["working", "needs_you"]);
/** How long the start and finish animations keep their classes on the card. */
const ENTER_MS = 2600;
const FINISH_MS = 2200;
const JUST_MS = 1400;

export async function loadAgents(shared) {
  try {
    shared.agents = (await api.get("/api/agents")).agents ?? [];
  } catch {
    shared.agents = shared.agents ?? [];
  }
}

/**
 * The canvas and the picked step's card for one run.
 * @param {string} runId
 * @param {object} o
 *   shared      {agents}, filled when missing
 *   compact     the step's card goes under the canvas, with no "This run" card (chat)
 *   onRun(run)  after each paint; run is null while it loads or when it failed to
 *   painted(layer)  after each paint of the canvas
 */
export function runView(runId, { shared = {}, compact = false, onRun = () => {}, painted = null } = {}) {
  const st = { run: null, stepRuns: [], live: false, sel: null, error: "", picked: false, flowId: "" };
  const cardSlot = h("div", { class: compact ? "wfc-step-slot" : "wf-card-slot" });
  let model = null;
  let thread = null;
  let threadFor = "";
  const canvas = createCanvas({
    model: () => model,
    agents: () => shared.agents ?? [],
    readOnly: true,
    sel: () => st.sel,
    select: (sel) => {
      const id = sel?.type === "node" ? sel.id : null;
      // In a chat, picking the open step again closes it.
      st.sel = id && !(compact && st.sel?.id === id) ? sel : null;
      st.picked = true;
      paint();
    },
    status: (id) => st.run?.steps?.[id] ?? null,
    inset: () => (compact ? 0 : 456),
    painted,
    pageWheel: compact,
  });
  const stage = h("div", { class: `wf-stage${compact ? "" : " has-card"}` }, canvas.el, compact ? null : cardSlot);
  const el = compact ? h("div", { class: "wfc-view" }, stage, cardSlot) : stage;
  let disposed = false;

  function paint() {
    if (!st.run || !model) {
      onRun(null);
      return;
    }
    canvas.paint();
    paintCard();
    onRun(st.run);
  }

  function paintCard() {
    const run = st.run;
    const id = st.sel?.id;
    const state = id ? run.steps[id] : null;
    if (!state) {
      thread?.dispose();
      thread = null;
      threadFor = "";
      mount(cardSlot, compact ? null : summaryCard(run));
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
      st.flowId = payload.run.workflowId;
      model = fromWorkflow({ id: payload.run.workflowId, name: payload.run.workflowName, graph: payload.run.graph });
      if (!st.picked) {
        // The step at work, or the one that needs you, shows by itself until a step is picked.
        const steps = payload.run.steps ?? {};
        const busy = Object.keys(steps).find((k) => steps[k].status === "needs_you") ?? Object.keys(steps).find((k) => steps[k].status === "working");
        st.sel = busy ? { type: "node", id: busy } : compact ? null : st.sel;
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

  /** Run it again on the run page: the new run's page. */
  async function again() {
    try {
      const { run } = await api.post(`/api/workflows/runs/${encodeURIComponent(runId)}/again`, {});
      location.hash = workflowHash(run.workflowId, "run", run.id);
    } catch (error) {
      toast(error.message);
    }
  }

  /** Fit the canvas once it has a size: a chat card is drawn into the thread a moment later. */
  function fitWhenShown(tries = 60) {
    if (disposed) return;
    if (canvas.el.isConnected && canvas.el.clientWidth) canvas.fit();
    else if (tries > 0) requestAnimationFrame(() => fitWhenShown(tries - 1));
  }

  paint();
  const loaded = load().then(() => fitWhenShown());
  return {
    el,
    st,
    canvas,
    loaded,
    stop,
    again,
    refresh: async () => { if (!disposed) await load(); thread?.refresh(); },
    dispose: () => { disposed = true; thread?.dispose(); },
  };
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

/* ---------- In a chat ---------- */

/** "Working · step 2 of 4", "Needs you", "Done in 3m 12s", "Failed at Get the sheet". */
export function cardState(run, order) {
  const steps = run.steps ?? {};
  const done = order.filter((id) => steps[id]?.status === "done").length;
  if (run.status === "working") return `Working · step ${Math.min(done + 1, order.length)} of ${order.length}`;
  if (run.status === "needs_you") return "Needs you";
  if (run.status === "done") return run.endedAt ? `Done in ${took(run.endedAt - run.createdAt)}` : "Done";
  if (run.status === "failed") {
    const at = order.find((id) => steps[id]?.status === "failed");
    return at ? `Failed at ${steps[at].label}` : "Failed";
  }
  if (run.status === "stopped") return "Stopped";
  if (run.status === "interrupted") return "Stopped when Project Athena closed";
  return run.status;
}

/**
 * The card a chat answer shows for the workflow its message ran.
 * @param {string} runId
 * @param {object} o
 *   fresh       the run started from this chat just now: play the start
 *   onAgain()   Run again (the chat sends its message again)
 */
export function workflowCard(runId, { fresh = false, onAgain = null } = {}) {
  const shared = {};
  const mark = h("span", { class: "wfc-mark", "aria-hidden": "true" });
  const title = h("h3", { class: "wfc-title", text: "Workflow" });
  const stateLine = h("span", { class: "wfc-state", text: "Starting" });
  const acts = h("div", { class: "wfc-acts" });
  const request = h("p", { class: "wfc-request" });
  const fill = h("span");
  const bar = h("div", { class: "wfc-bar", role: "progressbar", "aria-label": "Steps done", "aria-valuemin": "0" }, fill);
  const result = h("div", { class: "wfc-result" });
  const facts = h("span", { class: "wfc-facts" });
  const card = h("div", { class: "wfc", role: "group", "aria-label": "Workflow" });
  let order = [];
  let seen = null;
  let sawLive = false;
  const just = new Map();
  const timers = new Set();
  const later = (fn, ms) => { const t = setTimeout(() => { timers.delete(t); fn(); }, ms); timers.add(t); };

  /** Each step and the link into it get their place in the order, for the start's timing. */
  function painted(layer) {
    if (!order.length && view?.st.run) order = layers(fromWorkflow({ graph: view.st.run.graph })).flat();
    for (const node of layer.querySelectorAll(".wf-step")) {
      const i = order.indexOf(node.dataset.id);
      node.style.setProperty("--i", String(Math.max(0, i)));
      node.classList.toggle("just", just.has(node.dataset.id));
    }
    // The canvas draws the request's links first, then one per link in the graph's order.
    const ids = new Set(order);
    const edges = (view?.st.run?.graph?.edges ?? []).filter((e) => ids.has(e.from) && ids.has(e.to));
    const lines = [...(layer.parentElement?.querySelectorAll(".wf-ln:not(.wf-ln-request)") ?? [])];
    edges.forEach((e, k) => lines[k]?.style.setProperty("--i", String(Math.max(0, order.indexOf(e.to)))));
  }

  // Set before the first paint calls back, which happens inside runView.
  let view = null;
  view = runView(runId, { shared, compact: true, painted, onRun: (run) => paint(run) });

  function paint(run) {
    if (!run) {
      mount(mark, icon("branch", { size: 15 }));
      if (view?.st.error) mount(result, errorLine(view.st.error));
      return;
    }
    if (!order.length) order = layers(fromWorkflow({ graph: run.graph })).flat();
    const live = LIVE.has(run.status);
    noteChanges(run, live);
    const done = order.filter((id) => run.steps?.[id]?.status === "done").length;
    card.setAttribute("aria-label", `Workflow ${run.workflowName}`);
    card.dataset.status = run.status;
    title.textContent = run.workflowName;
    stateLine.textContent = cardState(run, order);
    mount(mark, run.status === "done" ? icon("check", { size: 15 }) : live ? h("span", { class: "spin", "aria-hidden": "true" })
      : ["failed", "interrupted"].includes(run.status) ? icon("alert", { size: 15 }) : icon("branch", { size: 15 }));
    mount(acts,
      live ? h("button", { class: "btn sm", type: "button", onclick: () => view.stop() }, icon("stop", { size: 14 }), "Stop")
        : onAgain ? h("button", { class: "btn sm", type: "button", onclick: onAgain }, icon("refresh", { size: 14 }), "Run again") : null,
      h("a", { class: "btn sm ghost", href: workflowHash(run.workflowId, "run", run.id), title: "Open the run page" }, icon("out", { size: 14 }), "Open"));
    mount(request, h("span", { class: "faint", text: "Request" }), " ", run.request);
    bar.setAttribute("aria-valuemax", String(order.length));
    bar.setAttribute("aria-valuenow", String(done));
    fill.style.width = `${order.length ? (done / order.length) * 100 : 0}%`;
    paintResult(run);
    facts.textContent = [
      `${done} of ${order.length} done`,
      run.endedAt ? `took ${took(run.endedAt - run.createdAt)}` : `started ${whenShort(run.createdAt)}`,
      run.folder ? run.folder.display : "",
    ].filter(Boolean).join(" · ");
  }

  function paintResult(run) {
    const r = run.result ?? {};
    const parts = [];
    if (run.status === "done") {
      if (r.text) parts.push(h("span", { class: "wfc-label", text: "The answer" }), h("div", { class: "ai wf-answer" }, renderMarkdown(r.text)));
      const files = [...(r.answer ? [r.answer] : []), ...(r.files ?? [])];
      if (files.length) {
        parts.push(h("ul", { class: "wf-links wfc-files" }, files.map((f) => h("li", null, icon("file", { size: 13 }),
          f.rel ? h("a", { href: vaultHash(f.rel), text: f.name }) : h("span", { text: f.name })))));
      }
    }
    if (run.error) parts.push(errorLine(run.error));
    else if (run.status === "interrupted") parts.push(errorLine("This run was interrupted when Project Athena closed."));
    if (r.problem) parts.push(errorLine(r.problem));
    for (const text of r.notes ?? []) parts.push(h("p", { class: "notice", text }));
    mount(result, parts.length ? h("div", { class: "wfc-answer" }, parts) : null);
  }

  /** The start, each step that starts working, and the end, as they happen. */
  function noteChanges(run, live) {
    const first = seen === null;
    let ringed = false;
    const now = Object.fromEntries(order.map((id) => [id, run.steps?.[id]?.status ?? "waiting"]));
    if (first && fresh && live) {
      card.classList.add("enter");
      later(() => card.classList.remove("enter"), ENTER_MS);
    }
    if (!first) {
      for (const id of order) {
        if (now[id] === "working" && seen[id] !== "working") {
          just.set(id, true);
          later(() => { just.delete(id); view.canvas.paint(); }, JUST_MS);
          ringed = true;
        }
      }
      if (sawLive && !live) {
        const kind = run.status === "done" ? "finish" : run.status === "failed" ? "failed-now" : "";
        if (kind) {
          card.classList.remove("enter");
          card.classList.add(kind);
          later(() => card.classList.remove(kind), FINISH_MS);
        }
      }
    }
    if (live) sawLive = true;
    seen = now;
    // The canvas was drawn before these changes were noted: draw it again for the ring.
    if (ringed) view.canvas.paint();
  }

  card.append(
    h("div", { class: "wfc-head" }, mark,
      h("div", { class: "wfc-titles" }, title, stateLine),
      h("span", { class: "sp" }), acts),
    request, bar, view.el, result,
    h("div", { class: "wfc-foot" }, facts));

  // The run moves on by itself: look again when the agents topic says something changed.
  let liveTimer = 0;
  const offLive = store.on("live:agents", () => {
    clearTimeout(liveTimer);
    liveTimer = setTimeout(() => view.refresh(), 200);
  });

  return {
    el: card,
    view,
    refresh: () => view.refresh(),
    dispose: () => {
      offLive();
      clearTimeout(liveTimer);
      for (const t of timers) clearTimeout(t);
      view.dispose();
    },
  };
}
