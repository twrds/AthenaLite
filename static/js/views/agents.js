/**
 * Agents: Home, the library, the editor and a run.
 *
 * Routes: #/agents (Home, views/agentshome.js: Needs you, Working now,
 * Finished today and the schedule), #/agents/library (the library, first
 * agent selected), #/agents/<id>, #/agents/<id>/edit,
 * #/agents/<id>/run/<runId>, and the workflows side under #/agents/workflows
 * (views/workflows.js). Needs you is drawn here (`needsSection`) and shown on
 * Home while a run waits for an OK or was interrupted.
 *
 * Runs work on the server with no window needed. A live run is watched
 * through GET /api/agents/runs/<id>/events: everything it said so far, then
 * each new event, drawn with the chat's own answer (steps, files, sources,
 * the OK card). The `agents` live topic tells the page when to look again.
 */

import { api, streamSSE } from "../api.js";
import { clockTime, dayLabel, fullDateTime, h, mount, tildePath } from "../dom.js";
import { icon } from "../icons.js";
import * as store from "../store.js";
import { modelMenu, sameModel } from "../modelmenu.js";
import { errorLine, seg, switchEl, toast } from "../ui.js";
import { homeScreen } from "./agentshome.js";
import { renderAssistant, rewind } from "./chat.js";
import { agentMemoryGroup, runMemory } from "./memory.js";
import { vaultHash } from "./vault.js";
import { workflowScreen } from "./workflows.js";

export const STATUS_WORDS = {
  working: "Working",
  needs_you: "Needs you",
  done: "Done",
  failed: "Failed",
  stopped: "Stopped",
  interrupted: "Interrupted",
};
const LIVE = new Set(["working", "needs_you"]);

/** What an ability's row says when what it needs is not set up. */
const SERVICE_WORDS = {
  mail: "Mail is not set up yet.",
  calendar: "No calendar is set up yet.",
  skills: "No skills are on yet. Install one in Settings, Skills.",
  connections: "No connections yet. Add one in Settings, Connections.",
  docker: "Docker is not running on this computer. See Settings, General.",
};

const DOCKER_NETWORK = [
  { value: "ask", label: "Ask", words: "Asks each time a build wants it. A run nobody watches waits under Needs you." },
  { value: "allow", label: "Allow", words: "Builds may install packages and fetch images without asking." },
  { value: "never", label: "Never", words: "Builds run with the internet off. An image that is not here cannot be fetched." },
];

const MODE_WORDS = {
  auto: ["Auto", "Works without asking, except for important steps"],
  ask: ["Ask first", "Asks before changing anything"],
};

/** "1 working now. 1 needs you." */
export function headLine(agents, needs) {
  const working = agents.filter((a) => a.running).length;
  const waiting = needs.filter((n) => n.kind === "ok").length;
  const now = working ? `${working} working now.` : "Nothing working right now.";
  return waiting ? `${now} ${waiting} ${waiting === 1 ? "needs" : "need"} you.` : now;
}

/** "2 min", "45 s", "1 h 5 min". */
export function took(ms) {
  const s = Math.max(0, Math.round((Number(ms) || 0) / 1000));
  if (s < 60) return `${s} s`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min`;
  return `${Math.floor(m / 60)} h${m % 60 ? ` ${m % 60} min` : ""}`;
}

function when(ms) {
  if (!ms) return "";
  const day = dayLabel(ms);
  return `${day === "Today" ? "" : `${day}, `}${clockTime(ms)}`;
}

function modelWords(model) {
  if (!model) return "The default model";
  return model.display || model.model;
}

export function statusChip(status) {
  return h("span", { class: `chip ag-status ag-status-${status}` },
    LIVE.has(status) ? h("span", { class: "dot", "aria-hidden": "true" }) : null,
    STATUS_WORDS[status] ?? status);
}

export { when as whenShort };

/** The switch at the top of the library sidebar. */
export function kindSwitch(kind) {
  const item = (id, label, href) => h("a", { class: `ag-kind-btn${kind === id ? " on" : ""}`, href, "aria-current": kind === id ? "page" : null, text: label });
  return h("nav", { class: "ag-kind", "aria-label": "Show" }, item("agents", "Agents", "#/agents/library"), item("workflows", "Workflows", "#/agents/workflows"));
}

function workflowRunHash(need) {
  return `#/agents/workflows/${encodeURIComponent(need.workflowId)}/run/${encodeURIComponent(need.workflowRunId)}`;
}

/**
 * Needs you: OK cards answered in place, interrupted runs with Run again.
 * A workflow's entries name the workflow and open its run. `onDone(runId)`
 * after an answer, `onError()` after a failed one.
 */
