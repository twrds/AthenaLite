/**
 * Home of Agents (#/agents): what needs you, what is working now, what
 * finished today, and the schedule.
 *
 * Drawn from GET /api/home (src/home.py). Needs you is the library's own list
 * (agents.js needsSection), answered in place. Working now has agent and
 * workflow runs together: a workflow row has a strip with one segment per
 * step and "Step 2 of 3 · Write the report", an agent row what it is doing
 * now; both tick their elapsed time and have Stop. The Schedule card lists
 * every schedule with a switch; + opens a popover form, the card's menu has
 * Pause all and Edit as cron. The `agents` live topic tells the page to look
 * again; while the form is open it waits until the form closes.
 */

import { api } from "../api.js";
import { clockTime, h, mount } from "../dom.js";
import { icon } from "../icons.js";
import { errorLine, seg, switchEl, toast } from "../ui.js";
import { needsSection } from "./agents.js";
import { proposalCard } from "./proposals.js";
import { vaultHash } from "./vault.js";

const LIVE = new Set(["working", "needs_you"]);
const DAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const STEP_WORDS = { done: "done", working: "working", needs_you: "waiting for you", failed: "failed", stopped: "stopped", skipped: "skipped", waiting: "not started" };
const OUTCOME = { done: "Done", failed: "Failed", stopped: "Stopped", interrupted: "Interrupted" };

/** "2 working now. 1 needs you." */
export function headSentence(working, needs) {
  const now = working ? `${working} working now.` : "Nothing working right now.";
  return needs ? `${now} ${needs} ${needs === 1 ? "needs" : "need"} you.` : now;
}

/** "0:48", "2:14", "1:05:09". */
export function elapsed(ms) {
  const s = Math.max(0, Math.floor((Number(ms) || 0) / 1000));
  const two = (n) => String(n).padStart(2, "0");
  const hours = Math.floor(s / 3600);
  const minutes = Math.floor((s % 3600) / 60);
  return hours ? `${hours}:${two(minutes)}:${two(s % 60)}` : `${minutes}:${two(s % 60)}`;
}

/** "Step 2 of 3 · Write the report", with what it does now when that is known. */
export function stepLine(run) {
  const steps = run.steps ?? [];
  const current = run.current;
  if (!current) {
    const done = steps.filter((s) => s.status === "done").length;
    return `${done} of ${steps.length} ${steps.length === 1 ? "step" : "steps"} done`;
  }
  return [`Step ${current.index} of ${steps.length || current.index}`, current.label, current.now].filter(Boolean).join(" · ");
}

/** One segment per step, in order. */
export function stepStrip(steps = []) {
  return h("span", {
    class: "hm-strip", role: "img",
    "aria-label": steps.map((s, i) => `Step ${i + 1}, ${s.label}: ${STEP_WORDS[s.status] ?? "not started"}`).join(". "),
  }, steps.map((s) => h("i", { class: `hm-seg ${STEP_WORDS[s.status] ? s.status : "waiting"}`, title: `${s.label}: ${STEP_WORDS[s.status] ?? "not started"}` })));
}

/* ---------- Schedule words and the form's draft ---------- */

const at = (time) => {
  const [hour, minute] = String(time || "08:00").split(":").map(Number);
  return clockTime(new Date(2026, 0, 5, hour || 0, minute || 0).getTime());
};

const ordinal = (n) => `${n}${n % 100 >= 11 && n % 100 <= 13 ? "th" : { 1: "st", 2: "nd", 3: "rd" }[n % 10] ?? "th"}`;