export function needsSection(needs, { onDone, onError, first = [] }) {
  async function answerNeed(need, allow) {
    try {
      await api.post(`/api/agents/runs/${encodeURIComponent(need.runId)}/answer`, { allow });
      onDone(need.runId);
      toast(allow ? "Allowed. The run goes on." : "Not allowed. The run goes on without it.");
    } catch (error) {
      toast(error.message);
      onError();
    }
  }
  async function runAgain(need) {
    try {
      if (need.workflowRunId) {
        const { run } = await api.post(`/api/workflows/runs/${encodeURIComponent(need.workflowRunId)}/again`, {});
        location.hash = `#/agents/workflows/${encodeURIComponent(run.workflowId)}/run/${encodeURIComponent(run.id)}`;
      } else {
        const { run } = await api.post(`/api/agents/runs/${encodeURIComponent(need.runId)}/again`, {});
        location.hash = `#/agents/${encodeURIComponent(run.agentId)}/run/${encodeURIComponent(run.id)}`;
      }
    } catch (error) {
      toast(error.message);
    }
  }
  async function dismiss(need) {
    try {
      await api.post(need.workflowRunId ? `/api/workflows/runs/${encodeURIComponent(need.workflowRunId)}/dismiss`
        : `/api/agents/runs/${encodeURIComponent(need.runId)}/dismiss`, {});
      onDone(need.runId);
    } catch (error) {
      toast(error.message);
    }
  }
  function needCard(need) {
    const href = need.workflowRunId ? workflowRunHash(need) : `#/agents/${encodeURIComponent(need.agentId)}/run/${encodeURIComponent(need.runId)}`;
    const open = h("a", { class: "btn sm ghost", href, text: "Open the run" });
    const acts = need.kind === "ok"
      ? [h("button", { class: "btn sm primary", type: "button", text: "Allow", onclick: () => answerNeed(need, true) }),
        h("button", { class: "btn sm", type: "button", text: "Don't allow", onclick: () => answerNeed(need, false) }), open]
      : [h("button", { class: "btn sm primary", type: "button", text: "Run again", onclick: () => runAgain(need) }),
        h("button", { class: "btn sm ghost", type: "button", text: "Put away", onclick: () => dismiss(need) }), open];
    const line = need.workflowRunId && need.kind === "ok" ? `${need.workflowName} · ${need.step}`
      : `${need.agentName} · ${String(need.task || "").split("\n")[0]}`;
    return h("div", { class: "need", dataset: { run: need.runId, kind: need.kind }, role: "group", "aria-label": need.title },
      icon(need.kind === "ok" ? "shield" : "clock"),
      h("div", { class: "need-body" },
        h("div", { class: "need-title", text: need.title }),
        h("div", { class: "faint small", text: line }),
        need.kind === "ok" && need.detail ? h("div", { class: "guard-detail", text: need.detail }) : null,
        h("div", { class: "acts" }, acts)));
  }
  return h("section", { class: "ag-sect ag-needs", "aria-labelledby": "ag-needs-h" },
    h("h3", { id: "ag-needs-h", text: "Needs you" }),
    first,
    needs.map((need) => needCard(need)));
}

async function stopRun(runId) {
  try {
    await api.post(`/api/agents/runs/${encodeURIComponent(runId)}/stop`, {});
    toast("Stopping...");
  } catch (error) {
    toast(error.message);
  }
}

async function againRun(runId) {
  try {
    const { run } = await api.post(`/api/agents/runs/${encodeURIComponent(runId)}/again`, {});
    location.hash = `#/agents/${encodeURIComponent(run.agentId)}/run/${encodeURIComponent(run.id)}`;
  } catch (error) {
    toast(error.message);
  }
}

/**
 * One agent run as a thread: the task, the answer with its steps, files,
 * sources and OK card, and where the result went. A live run streams from
 * GET /api/agents/runs/<id>/events. `onRun(run)` hears each change of the
 * run, for a header. The workflow run view shows a step's run with this too.
 */
export function runThread(runId, { onRun = () => {} } = {}) {
  const st = { run: null, user: null, turn: null, stream: null, error: "", live: false };
  const column = h("div", { class: "col" });
  const thread = h("div", { class: "thread", role: "log", "aria-live": "polite" }, column);
  let disposed = false;

  const blankTurn = () => ({ role: "assistant", text: "", steps: [], files: [], sources: [], notices: [], error: null, at: Date.now() });

  function apply(event) {
    const turn = st.turn;
    switch (event.type) {
      case "start":
        st.user = { ...event.userMessage };
        st.turn = { ...blankTurn(), at: event.userMessage?.at ?? Date.now() };
        break;
      case "text":
        if (turn.afterTools && turn.text) turn.text += "\n\n";
        turn.afterTools = false;
        turn.text += event.text;
        break;
      case "reasoning":
        turn.reasoning = (turn.reasoning ?? "") + event.text;
        break;
      case "step": {
        turn.afterTools = true;
        const at = turn.steps.findIndex((s) => s.id === event.id);
        const step = { id: event.id, label: event.label, status: event.status, tool: event.tool, parent: event.parent, count: event.count };
        if (at >= 0) turn.steps[at] = step;
        else turn.steps.push(step);
        break;
      }
      case "files":
        turn.files.push(...event.files);
        break;
      case "sources":
        turn.sources.push(...event.sources);
        break;
      case "confirm":
        turn.confirm = { id: event.id, title: event.title, detail: event.detail };
        if (st.run) st.run.status = "needs_you";
        break;
      case "confirmed":
        if (turn.confirm?.id === event.id) turn.confirm = null;
        if (st.run) st.run.status = "working";
        break;
      case "notice":
        turn.notices.push(event.text);
        break;
      case "rewind":
        rewind(turn, event);
        break;
      case "error":
        turn.error = event.message;
        break;
      default:
        break;
    }
  }

  function paint() {
    const run = st.run;
    if (!run) {
      mount(column, st.error ? errorLine(st.error) : h("p", { class: "faint small", text: "Loading..." }));
      return;
    }
    onRun(run);
    const user = st.user ?? { text: run.task, at: run.createdAt };
    const turn = st.turn;
    mount(column,
      h("div", { class: "msg-user" }, h("div", { class: "bubble", text: user.text || run.task })),
      turn ? renderAssistant(turn, run.sessionId, { streaming: st.live, onConfirm: (message, allow) => answer(message, allow) }) : null,
      resultBlock(run));
  }

  function resultBlock(run) {
    if (LIVE.has(run.status)) return null;
    const r = run.result ?? {};
    const parts = [];
    if (r.note) {
      parts.push(h("div", { class: "aicard file-card ag-result" },
        h("span", { class: "fileicon", text: "MD" }),
        h("div", { class: "file-meta" }, h("div", { class: "file-name", text: "Saved as a note" }), h("div", { class: "faint small", text: r.note.display })),
        h("a", { class: "btn sm", href: vaultHash(r.note.rel), text: "Open the note" })));
    }
    if (r.draft) {
      parts.push(h("div", { class: "aicard file-card ag-result" },
        h("span", { class: "fileicon", text: "MAIL" }),
        h("div", { class: "file-meta" }, h("div", { class: "file-name", text: "Saved as a draft in Mail" }),
          h("div", { class: "faint small", text: [r.draft.subject, (r.draft.to ?? []).join(", ")].filter(Boolean).join(" · ") })),
        h("a", { class: "btn sm", href: "#/mail", text: "Open Mail" })));
    }
    if (r.problem) parts.push(errorLine(r.problem));
    // What it added to its own notes, with Undo.
    const learned = runMemory(run, { onChange: paint });
    if (learned) parts.push(learned);
    if (run.status === "interrupted" || (run.error && !st.turn?.error)) parts.push(errorLine(run.error || "This run was interrupted."));
    if (run.status === "stopped" && !st.turn?.stopped) parts.push(h("p", { class: "notice", text: "Stopped." }));
    return parts.length ? h("div", { class: "ag-results" }, parts) : null;
  }

  async function answer(message, allow) {
    const confirm = message.confirm;
    if (!confirm || confirm.answered !== undefined) return;
    confirm.answered = allow;
    paint();
    try {
      await api.post(`/api/agents/runs/${encodeURIComponent(runId)}/answer`, { allow });
    } catch (error) {
      toast(error.message);
    }
  }

  // One load at a time: a refresh while the first load is under way reuses
  // it, so the card never opens a second stream to the same run.
  let loading = null;
  function load() {
    loading ??= loadNow().finally(() => { loading = null; });
    return loading;
  }

  async function loadNow() {
    let payload;
    try {
      payload = await api.get(`/api/agents/runs/${encodeURIComponent(runId)}`);
    } catch (error) {
      st.error = error.message;
      paint();
      return;
    }
    if (disposed) return;
    st.run = payload.run;
    if (payload.live && LIVE.has(payload.run.status)) {
      follow();
      return;
    }
    const messages = payload.messages ?? [];
    st.user = messages.find((m) => m.role === "user") ?? null;
    st.turn = [...messages].reverse().find((m) => m.role === "assistant") ?? null;
    st.live = false;
    paint();
  }

  let frame = 0;
  function schedule() {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      const atBottom = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 80;
      paint();
      if (atBottom) thread.scrollTop = thread.scrollHeight;
    });
  }

  function follow() {
    st.live = true;
    st.user = { text: st.run.task, at: st.run.createdAt };
    st.turn = blankTurn();
    paint();
    // The server sends a new stream the whole run so far: an older stream
    // left open would add every word a second time.
    st.stream?.abort();
    const stream = streamSSE(`/api/agents/runs/${encodeURIComponent(runId)}/events`, null, {
      method: "GET",
      onEvent: (event) => {
        if (event.type === "end" || st.stream !== stream) return;
        apply(event);
        schedule();
      },
      onClose: () => {
        if (st.stream !== stream) return;
        st.stream = null;
        if (disposed) return;
        st.live = false;
        load();
      },
    });
    st.stream = stream;
  }

  paint();
  load();
  return {
    el: thread,
    refresh: async () => {
      if (st.live || disposed) return;
      load();
    },
    dispose: () => {
      disposed = true;
      st.stream?.abort();
      if (frame) cancelAnimationFrame(frame);
    },
  };
}

/* ---------- The page ---------- */