/** A schedule as the form holds it. `asCron` when its cron is not one of the choices. */
export function draftOf(s = null, targets = { agents: [], workflows: [] }) {
  const first = targets.agents?.[0] ? `agent:${targets.agents[0].id}` : targets.workflows?.[0] ? `workflow:${targets.workflows[0].id}` : "";
  const base = {
    id: s?.id ?? null, name: s?.ownName ?? "", target: s?.target?.id ? `${s.target.kind}:${s.target.id}` : first, when: "weekdays", time: "08:00", day: 1, date: 1,
    cron: s?.cron ?? "", asCron: false, words: s?.words ?? "", after: s?.after?.id ? `${s.after.kind}:${s.after.id}` : "", task: s?.task ?? "",
    output: s?.output ?? "own", enabled: s ? Boolean(s.enabled) : true,
  };
  if (!s) return base;
  if (s.trigger === "mail" || s.trigger === "run") return { ...base, when: s.trigger };
  const m = /^(\d{1,2}) (\d{1,2}) (\*|\d{1,2}) \* (\*|1-5|[0-6])$/.exec(String(s.cron || "").trim());
  if (!m || Number(m[1]) > 59 || Number(m[2]) > 23) return { ...base, when: "daily", asCron: true };
  const time = `${m[2].padStart(2, "0")}:${m[1].padStart(2, "0")}`;
  if (m[3] === "*" && m[4] === "*") return { ...base, when: "daily", time };
  if (m[3] === "*" && m[4] === "1-5") return { ...base, when: "weekdays", time };
  if (m[3] === "*") return { ...base, when: "weekly", time, day: Number(m[4]) };
  if (m[4] === "*" && Number(m[3]) >= 1 && Number(m[3]) <= 28) return { ...base, when: "monthly", time, date: Number(m[3]) };
  return { ...base, when: "daily", asCron: true };
}

/** The cron for a draft's When, time, day and date. */
export function cronOf(draft) {
  if (draft.asCron) return String(draft.cron || "").trim();
  const [hour, minute] = String(draft.time || "08:00").split(":").map(Number);
  const hm = `${minute || 0} ${hour || 0}`;
  if (draft.when === "monthly") return `${hm} ${draft.date || 1} * *`;
  if (draft.when === "weekly") return `${hm} * * ${Number(draft.day) || 0}`;
  if (draft.when === "weekdays") return `${hm} * * 1-5`;
  return `${hm} * * *`;
}

/** "Every day at 08:00", "Weekdays at 09:00", "Mondays at 07:00", "On the 1st of each month at 06:00". */
export function whenText(s) {
  if (s.trigger !== "time") return s.when;
  const d = draftOf(s);
  if (d.asCron) return `Cron: ${s.cron}`;
  if (d.when === "daily") return `Every day at ${at(d.time)}`;
  if (d.when === "weekdays") return `Weekdays at ${at(d.time)}`;
  if (d.when === "weekly") return `${DAY_NAMES[d.day]}s at ${at(d.time)}`;
  return `On the ${ordinal(d.date)} of each month at ${at(d.time)}`;
}

/** "in 5 minutes", "today at 18:00", "tomorrow at 08:00", "Saturday at 07:00", "June 9 at 08:00". */
export function nextWords(ms, now = Date.now()) {
  const minutes = Math.round((ms - now) / 60000);
  if (minutes < 60) return minutes <= 1 ? "in a minute" : `in ${minutes} minutes`;
  const start = (t) => { const d = new Date(t); return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime(); };
  const days = Math.round((start(ms) - start(now)) / 86_400_000);
  if (days === 0) return `today at ${clockTime(ms)}`;
  if (days === 1) return `tomorrow at ${clockTime(ms)}`;
  if (days < 7) return `${DAY_NAMES[new Date(ms).getDay()]} at ${clockTime(ms)}`;
  return `${new Date(ms).toLocaleDateString("en-US", { month: "long", day: "numeric" })} at ${clockTime(ms)}`;
}

/** The body POST and PATCH /api/schedules take. */
export function payloadOf(draft) {
  const [kind, id] = String(draft.target || ":").split(":");
  const trigger = draft.when === "mail" || draft.when === "run" ? draft.when : "time";
  const [afterKind, afterId] = String(draft.after || ":").split(":");
  return {
    name: draft.name.trim(), target: { kind, id }, trigger, cron: trigger === "time" ? cronOf(draft) : "", words: trigger === "mail" ? draft.words.trim() : "",
    after: trigger === "run" ? { kind: afterKind, id: afterId } : null, task: draft.task.trim(), output: draft.output, enabled: draft.enabled,
  };
}

const WHEN = [
  ["daily", "Every day"],
  ["weekdays", "Weekdays"],
  ["weekly", "One day a week"],
  ["monthly", "Once a month"],
  ["mail", "An email arrives"],
  ["run", "A run finishes"],
];

/* ---------- The page ---------- */

function runHash(run) {
  return run.kind === "workflow"
    ? `#/agents/workflows/${encodeURIComponent(run.workflowId)}/run/${encodeURIComponent(run.id)}`
    : `#/agents/${encodeURIComponent(run.agentId)}/run/${encodeURIComponent(run.id)}`;
}

export function homeScreen() {
  const st = { data: null, error: "", formOpen: false, missed: false, menu: false, form: null };
  const inner = h("div", { class: "hm" });
  const node = h("div", { class: "page hm-page" }, inner);
  let ticker = 0;
  let disposed = false;
  let closeForm = null;

  async function load() {
    try {
      st.data = await api.get("/api/home");
      st.error = "";
    } catch (error) {
      st.error = error.message;
    }
  }

  function paint() {
    if (disposed) return;
    const data = st.data;
    if (!data) {
      mount(inner, st.error ? errorLine(st.error) : h("p", { class: "faint small", text: "Loading..." }));
      return;
    }
    const working = data.working ?? [];
    const needs = data.needs ?? [];
    const proposals = data.proposals ?? [];
    mount(inner,
      h("header", { class: "hm-head" },
        h("div", { class: "hm-head-text" },
          h("h1", { class: "title", id: "view-title", text: "Agents and workflows" }),
          h("p", { class: "lede hm-sentence", text: headSentence(working.length, needs.length + proposals.length) })),
        h("a", { class: "btn", href: "#/agents/library" }, h("span", { text: "All agents and workflows" }), icon("chevron", { size: 14 }))),
      st.error ? errorLine(st.error) : null,
      h("div", { class: "hm-grid" },
        h("div", { class: "hm-main" },
          needs.length || proposals.length ? needsSection(needs, {
            onDone: (runId) => { st.data.needs = st.data.needs.filter((n) => n.runId !== runId); paint(); },
            onError: () => refresh(),
            // What Claude Desktop made or changed comes first: nothing of it runs until answered here.
            first: proposals.map((p) => proposalCard(p, {
              // The agents live topic brings the rest (a schedule switched on, the library).
              onDone: (id) => { st.data.proposals = (st.data.proposals ?? []).filter((x) => x.id !== id); paint(); },
              onError: () => refresh(),
            })),
          }) : null,
          workingSection(working, data),
          finishedSection(data.finished ?? [])),
        h("div", { class: "hm-side" }, scheduleCard(data), st.form)));
    tick();
  }

  /* Working now */

  function workingSection(working, data) {
    const ranEver = working.length || (data.finished ?? []).length;
    return h("section", { class: "ag-sect hm-working", "aria-labelledby": "hm-working-h" },
      h("h3", { id: "hm-working-h", text: "Working now" }),
      working.length ? h("div", { class: "card hm-rows" }, working.map(runRow))
        : h("p", { class: "faint small hm-quiet", text: ranEver ? "Runs show here while they work." : "Nothing has run yet. Start an agent or a workflow from the library." }));
  }

  function runRow(run) {
    const flow = run.kind === "workflow";
    const by = { schedule: " · on a schedule", claude: " · started by Claude" }[run.startedBy] ?? "";
    const kind = `${flow ? "Workflow" : "Agent"}${by}`;
    const now = flow
      ? h("span", { class: "hm-now" }, stepStrip(run.steps), h("span", { class: "hm-now-text", text: stepLine(run) }))
      : h("span", { class: "hm-now" }, h("span", { class: `dot${run.status === "needs_you" ? " hm-dot-wait" : ""}`, "aria-hidden": "true" }),
        h("span", { class: "hm-now-text", text: run.now || "Working" }));
    return h("div", { class: "hm-run", dataset: { run: run.id, kind: run.kind } },
      h("a", { class: "hm-run-link", href: runHash(run), "aria-label": `${run.name}, open the run` },
        h("span", { class: "hm-ava", "aria-hidden": "true" }, icon(flow ? "branch" : "agents", { size: 15 })),
        h("span", { class: "hm-run-text" },
          h("span", { class: "hm-run-name" }, h("span", { class: "hm-name", text: run.name }), h("span", { class: "faint small", text: kind })),
          h("span", { class: "hm-task", text: String(run.task || "").split("\n")[0] }),
          now)),
      h("span", { class: "hm-elapsed mono faint", dataset: { since: String(run.createdAt || "") }, text: run.createdAt ? elapsed(Date.now() - run.createdAt) : "" }),
      h("button", { class: "btn sm ghost", type: "button", "aria-label": `Stop ${run.name}`, onclick: () => stop(run) }, icon("stop", { size: 14 }), "Stop"));
  }

  async function stop(run) {
    try {
      await api.post(run.kind === "workflow" ? `/api/workflows/runs/${encodeURIComponent(run.id)}/stop` : `/api/agents/runs/${encodeURIComponent(run.id)}/stop`, {});
      toast("Stopping...");
      await refresh();
    } catch (error) {
      toast(error.message);
    }
  }

  function tick() {
    for (const el of inner.querySelectorAll(".hm-elapsed[data-since]")) {
      const since = Number(el.dataset.since);
      if (since) el.textContent = elapsed(Date.now() - since);
    }
  }

  /* Finished today */

  function finishedSection(finished) {
    return h("section", { class: "ag-sect hm-finished", "aria-labelledby": "hm-finished-h" },
      h("h3", { id: "hm-finished-h", text: "Finished today" }),
      finished.length ? h("div", { class: "card hm-rows" }, finished.map(doneRow))
        : h("p", { class: "faint small hm-quiet", text: "Nothing has finished yet today." }));
  }

  function doneRow(item) {
    const outcome = OUTCOME[item.status] ?? "Ended";
    const mark = { done: "check", failed: "alert", stopped: "stop", interrupted: "clock" }[item.status] ?? "dash";
    const made = item.made;
    const link = made?.kind === "note" ? h("a", { class: "btn sm ghost", href: vaultHash(made.rel), text: made.label, title: made.display || null })
      : made?.kind === "mail" ? h("a", { class: "btn sm ghost", href: "#/mail", text: made.label })
        : h("a", { class: "btn sm ghost", href: runHash(item), text: item.status === "failed" || item.status === "interrupted" ? "See why" : "Open the run" });
    const line = item.status === "failed" && item.error ? item.error : String(item.task || "").split("\n")[0];
    return h("div", { class: `hm-done${item.status === "done" ? "" : " off"}`, dataset: { run: item.id } },
      h("span", { class: "hm-mark", role: "img", "aria-label": outcome }, icon(mark, { size: 15 })),
      h("a", { class: "hm-done-text", href: runHash(item) },
        h("span", { class: "hm-name", text: item.name }),
        h("span", { class: "hm-task", text: line })),
      h("span", { class: "mono faint hm-time", text: item.endedAt ? clockTime(item.endedAt) : "" }),
      link);
  }

  /* The Schedule card */

  function scheduleCard(data) {
    const sched = data.schedule ?? { schedules: [], paused: false, next: null };
    const add = h("button", { class: "icon-btn", type: "button", title: "Add to the schedule", "aria-label": "Add to the schedule", "aria-haspopup": "dialog" }, icon("plus"));
    add.addEventListener("click", (event) => { event.stopPropagation(); openForm(null); });
    const more = h("button", { class: "icon-btn", type: "button", title: "More", "aria-label": "More for the schedule", "aria-haspopup": "menu",
      "aria-expanded": String(st.menu) }, icon("more"));
    more.addEventListener("click", (event) => { event.stopPropagation(); st.menu = !st.menu; paint(); });
    const menu = st.menu ? h("div", { class: "menu right", role: "menu", "aria-label": "More for the schedule", onclick: (event) => event.stopPropagation() },
      h("button", { class: "menu-item", type: "button", role: "menuitem", onclick: () => { st.menu = false; setPaused(!sched.paused); } },
        icon(sched.paused ? "play" : "stop", { size: 14 }), sched.paused ? "Resume all" : "Pause all"),
      h("button", { class: "menu-item", type: "button", role: "menuitem", onclick: () => { st.menu = false; paint(); openForm(null, { cron: true }); } },
        icon("pen", { size: 14 }), "Edit as cron")) : null;
    const rows = sched.schedules ?? [];
    return h("section", { class: "card hm-sched", "aria-labelledby": "hm-sched-h" },
      h("div", { class: "hm-sched-head" },
        h("h3", { id: "hm-sched-h", text: "Schedule" }), h("span", { class: "sp" }), add, h("div", { class: "menu-wrap" }, more, menu)),
      sched.paused ? h("div", { class: "hm-paused", role: "status" },
        h("span", { text: "Paused. Nothing runs on its own until you resume." }),
        h("button", { class: "btn sm", type: "button", text: "Resume", onclick: () => setPaused(false) })) : null,
      rows.length ? h("div", { class: "hm-srows" }, rows.map(scheduleRow))
        : h("p", { class: "faint small hm-quiet", text: "Nothing runs on its own yet. Press + to run an agent or a workflow at a time, or when an email arrives." }),
      sched.next ? h("p", { class: "faint small hm-next", text: `Next: ${sched.next.name}, ${nextWords(sched.next.at)}` }) : null);
  }

  function scheduleRow(s) {
    const note = s.proposed ? "Proposed by Claude. It stays off until you turn it on under Needs you."
      : s.lastStatus && s.lastStatus !== "Started" ? s.lastStatus : "";
    const body = h("button", { class: "hm-sbody", type: "button", "aria-label": `Edit ${s.name}`, "aria-haspopup": "dialog" },
      h("span", { class: "hm-sname", text: s.name }),
      h("span", { class: "hm-swhen", text: s.name === s.target.name ? whenText(s) : `${whenText(s)} · ${s.target.name}` }),
      note ? h("span", { class: "hm-snote", text: note }) : null);
    body.addEventListener("click", (event) => { event.stopPropagation(); openForm(s); });
    return h("div", { class: `hm-srow${s.enabled ? "" : " off"}`, dataset: { schedule: s.id } },
      body,
      switchEl({ on: s.enabled, label: `${s.name} is on`, onChange: async (on) => { await api.patch(`/api/schedules/${encodeURIComponent(s.id)}`, { enabled: on }); refresh(); } }));
  }

  async function setPaused(paused) {
    try {
      await api.post("/api/schedules/pause", { paused });
      toast(paused ? "Everything on the schedule is paused." : "The schedule runs again.");
    } catch (error) {
      toast(error.message);
    }
    await refresh();
  }

  /* The form */

  function openForm(existing, { cron = false } = {}) {
    closeForm?.();
    const targets = st.data?.targets ?? { agents: [], workflows: [] };
    const draft = draftOf(existing, targets);
    if (cron) {
      draft.asCron = true;
      draft.cron = draft.cron || cronOf({ ...draft, asCron: false });
    }
    const form = h("form", { class: "hm-pop", role: "dialog", "aria-label": existing ? `Edit ${existing.name}` : "Add to the schedule", novalidate: true });
    const all = [...targets.agents.map((a) => ({ ...a, kind: "agent" })), ...targets.workflows.map((f) => ({ ...f, kind: "workflow" }))];
    const find = (key) => all.find((t) => `${t.kind}:${t.id}` === key);

    const pick = (key, label, skip = "") => {
      const select = h("select", { class: "input", "aria-label": label });
      for (const [kind, group] of [["agent", "Agents"], ["workflow", "Workflows"]]) {
        const items = all.filter((t) => t.kind === kind && `${t.kind}:${t.id}` !== skip);
        if (items.length) select.append(h("optgroup", { label: group }, items.map((t) => h("option", { value: `${t.kind}:${t.id}`, text: t.enabled ? t.name : `${t.name} (off)` }))));
      }
      select.value = draft[key];
      if (select.value !== draft[key]) draft[key] = select.value;
      select.addEventListener("change", () => { draft[key] = select.value; draw(); });
      return select;
    };

    const field = (label, control, hint = "") => h("label", { class: "field" }, h("span", { text: label }), control, hint ? h("span", { class: "ag-hint", text: hint }) : null);

    function timeInput() {
      const input = h("input", { class: "input hm-timein", type: "time", value: draft.time, "aria-label": "Time" });
      input.addEventListener("change", () => { if (input.value) draft.time = input.value; });
      return input;
    }

    function whenDetail() {
      if (draft.asCron) {
        const input = h("input", { class: "input mono", type: "text", value: draft.cron, placeholder: "0 8 * * 1-5", "aria-label": "Cron", spellcheck: "false" });
        const echo = h("span", { class: "ag-hint hm-echo" });
        const say = () => {
          const d = draftOf({ trigger: "time", cron: input.value });
          echo.textContent = !input.value.trim() ? "Minute, hour, day of the month, month, day of the week."
            : d.asCron ? "Used as written, in this computer's time." : whenText({ trigger: "time", cron: input.value });
        };
        input.addEventListener("input", () => { draft.cron = input.value; say(); });
        say();
        return h("div", { class: "hm-detail cron" }, input, echo);
      }
      if (draft.when === "mail") {
        const input = h("input", { class: "input", type: "text", value: draft.words, placeholder: "invoice, order", "aria-label": "Only when it mentions" });
        input.addEventListener("input", () => { draft.words = input.value; });
        return h("div", { class: "hm-detail col" }, field("Only when it mentions", input, "Any of these words. Leave it empty for every email."),
          st.data?.mail === false ? h("span", { class: "ag-hint", text: "Mail is not set up yet." }) : null);
      }
      if (draft.when === "run") {
        return h("div", { class: "hm-detail col" }, field("After", pick("after", "After", draft.target), "When a run of it finishes well, this one starts with its answer."));
      }
      if (draft.when === "weekly") {
        const day = h("select", { class: "input", "aria-label": "Day" }, [1, 2, 3, 4, 5, 6, 0].map((d) => h("option", { value: String(d), text: DAY_NAMES[d] })));
        day.value = String(draft.day);
        day.addEventListener("change", () => { draft.day = Number(day.value); });
        return h("div", { class: "hm-detail" }, h("span", { text: "On" }), day, h("span", { text: "at" }), timeInput());
      }
      if (draft.when === "monthly") {
        const date = h("select", { class: "input", "aria-label": "Day of the month" }, Array.from({ length: 28 }, (_, i) => h("option", { value: String(i + 1), text: ordinal(i + 1) })));
        date.value = String(draft.date);
        date.addEventListener("change", () => { draft.date = Number(date.value); });
        return h("div", { class: "hm-detail" }, h("span", { text: "On the" }), date, h("span", { text: "at" }), timeInput());
      }
      return h("div", { class: "hm-detail" }, h("span", { text: "At" }), timeInput());
    }

    function draw() {
      if (!all.length) {
        mount(form, h("p", { class: "hm-pop-title", text: "Add to the schedule" }),
          h("p", { class: "faint small", text: "Make an agent or a workflow first." }),
          h("div", { class: "acts" }, h("button", { class: "btn sm ghost", type: "button", text: "Cancel", onclick: () => close() }),
            h("a", { class: "btn sm primary", href: "#/agents/library", text: "Open the library" })));
        return;
      }
      if (!draft.target || !find(draft.target)) draft.target = `${all[0].kind}:${all[0].id}`;
      if (draft.when === "run" && (!draft.after || draft.after === draft.target)) draft.after = all.map((t) => `${t.kind}:${t.id}`).find((k) => k !== draft.target) ?? "";
      const chips = h("div", { class: "hm-chips", role: "group", "aria-label": "When" },
        WHEN.map(([key, label]) => h("button", {
          class: "hm-chip", type: "button", "aria-pressed": String(!draft.asCron && draft.when === key), dataset: { when: key }, text: label,
          onclick: () => { draft.when = key; draft.asCron = false; draw(); },
        })));
      const timed = !["mail", "run"].includes(draft.when) || draft.asCron;
      const cronLink = timed ? h("button", {
        class: "hm-link", type: "button", text: draft.asCron ? "Back to days and times" : "Edit as cron",
        onclick: () => {
          if (draft.asCron) {
            const back = draftOf({ trigger: "time", cron: draft.cron });
            if (back.asCron) { toast("That cron is not one of these choices, so it stays as written."); return; }
            Object.assign(draft, { when: back.when, time: back.time, day: back.day, date: back.date, asCron: false });
          } else {
            draft.cron = cronOf(draft);
            draft.asCron = true;
          }
          draw();
        },
      }) : null;
      const task = h("textarea", { class: "input ag-task", rows: "3", placeholder: "Sum up this week's notes in Projects.", "aria-label": "What it should work on" });
      task.value = draft.task;
      task.addEventListener("input", () => { draft.task = task.value; });
      const name = h("input", { class: "input", type: "text", value: draft.name, placeholder: find(draft.target)?.name ?? "", "aria-label": "Name" });
      name.addEventListener("input", () => { draft.name = name.value; });
      const target = find(draft.target);
      mount(form,
        h("p", { class: "hm-pop-title", text: existing ? `Edit ${existing.name}` : "Add to the schedule" }),
        field("Run", pick("target", "Run")),
        h("div", { class: "field" }, h("span", { text: "When" }), draft.asCron ? null : chips, whenDetail(), cronLink),
        field("What it should work on", task, "Its whole task, so it makes sense on its own."),
        h("div", { class: "field" }, h("span", { text: "Where results go" }),
          seg([{ value: "own", label: "As it says" }, { value: "note", label: "A note in the Vault" }], draft.output, (value) => { draft.output = value; draw(); }, "Where results go"),
          h("span", { class: "ag-hint hm-out-hint", text: draft.output === "own" ? `${target?.results ?? "As it says"}.` : "Each run saves its answer as a note in the Vault." })),
        field("Name", name, "Optional."),
        h("p", { class: "ag-hint", text: "Steps that need your OK wait under Needs you." }),
        h("div", { class: "acts" },
          existing ? h("button", { class: "btn sm ghost", type: "button", text: "Run now", onclick: () => runNow(existing) }) : null,
          existing ? h("button", { class: "btn sm ghost", type: "button", text: "Delete", onclick: () => remove(existing) }) : null,
          h("span", { class: "sp" }),
          h("button", { class: "btn sm", type: "button", text: "Cancel", onclick: () => close() }),
          h("button", { class: "btn sm primary", type: "submit", text: existing ? "Save" : "Add" })));
    }

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const body = payloadOf(draft);
      if (!body.task) { toast("Say what it should work on."); return; }
      try {
        if (existing) await api.patch(`/api/schedules/${encodeURIComponent(existing.id)}`, body);
        else await api.post("/api/schedules", body);
        toast(existing ? "Saved." : "Added to the schedule.");
        close();
        await refresh();
      } catch (error) {
        toast(error.message);
      }
    });
    form.addEventListener("click", (event) => event.stopPropagation());
    form.addEventListener("keydown", (event) => { if (event.key === "Escape") { event.preventDefault(); close(); } });

    async function runNow(s) {
      try {
        await api.post(`/api/schedules/${encodeURIComponent(s.id)}/run`, {});
        toast(`${s.name} started.`);
        close();
        await refresh();
      } catch (error) {
        toast(error.message);
      }
    }

    async function remove(s) {
      if (!window.confirm(`Delete ${s.name} from the schedule? Runs it started stay.`)) return;
      try {
        await api.del(`/api/schedules/${encodeURIComponent(s.id)}`);
        close();
        await refresh();
      } catch (error) {
        toast(error.message);
      }
    }

    const onDoc = () => close();
    function close() {
      document.removeEventListener("click", onDoc);
      form.remove();
      st.formOpen = false;
      st.form = null;
      closeForm = null;
      if (st.missed) { st.missed = false; refresh(); }
    }
    closeForm = close;
    draw();
    inner.querySelector(".hm-side")?.append(form);
    st.form = form;
    st.formOpen = true;
    document.addEventListener("click", onDoc);
    setTimeout(() => form.querySelector("select, textarea, input")?.focus(), 0);
  }

  async function refresh() {
    if (disposed) return;
    if (st.formOpen) { st.missed = true; return; }
    await load();
    if (!st.formOpen) paint();
  }

  const onDocMenu = (event) => {
    if (st.menu && !event.target.closest?.(".hm-sched .menu-wrap")) { st.menu = false; paint(); }
  };
  document.addEventListener("click", onDocMenu);
  ticker = setInterval(tick, 1000);
  paint();
  load().then(paint);
  return {
    el: node,
    refresh,
    dispose: () => {
      disposed = true;
      clearInterval(ticker);
      closeForm?.();
      document.removeEventListener("click", onDocMenu);
    },
  };
}