export function renderAgents(route) {
  const el = h("section", { class: "view agents", "aria-labelledby": "view-title" });
  const data = { agents: [], needs: [], templates: [], abilities: [], services: {}, skills: [], connections: [], loaded: false, error: "" };
  const runsOf = new Map();
  let screen = null;
  let current = null;

  function parse(r) {
    const [id = "", what = "", runId = ""] = String(r.sub || "").split("/");
    return { id, what, runId };
  }

  async function loadLibrary() {
    try {
      Object.assign(data, await api.get("/api/agents"), { loaded: true, error: "" });
    } catch (error) {
      data.error = error.message;
      data.loaded = true;
    }
  }

  async function loadRuns(id) {
    if (!id) return;
    try {
      const { runs } = await api.get(`/api/agents/${encodeURIComponent(id)}`);
      runsOf.set(id, runs);
    } catch {
      /* the list stays as it was */
    }
  }

  const shared = { agents: null };

  async function show(r) {
    const next = parse(r);
    if (next.id === "workflows") {
      const rest = String(r.sub || "").split("/").slice(1);
      const key = `workflows/${rest.join("/")}`;
      if (current?.key === key && screen) return;
      current = { ...next, key };
      screen?.dispose?.();
      screen = workflowScreen(rest, shared);
      mount(el, screen.el);
      return;
    }
    const same = current && screen && !current.key && current.id === next.id && current.what === next.what && current.runId === next.runId;
    current = next;
    if (same) return;
    screen?.dispose?.();
    screen = null;
    if (!next.id) {
      screen = homeScreen();
    } else if (next.what === "edit" && next.id) {
      screen = editorScreen(next.id);
    } else if (next.what === "run" && next.runId) {
      screen = runScreen(next.id, next.runId);
    } else {
      if (!data.loaded) await loadLibrary();
      screen = libraryScreen(next.id === "library" ? "" : next.id);
    }
    mount(el, screen.el);
  }

  /* ---------- Library ---------- */

  function libraryScreen(selectedId) {
    const ui = { search: "", pop: "", task: "", busy: false };
    const lede = h("span", { class: "faint small ag-lede" });
    const searchInput = h("input", { class: "input ag-search", type: "search", placeholder: "Search agents", "aria-label": "Search agents",
      autocomplete: "off", spellcheck: "false" });
    const newBtn = h("button", { class: "icon-btn", type: "button", title: "New agent", "aria-label": "New agent", "aria-haspopup": "menu" }, icon("plus"));
    const newMenu = h("div", { class: "menu ag-new", hidden: true, role: "menu", "aria-label": "New agent" });
    const fileInput = h("input", { type: "file", accept: ".json,application/json", hidden: true, "aria-label": "Agent file" });
    const list = h("nav", { class: "ag-list", "aria-label": "Agents" });
    const main = h("div", { class: "page ag-main" });
    const wrap = h("div", { class: "ag-lib" },
      h("aside", { class: "ag-side" },
        kindSwitch("agents"),
        h("div", { class: "ag-side-head" }, searchInput, h("div", { class: "menu-wrap" }, newBtn, newMenu), fileInput),
        list),
      main);
    const node = h("div", { class: "ag-screen" },
      h("header", { class: "bar" }, h("h1", { id: "view-title", text: "Agents" }), lede, h("span", { class: "sp" })),
      wrap);

    const selected = () => data.agents.find((a) => a.id === selectedId) ?? null;

    function paint() {
      lede.textContent = data.loaded && !data.error ? headLine(data.agents, data.needs) : "";
      paintList();
      paintMain();
    }

    function paintList() {
      const q = ui.search.trim().toLowerCase();
      const shown = data.agents.filter((a) => !q || `${a.name} ${a.description}`.toLowerCase().includes(q));
      if (!data.agents.length) {
        mount(list, h("p", { class: "faint small ag-none", text: "No agents yet." }));
        return;
      }
      if (!shown.length) {
        mount(list, h("p", { class: "faint small ag-none", text: "Nothing matches that search." }));
        return;
      }
      mount(list, shown.map((a) => h("a", {
        class: `ag-item${a.id === selectedId ? " on" : ""}${a.enabled ? "" : " off"}`, href: `#/agents/${encodeURIComponent(a.id)}`,
        "aria-current": a.id === selectedId ? "page" : null, dataset: { id: a.id },
      },
      h("span", { class: "ag-item-text" },
        h("span", { class: "ag-item-name", text: a.name }),
        h("span", { class: "ag-item-line", text: a.description || "No description yet" })),
      a.starred ? h("span", { class: "ag-star", role: "img", "aria-label": "Starred" }, icon("star", { size: 13 })) : null,
      a.proposed ? h("span", { class: "chip", text: "Proposed by Claude" }) : a.enabled ? null : h("span", { class: "chip", text: "Off" }),
      a.running ? h("span", { class: "dot", role: "img", "aria-label": "Running now" }) : null)));
    }

    function paintMain() {
      if (data.error) {
        mount(main, h("div", { class: "ag-wrap" }, errorLine(data.error)));
        return;
      }
      const agent = selected();
      mount(main, h("div", { class: "ag-wrap" }, agent ? detail(agent) : emptyMain()));
    }

    function emptyMain() {
      if (data.agents.length) return h("div", { class: "empty fade" }, h("p", { text: "Pick an agent on the left to see it here." }));
      return h("div", { class: "ag-empty fade" },
        h("h2", { class: "title", text: "No agents yet" }),
        h("p", { class: "lede", text: "An agent does a task for you with the tools you give it." }),
        h("div", { class: "acts" },
          h("button", { class: "btn primary", type: "button", onclick: () => create({}) }, icon("plus"), "New agent")));
    }

    function detail(agent) {
      const runs = runsOf.get(agent.id);
      const runWrap = h("div", { class: "menu-wrap" },
        h("button", {
          class: "btn", type: "button", disabled: agent.enabled ? null : true, title: agent.enabled ? null : "Turn it on to run it",
          "aria-haspopup": "dialog", "aria-expanded": String(ui.pop === "run"), onclick: (event) => { event.stopPropagation(); togglePop("run"); },
        }, icon("play"), "Run"),
        ui.pop === "run" ? runPop(agent) : null);
      const moreWrap = h("div", { class: "menu-wrap" },
        h("button", {
          class: "icon-btn", type: "button", title: "More", "aria-label": `More for ${agent.name}`, "aria-haspopup": "menu",
          "aria-expanded": String(ui.pop === "more"), onclick: (event) => { event.stopPropagation(); togglePop("more"); },
        }, icon("more")),
        ui.pop === "more" ? moreMenu(agent) : null);
      const facts = [
        ["Can use", h("ul", { class: "ag-uses" }, agent.uses.map((w) => h("li", { text: w })))],
        ["Permission", `${MODE_WORDS[agent.mode][0]}. ${MODE_WORDS[agent.mode][1]}.`],
        ["Model", modelWords(agent.model)],
        agent.abilities.folders ? ["Folders", agent.folders.length ? agent.folders.map(tildePath).join(", ") : "None yet"] : null,
        ["Results", agent.results],
      ].filter(Boolean);
      return h("article", { class: "ag-detail fade", "aria-labelledby": "ag-name" },
        h("div", { class: "ag-head" },
          h("div", { class: "ag-head-text" },
            h("h2", { class: "title", id: "ag-name" }, h("span", { text: agent.name }),
              agent.proposed ? h("span", { class: "chip", text: "Proposed by Claude" }) : agent.enabled ? null : h("span", { class: "chip", text: "Off" })),
            agent.description ? h("p", { class: "lede", text: agent.description }) : null),
          h("div", { class: "ag-acts" }, runWrap,
            h("a", { class: "btn primary", href: `#/agents/${encodeURIComponent(agent.id)}/edit` }, icon("pen"), "Edit"),
            moreWrap)),
        h("section", { class: "ag-sect", "aria-labelledby": "ag-uses-h" },
          h("h3", { id: "ag-uses-h", text: "What it can use" }),
          h("dl", { class: "card ag-facts" }, facts.map(([label, value]) => h("div", { class: "ag-fact" }, h("dt", { text: label }), h("dd", null, value))))),
        h("section", { class: "ag-sect", "aria-labelledby": "ag-runs-h" },
          h("h3", { id: "ag-runs-h", text: "Recent runs" }),
          runs === undefined ? h("p", { class: "faint small", text: "Loading runs..." })
            : runs.length ? h("div", { class: "card ag-runs" }, runs.slice(0, 10).map((run) => runRow(agent, run)))
              : h("p", { class: "faint small", text: `${agent.name} has not run yet.` })));
    }

    function runPop(agent) {
      const area = h("textarea", { class: "input ag-task", rows: "3", placeholder: "The task for this run", "aria-label": "What should it work on?" });
      area.value = ui.task;
      const start = h("button", { class: "btn sm primary", type: "button", text: "Start", disabled: ui.task.trim() ? null : true,
        onclick: () => startRun(agent, area.value) });
      area.addEventListener("input", () => { ui.task = area.value; start.disabled = !area.value.trim() || ui.busy; });
      area.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && area.value.trim()) {
          event.preventDefault();
          startRun(agent, area.value);
        }
        if (event.key === "Escape") togglePop("");
      });
      setTimeout(() => area.focus(), 0);
      return h("div", { class: "menu right ag-pop", role: "dialog", "aria-label": "What should it work on?", onclick: (event) => event.stopPropagation() },
        h("label", { class: "ag-pop-title", text: "What should it work on?" }),
        area,
        h("div", { class: "acts" }, h("button", { class: "btn sm ghost", type: "button", text: "Cancel", onclick: () => togglePop("") }), start));
    }

    function moreMenu(agent) {
      const item = (text, iconName, onclick, extra = "") => h("button", { class: `menu-item${extra}`, type: "button", role: "menuitem",
        onclick: () => { togglePop(""); onclick(); } }, icon(iconName, { size: 14 }), text);
      return h("div", { class: "menu right", role: "menu", "aria-label": `More for ${agent.name}`, onclick: (event) => event.stopPropagation() },
        item(agent.starred ? "Remove star" : "Star", "star", () => patch(agent, { starred: !agent.starred })),
        item("Duplicate", "copy", () => duplicate(agent)),
        item(agent.enabled ? "Turn off" : "Turn on", "dash", () => patch(agent, { enabled: !agent.enabled })),
        h("a", { class: "menu-item", role: "menuitem", href: `/api/agents/${encodeURIComponent(agent.id)}/export`, download: `${agent.name}.agent.json`,
          onclick: () => togglePop("") }, icon("out", { size: 14 }), "Export"),
        item("Delete", "trash", () => remove(agent), " danger"));
    }

    function runRow(agent, run) {
      const facts = [when(run.createdAt), run.endedAt && run.createdAt ? took(run.endedAt - run.createdAt) : ""].filter(Boolean).join(" · ");
      const note = run.result?.note;
      return h("div", { class: "ag-run", dataset: { run: run.id } },
        statusChip(run.status),
        h("a", { class: "ag-run-task", href: `#/agents/${encodeURIComponent(agent.id)}/run/${encodeURIComponent(run.id)}`, text: run.task.split("\n")[0],
          title: run.task }),
        h("span", { class: "faint small ag-run-when", text: facts, title: run.createdAt ? fullDateTime(run.createdAt) : null }),
        note ? h("a", { class: "btn sm ghost", href: vaultHash(note.rel), text: "Open the note" })
          : run.result?.draft ? h("a", { class: "btn sm ghost", href: "#/mail", text: "Open Mail" }) : null);
    }

    function togglePop(name) {
      ui.pop = ui.pop === name ? "" : name;
      paintMain();
    }

    async function startRun(agent, text) {
      const task = String(text || "").trim();
      if (!task || ui.busy) return;
      ui.busy = true;
      try {
        const { run } = await api.post(`/api/agents/${encodeURIComponent(agent.id)}/run`, { task });
        ui.pop = "";
        ui.task = "";
        location.hash = `#/agents/${encodeURIComponent(agent.id)}/run/${encodeURIComponent(run.id)}`;
      } catch (error) {
        toast(error.message);
      } finally {
        ui.busy = false;
      }
    }

    async function patch(agent, fields) {
      try {
        const { agent: saved } = await api.patch(`/api/agents/${encodeURIComponent(agent.id)}`, fields);
        data.agents = data.agents.map((a) => (a.id === saved.id ? saved : a));
        await refresh();
      } catch (error) {
        toast(error.message);
      }
    }

    async function duplicate(agent) {
      try {
        const { agent: copy } = await api.post(`/api/agents/${encodeURIComponent(agent.id)}/duplicate`, {});
        await loadLibrary();
        location.hash = `#/agents/${encodeURIComponent(copy.id)}`;
      } catch (error) {
        toast(error.message);
      }
    }

    async function remove(agent) {
      if (!window.confirm(`Delete ${agent.name}? Its runs go too. Notes and files it made stay.`)) return;
      try {
        await api.del(`/api/agents/${encodeURIComponent(agent.id)}`);
        await loadLibrary();
        location.hash = "#/agents/library";
      } catch (error) {
        toast(error.message);
      }
    }

    async function create(body) {
      try {
        const { agent } = await api.post("/api/agents", body);
        await loadLibrary();
        location.hash = `#/agents/${encodeURIComponent(agent.id)}/edit`;
      } catch (error) {
        toast(error.message);
      }
    }

    function openNew() {
      if (!newMenu.hidden) {
        newMenu.hidden = true;
        return;
      }
      const option = (name, line, onclick, ready = true, note = "") => h("button", {
        class: "menu-item ag-new-item", type: "button", role: "menuitem", "aria-disabled": ready ? null : "true",
        onclick: () => { if (!ready) return; newMenu.hidden = true; onclick(); },
      }, h("span", { class: "ag-new-text" }, h("span", { class: "ag-new-name", text: name }), h("span", { class: "faint small", text: ready ? line : note })));
      mount(newMenu,
        option("Blank", "Name it and write what it does yourself.", () => create({})),
        h("div", { class: "menu-label", text: "Templates" }),
        data.templates.map((t) => option(t.name, t.description, () => create({ template: t.slug }), t.ready, t.setup)),
        h("div", { class: "menu-group" },
          option("Import from a file", "An agent exported from Project Athena.", () => fileInput.click())));
      newMenu.hidden = false;
    }

    fileInput.addEventListener("change", async () => {
      const file = fileInput.files?.[0];
      fileInput.value = "";
      if (!file) return;
      let agent;
      try {
        agent = JSON.parse(await file.text());
      } catch {
        toast("That file is not a Project Athena agent.");
        return;
      }
      try {
        const { agent: made } = await api.post("/api/agents/import", { agent });
        await loadLibrary();
        location.hash = `#/agents/${encodeURIComponent(made.id)}`;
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
      await loadLibrary();
      if (!selectedId && data.agents.length) {
        history.replaceState(null, "", `#/agents/${encodeURIComponent(data.agents[0].id)}`);
        selectedId = data.agents[0].id;
        current = { id: selectedId, what: "", runId: "" };
      }
      await loadRuns(selectedId);
      if (!ui.pop) paint();
      else { lede.textContent = headLine(data.agents, data.needs); paintList(); }
    }

    if (!selectedId && data.agents.length) {
      selectedId = data.agents[0].id;
      history.replaceState(null, "", `#/agents/${encodeURIComponent(selectedId)}`);
      current = { id: selectedId, what: "", runId: "" };
    }
    paint();
    loadRuns(selectedId).then(() => { if (!ui.pop) paintMain(); });
    return { el: node, refresh, dispose: () => document.removeEventListener("click", onDocClick) };
  }

  /* ---------- Editor ---------- */

  function editorScreen(agentId) {
    const st = { agent: null, draft: null, tab: "identity", dirty: false, saving: false, error: "", models: null, folderInput: "" };
    const title = h("h1", { id: "view-title", text: "Agent" });
    const saveBtn = h("button", { class: "btn sm", type: "button", text: "Saved", disabled: true });
    const onWord = h("span", { class: "faint small" });
    const switchHolder = h("span", { class: "ag-onoff" });
    const tabs = h("div", { class: "ag-tabs", role: "tablist", "aria-label": "Agent editor" });
    const body = h("div", { class: "page" });
    const node = h("div", { class: "ag-screen" },
      h("header", { class: "bar" },
        h("button", { class: "icon-btn", type: "button", title: "Back to the agent", "aria-label": "Back to the agent", onclick: () => leave() }, icon("back")),
        title, h("span", { class: "sp" }), switchHolder, saveBtn),
      tabs, body);

    function touch() {
      st.dirty = true;
      paintBar();
    }

    function paintBar() {
      title.textContent = st.draft?.name || "Agent";
      saveBtn.textContent = st.saving ? "Saving..." : st.dirty ? "Save" : "Saved";
      saveBtn.className = `btn sm${st.dirty ? " primary" : ""}`;
      saveBtn.disabled = !st.dirty || st.saving;
      if (!st.draft) return;
      onWord.textContent = st.draft.enabled ? "On" : "Off";
      mount(switchHolder, onWord, switchEl({ on: st.draft.enabled, label: "Agent is on", onChange: (next) => { st.draft.enabled = next; touch(); } }));
    }

    function paintTabs() {
      const tab = (id, label) => h("button", {
        class: "ag-tab", type: "button", role: "tab", "aria-selected": String(st.tab === id), tabindex: st.tab === id ? "0" : "-1", text: label,
        onclick: () => { st.tab = id; paintTabs(); paintBody(); },
      });
      mount(tabs, tab("identity", "Identity"), tab("abilities", "Abilities"));
    }

    function field(label, control, hint = "") {
      return h("label", { class: "field" }, h("span", { text: label }), control, hint ? h("span", { class: "ag-hint", text: hint }) : null);
    }

    function textInput(key, { multiline = false, rows = 3, placeholder = "" } = {}) {
      const input = multiline
        ? h("textarea", { class: "input ag-area", rows: String(rows), placeholder })
        : h("input", { class: "input", type: "text", placeholder });
      input.value = st.draft[key] ?? "";
      input.addEventListener("input", () => { st.draft[key] = input.value; touch(); });
      return input;
    }

    /** The agent's model: the same menu as the chat composer, with the default model first. */
    function modelField(hint) {
      const fallback = store.state.boot?.model;
      const label = h("span");
      const pill = h("button", { class: "btn model-btn", type: "button", "aria-label": "Model", "aria-haspopup": "listbox", "aria-expanded": "false" }, label, icon("down", { size: 12 }));
      const box = h("div", { class: "menu", hidden: true });
      const groups = st.models?.groups ?? [];
      const paint = () => {
        const cur = st.draft.model;
        const found = !cur || groups.some((g) => (g.models ?? []).some((m) => sameModel(m, cur)));
        label.textContent = !cur ? (fallback ? `The default model (${modelWords(fallback)})` : "The default model")
          : `${modelWords(cur)}${found || !st.models ? "" : " (not found right now)"}`;
      };
      const menu = modelMenu(box, {
        groups,
        current: () => st.draft.model,
        allowDefault: fallback ? `The default model (${modelWords(fallback)})` : "The default model",
        onPick: (model) => { st.draft.model = model; paint(); touch(); },
        onClose: () => pill.setAttribute("aria-expanded", "false"),
      });
      pill.addEventListener("click", (event) => {
        event.stopPropagation();
        if (menu.isOpen()) menu.close();
        else {
          pill.setAttribute("aria-expanded", "true");
          menu.open();
        }
      });
      const wrap = h("div", { class: "menu-wrap ag-model" }, pill, box);
      const away = (event) => {
        if (!wrap.isConnected) document.removeEventListener("click", away);
        else if (menu.isOpen() && event.target?.isConnected && !wrap.contains(event.target)) menu.close();
      };
      document.addEventListener("click", away);
      paint();
      return h("div", { class: "field" }, h("span", { text: "Model" }), wrap, hint ? h("span", { class: "ag-hint", text: hint }) : null);
    }

    function identityTab() {
      return h("div", { class: "ag-form" },
        field("Name", textInput("name")),
        field("Description", textInput("description", { multiline: true, rows: 2, placeholder: "Sums up the week's project notes every Friday." }),
          "One or two sentences. It shows in the library."),
        field("Instructions", textInput("instructions", { multiline: true, rows: 12, placeholder: "How it works, what it cares about, what it must never do..." }),
          "Plain markdown, any length."),
        modelField(st.models ? "The same choices as the chat composer." : "Looking for models..."));
    }

    function abilityRow(ability) {
      const on = Boolean(st.draft.abilities[ability.key]);
      const service = ability.service && data.services[ability.service] === false ? SERVICE_WORDS[ability.service] ?? "" : "";
      const forced = (data.abilities ?? []).some((other) => other.key !== ability.key && st.draft.abilities[other.key] && (other.needs ?? []).includes(ability.key));
      return h("div", { class: "srow", dataset: { ability: ability.key } },
        h("div", { class: "txt" },
          h("div", { class: "t", text: ability.label }),
          h("div", { class: "s", text: service || ability.words })),
        h("span", { class: "sp" }),
        switchEl({
          on, label: ability.label, disabled: forced,
          onChange: (next) => {
            st.draft.abilities[ability.key] = next;
            for (const need of ability.needs ?? []) if (next) st.draft.abilities[need] = true;
            touch();
            paintBody();
          },
        }));
    }

    function foldersGroup() {
      const input = h("input", { class: "input", type: "text", placeholder: "~/Documents/Project", "aria-label": "Folder path", spellcheck: "false" });
      input.value = st.folderInput;
      input.addEventListener("input", () => { st.folderInput = input.value; });
      const add = (event) => {
        event.preventDefault();
        const path = input.value.trim();
        if (!path) return;
        if (!st.draft.folders.includes(path)) st.draft.folders.push(path);
        st.folderInput = "";
        touch();
        paintBody();
      };
      return h("div", { class: "group" },
        h("h3", { text: "Folders it works in" }),
        h("div", { class: "card" },
          st.draft.folders.length ? st.draft.folders.map((path, i) => h("div", { class: "srow" },
            icon("folder"), h("div", { class: "txt path", text: tildePath(path), title: path }), h("span", { class: "sp" }),
            h("button", { class: "btn sm ghost", type: "button", text: "Remove", "aria-label": `Remove ${path}`,
              onclick: () => { st.draft.folders.splice(i, 1); touch(); paintBody(); } })))
            : h("div", { class: "srow faint small", text: "No folders yet." }),
          h("form", { class: "inline pad ag-folder-form", onsubmit: add }, input, h("button", { class: "btn sm", type: "submit", text: "Add" }))),
        h("p", { class: "ag-hint", text: "A full path inside your home folder. It reads and writes there; outside it always asks." }));
    }

    function connectionsGroup() {
      const list = data.connections ?? [];
      return h("div", { class: "group", dataset: { group: "connections" } },
        h("h3", { text: "Connections it can use" }),
        h("div", { class: "card" },
          list.length ? list.map((c) => h("div", { class: "srow" },
            icon("plug"),
            h("div", { class: "txt" }, h("div", { class: "t", text: c.name }),
              h("div", { class: "s", text: [c.kindLabel, c.enabled ? "" : "off in Settings"].filter(Boolean).join(" · ") })),
            h("span", { class: "sp" }),
            switchEl({ on: st.draft.connections.includes(c.id), label: `Use ${c.name}`, onChange: (on) => {
              st.draft.connections = on ? [...new Set([...st.draft.connections, c.id])] : st.draft.connections.filter((id) => id !== c.id);
              touch();
            } })))
            : h("div", { class: "srow faint small", text: "No connections yet. Add one in Settings, Connections." })),
        h("p", { class: "ag-hint", text: "Tools that change things wait for your OK, as in chat." }));
    }

    function dockerGroup() {
      const d = st.draft;
      const words = (DOCKER_NETWORK.find((c) => c.value === d.dockerNetwork) ?? DOCKER_NETWORK[0]).words;
      return h("div", { class: "group", dataset: { group: "docker" } },
        h("h3", { text: "Internet in Docker" }),
        seg(DOCKER_NETWORK, d.dockerNetwork, (value) => { d.dockerNetwork = value; touch(); paintBody(); }, "Internet in Docker"),
        h("p", { class: "ag-hint", text: `${words} Builds work on a folder in the Vault or one of its folders, never elsewhere.` }));
    }

    function abilitiesTab() {
      const d = st.draft;
      const out = d.output;
      const outputs = [{ value: "none", label: "Only in the run" }, { value: "note", label: "A note in the Vault" }, { value: "draft", label: "An email draft" }];
      const outFields = [];
      if (out.kind === "note") {
        const folder = h("input", { class: "input", type: "text", placeholder: `Agents/${d.name || "Agent"}` });
        folder.value = out.folder || "";
        folder.addEventListener("input", () => { out.folder = folder.value; touch(); });
        outFields.push(field("Folder in the Vault", folder, "Each run saves a note named with the date and the task."));
      } else if (out.kind === "draft") {
        const to = h("input", { class: "input", type: "text", placeholder: "name@example.com" });
        to.value = (out.to || []).join(", ");
        to.addEventListener("input", () => { out.to = to.value.split(/[,;\s]+/).filter(Boolean); touch(); });
        outFields.push(field("To", to, data.services.mail === false ? "Mail is not set up yet." : "Leave it empty to fill it in later. A draft is never sent."));
      }
      return h("div", { class: "ag-form" },
        h("div", { class: "group" },
          h("h3", { text: "What it can use" }),
          h("div", { class: "card" }, (data.abilities ?? []).map(abilityRow))),
        d.abilities.folders ? foldersGroup() : null,
        d.abilities.connections ? connectionsGroup() : null,
        d.abilities.docker ? dockerGroup() : null,
        agentMemoryGroup(d, { agentId, onChange: touch }),
        h("div", { class: "group" },
          h("h3", { text: "Permission" }),
          seg([{ value: "auto", label: "Auto" }, { value: "ask", label: "Ask first" }], d.mode, (value) => { d.mode = value; touch(); paintBody(); }, "Permission"),
          h("p", { class: "ag-hint", text: `${MODE_WORDS[d.mode][1]}. Sending mail, invites and deletes always ask.` })),
        h("div", { class: "group" },
          h("h3", { text: "Where results go" }),
          seg(outputs, out.kind, (value) => { out.kind = value; touch(); paintBody(); }, "Where results go"),
          outFields));
    }

    function paintBody() {
      if (st.error && !st.draft) {
        mount(body, h("div", { class: "ag-form" }, errorLine(st.error)));
        return;
      }
      if (!st.draft) {
        mount(body, h("p", { class: "faint small ag-form", text: "Loading..." }));
        return;
      }
      mount(body, st.tab === "identity" ? identityTab() : abilitiesTab());
    }

    async function save() {
      if (!st.dirty || st.saving) return;
      st.saving = true;
      paintBar();
      const d = st.draft;
      try {
        const { agent } = await api.patch(`/api/agents/${encodeURIComponent(agentId)}`, {
          name: d.name, description: d.description, instructions: d.instructions, model: d.model, abilities: d.abilities,
          mode: d.mode, folders: d.folders, output: d.output, enabled: d.enabled, connections: d.connections,
          usesMemory: d.usesMemory, learns: d.learns, dockerNetwork: d.dockerNetwork,
        });
        st.agent = agent;
        st.draft = draftOf(agent);
        st.dirty = false;
        data.loaded = false;
        toast("Saved.");
      } catch (error) {
        toast(error.message);
      } finally {
        st.saving = false;
        paintBar();
        paintBody();
      }
    }

    function leave() {
      if (st.dirty && !window.confirm("Leave without saving your changes?")) return;
      st.dirty = false;
      location.hash = `#/agents/${encodeURIComponent(agentId)}`;
    }

    function draftOf(agent) {
      return {
        name: agent.name, description: agent.description, instructions: agent.instructions, model: agent.model,
        abilities: { ...agent.abilities }, mode: agent.mode, folders: [...agent.folders], enabled: agent.enabled,
        connections: [...(agent.connections ?? [])],
        output: { kind: agent.output.kind, folder: agent.output.folder, to: [...agent.output.to] },
        usesMemory: agent.usesMemory !== false, learns: Boolean(agent.learns), dockerNetwork: agent.dockerNetwork ?? "ask",
      };
    }

    saveBtn.addEventListener("click", save);
    const onKey = (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key === "s") {
        event.preventDefault();
        save();
      }
    };
    document.addEventListener("keydown", onKey);

    (async () => {
      try {
        if (!data.loaded) await loadLibrary();
        const { agent } = await api.get(`/api/agents/${encodeURIComponent(agentId)}`);
        st.agent = agent;
        st.draft = draftOf(agent);
      } catch (error) {
        st.error = error.message;
      }
      paintBar();
      paintBody();
      try {
        st.models = await api.get("/api/chat/models");
      } catch {
        st.models = { groups: [] };
      }
      if (st.tab === "identity" && st.draft) {
        const holder = body.querySelector(".ag-model")?.closest(".field");
        holder?.replaceWith(modelField("The same choices as the chat composer."));
      }
    })();
    paintBar();
    paintTabs();
    paintBody();
    return { el: node, dispose: () => document.removeEventListener("keydown", onKey) };
  }

  /* ---------- A run ---------- */

  function runScreen(agentId, runId) {
    const title = h("h1", { id: "view-title", text: "Run" });
    const chipHolder = h("span");
    const actions = h("span", { class: "ag-acts" });
    const view = runThread(runId, {
      onRun: (run) => {
        title.textContent = run.agentName;
        mount(chipHolder, statusChip(run.status));
        mount(actions, LIVE.has(run.status)
          ? h("button", { class: "btn sm", type: "button", onclick: () => stopRun(runId) }, icon("stop", { size: 14 }), "Stop")
          : h("button", { class: "btn sm", type: "button", onclick: () => againRun(runId) }, icon("refresh", { size: 14 }), "Run again"));
      },
    });
    const node = h("div", { class: "ag-screen" },
      h("header", { class: "bar" },
        h("a", { class: "icon-btn", href: `#/agents/${encodeURIComponent(agentId)}`, title: "Back to the agent", "aria-label": "Back to the agent" }, icon("back")),
        title, chipHolder, h("span", { class: "sp" }), actions),
      view.el);
    return { el: node, refresh: view.refresh, dispose: view.dispose };
  }

  /* ---------- Live updates ---------- */

  let liveTimer = 0;
  const offLive = store.on("live:agents", () => {
    clearTimeout(liveTimer);
    liveTimer = setTimeout(async () => {
      data.loaded = false;
      if (screen?.refresh) await screen.refresh();
      else await loadLibrary();
    }, 200);
  });

  show(route);
  return {
    el,
    update: (r) => show(r),
    dispose: () => {
      offLive();
      clearTimeout(liveTimer);
      screen?.dispose?.();
    },
  };
}
