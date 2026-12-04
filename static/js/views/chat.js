/**
 * Chat: one conversation, the composer, and the answer as it streams.
 *
 * Route: #/chat (a new chat, made on the first message) or #/chat/<id>.
 * An answer keeps streaming when you switch to another chat or area: running
 * turns live in `active` and the view re-attaches when it comes back.
 *
 * `renderChat(route, {docked: true, appId, ...})` is the same chat docked
 * beside an app (views/apps.js): no top bar, the URL left alone, and a new
 * chat made on the first message belongs to that app. An answer that made or
 * changed an app says so under it, with Open app and Undo this change.
 */

import { api, streamSSE } from "../api.js";
import { clockTime, dayLabel, fullDateTime, h, mount } from "../dom.js";
import { icon } from "../icons.js";
import { composerBox } from "../composerbox.js";
import { renderMarkdown } from "../markdown.js";
import { mentionPalette } from "../mention.js";
import * as native from "../native.js";
import { workflowCard } from "./flowrun.js";
import * as store from "../store.js";
import { errorLine, toast } from "../ui.js";
import { modelMenu, modelName, recentModels, rememberModel } from "../modelmenu.js";
import * as reasoning from "../reasoning.js";
import { memoryLines } from "./memory.js";
import { menuButton, wantPhone } from "../phone/shell.js";
import { answerSheet, modelSheet, plusSheet } from "../phone/chatsheets.js";

/** sessionId -> {messages, running, stream, listeners:Set} */
const active = new Map();
/** Model chosen before the chat exists. */
let pendingModel = null;
/** Where a new chat's draft is kept until it is sent (`draft` in renderChat). */
export const DRAFT_KEY = "athena-lite-new-chat-draft";

/* ---------- Session list (for the rail) ---------- */

export async function loadSessions() {
  try {
    const { sessions } = await api.get("/api/chat/sessions");
    store.state.chats = sessions;
    store.emit("chats", sessions);
  } catch {
    /* the rail keeps its list */
  }
}

/* ---------- Pieces of an answer ---------- */

const STEP_ICON = { done: "check", failed: "close", skipped: "dash" };

function stepLead(status) {
  return status === "running" ? h("span", { class: "spin", "aria-hidden": "true" }) : icon(STEP_ICON[status] ?? "check", { size: 14 });
}

function stepRow(step) {
  return h("div", { class: `step step-${step.status}` }, stepLead(step.status), h("span", { text: step.label }));
}

/** Helpers opened by hand, by step id, so they stay open when the answer is drawn again. */
const openHelpers = new Set();

/**
 * A helper (src/helpers.py) is one row with its own steps beneath it. While it
 * works they show as they happen; when it is done they fold into one line with
 * a count, and a click opens them again.
 */
function helperRow(step, inner) {
  const running = step.status === "running";
  const open = running || openHelpers.has(step.id);
  const box = h("div", { class: `step-helper step-${step.status}`, dataset: { open: String(open) } });
  const count = running || step.count === undefined ? null
    : h("span", { class: "count", text: ` · ${step.count} ${step.count === 1 ? "step" : "steps"}` });
  const head = h(running ? "div" : "button", {
    class: "helper-head", type: running ? null : "button", "aria-expanded": running ? null : String(open),
    onclick: running ? null : () => {
      const now = box.dataset.open !== "true";
      if (now) openHelpers.add(step.id);
      else openHelpers.delete(step.id);
      box.dataset.open = String(now);
      head.setAttribute("aria-expanded", String(now));
    },
  }, stepLead(step.status), h("span", { class: "label", text: step.label }), count, running ? null : icon("chevron", { size: 12 }));
  box.append(head);
  if (inner.length) box.append(h("div", { class: "helper-steps" }, inner.map(stepRow)));
  return box;
}

/** An answer's steps, a helper's own beneath it. */
export function stepList(steps = []) {
  const ids = new Set(steps.map((s) => s.id));
  const top = steps.filter((s) => !s.parent || !ids.has(s.parent));
  return h("div", { class: "steps" },
    top.map((s) => (s.tool === "helper" ? helperRow(s, steps.filter((c) => c.parent === s.id)) : stepRow(s))));
}

function fileCard(file, sessionId) {
  const call = async (what) => {
    try {
      await api.post(`/api/chat/files/${what}`, { path: file.path, sessionId });
    } catch (error) {
      toast(error.message);
    }
  };
  return h("div", { class: "aicard file-card" },
    h("span", { class: "fileicon", text: (file.kind || "file").slice(0, 4).toUpperCase() }),
    h("div", { class: "file-meta" },
      h("div", { class: "file-name", text: file.name }),
      h("div", { class: "faint small", text: [file.display, file.summary].filter(Boolean).join(" · ") })),
    // On another device, Open and Show in folder would act on the computer Project Athena runs on.
    store.remote()
      ? h("a", { class: "btn sm", download: file.name, text: "Download",
        href: `/api/chat/files/download?path=${encodeURIComponent(file.path)}${sessionId ? `&sessionId=${encodeURIComponent(sessionId)}` : ""}` })
      : h("button", { class: "btn sm", type: "button", text: "Open", onclick: () => call("open") }),
    store.remote() ? null : h("button", { class: "btn sm ghost", type: "button", text: "Show in folder", onclick: () => call("reveal") }));
}

function hostOf(url) {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return "";
  }
}

/** "Searched rtings.com and 21 others": one line that opens to the pages an answer read. */
export function sourcesSummary(sources) {
  const first = sources.map((s) => hostOf(s.url)).find(Boolean) || "the web";
  const others = sources.length - 1;
  return others <= 0 ? `Searched ${first}` : `Searched ${first} and ${others} ${others === 1 ? "other" : "others"}`;
}

function sourceChips(sources) {
  // Each keeps its number (an answer may cite [3]); a page read twice is listed once.
  const seen = new Set();
  const unique = sources.map((s, i) => ({ ...s, n: i + 1 })).filter((s) => s.url && !seen.has(s.url) && seen.add(s.url));
  if (!unique.length) return null;
  return h("details", { class: "sources" },
    h("summary", { text: sourcesSummary(unique) }),
    h("div", { class: "sources-list" }, unique.map((s) => h("a", {
      class: "src", href: s.url, target: "_blank", rel: "noopener noreferrer", title: s.url,
    }, h("b", { text: String(s.n) }), s.title || s.url))));
}

function guardCard(confirm, onAnswer) {
  return h("div", { class: "guard", role: "group", "aria-label": confirm.title },
    h("div", { class: "guard-title" }, icon("shield"), h("span", { text: confirm.title })),
    confirm.detail ? h("div", { class: "guard-detail", text: confirm.detail }) : null,
    confirm.answered === undefined
      ? h("div", { class: "acts" },
        h("button", { class: "btn primary sm", type: "button", text: "Allow", onclick: () => onAnswer(true) }),
        h("button", { class: "btn sm", type: "button", text: "Don't allow", onclick: () => onAnswer(false) }))
      : h("div", { class: "faint small", text: confirm.answered ? "Allowed." : "Not allowed." }));
}

function copyButton(getText) {
  return h("button", {
    class: "icon-btn", type: "button", title: "Copy", "aria-label": "Copy answer",
    onclick: async () => {
      try {
        await navigator.clipboard.writeText(getText());
        toast("Copied.");
      } catch {
        toast("Could not copy.");
      }
    },
  }, icon("copy"));
}

/** The small time under a message, with the full date and time on hover. */
function stamp(ms) {
  if (!ms) return null;
  return h("time", { class: "msg-time", datetime: new Date(ms).toISOString(), title: fullDateTime(ms), text: clockTime(ms) });
}

function dayDivider(ms) {
  const label = dayLabel(ms);
  return h("div", { class: "day-divider", role: "separator", "aria-label": label }, h("span", { text: label }));
}

/** The icon for what an @ mention names. */
const REF_ICON = { file: "file", mail: "mail", chat: "chat", workflow: "branch" };

function refChip(ref, onRemove = null) {
  return h("span", { class: `chip ref-chip${ref.kind === "workflow" ? " ref-workflow" : ""}${ref.missing ? " gone" : ""}`, title: ref.missing ? `${ref.label}, no longer there` : (ref.detail || ref.label) },
    icon(REF_ICON[ref.kind] ?? "file", { size: 13 }), h("span", { class: "chip-label", text: ref.label }),
    onRemove ? h("button", { type: "button", "aria-label": `Remove ${ref.label}`, onclick: onRemove }, icon("close", { size: 11 })) : null);
}

function renderUser(message) {
  const chips = [
    ...(message.attachments ?? []).map((a) => h("span", { class: "chip", title: a.display }, icon("file", { size: 13 }), a.name)),
    ...(message.references ?? []).map((r) => refChip(r)),
  ];
  return h("div", { class: "msg-user", dataset: message.id ? { id: message.id } : null },
    chips.length ? h("div", { class: "chips" }, chips) : null,
    // Written formatted (lists, tables, code), shown formatted. Never as answer cards.
    message.text ? h("div", { class: "bubble md" }, ...renderMarkdown(message.text, { cards: false }).childNodes) : null,
    stamp(message.at));
}

const APP_CHANGES = { created: "Made", page: "Changed the page of", data: "Saved data for" };

/** "Made Books", "Changed the page of Sales": what one answer did to one app. */
export function appChangeText(item) {
  const changes = item.changes ?? [item.change];
  const verb = changes.includes("created") ? APP_CHANGES.created : changes.includes("page") ? APP_CHANGES.page : APP_CHANGES.data;
  return `${verb} ${item.name || item.app}`;
}

/** The line under an answer that made or changed an app. `here` is the app the chat is docked beside. */
export function appLine(item, { here = "" } = {}) {
  const line = h("div", { class: "change-line" }, icon(item.changes?.includes("created") ? "apps" : "pen", { size: 14 }),
    h("span", { text: item.undone ? `${appChangeText(item)}. Undone.` : appChangeText(item) }), h("span", { class: "sp" }));
  if (String(here).toLowerCase() !== String(item.app).toLowerCase()) {
    line.append(h("a", { class: "linkbtn", href: `#/apps/${encodeURIComponent(item.app)}`, text: "Open app" }));
  }
  const undoable = !item.undone && item.key && (item.changes ?? [item.change]).includes("page") && !(item.changes ?? []).includes("created");
  if (undoable) {
    line.append(h("button", { class: "linkbtn", type: "button", text: "Undo this change", onclick: async (event) => {
      event.currentTarget.disabled = true;
      try {
        await api.post(`/api/apps/${encodeURIComponent(item.app)}/undo-change`, { key: item.key });
        item.undone = true;
        line.replaceWith(appLine(item, { here }));
        toast(`${item.name || item.app} is back to the page before this answer.`);
      } catch (error) {
        event.currentTarget.disabled = false;
        toast(error.message);
      }
    } }));
  }
  return line;
}

/** One answer. Agent runs show theirs with this too, answering the OK card through `onConfirm`. */
export function renderAssistant(message, sessionId, { streaming = false, onRetry = null, onConfirm = null, appHere = "", workflowCard = null, onAgain = null, onMore = null } = {}) {
  const el = h("div", { class: "ai", dataset: message.id ? { id: message.id } : null });
  // A message that named a workflow: its run, as a card that follows it (flowrun.js).
  const flowCard = message.workflowRun && workflowCard ? workflowCard(message) : null;
  if (flowCard) el.append(flowCard);
  if (message.steps?.length) el.append(stepList(message.steps));
  if (message.reasoning) {
    el.append(h("details", { class: "reasoning", open: streaming && !message.text ? true : null },
      h("summary", { text: streaming && !message.text ? "Thinking..." : "Thinking" }),
      h("div", { class: "reasoning-text", text: message.reasoning })));
  }
  for (const notice of message.notices ?? []) el.append(h("p", { class: "notice", text: notice }));
  if (message.text) el.append(renderMarkdown(message.text, { streaming }));
  else if (streaming && !flowCard && !message.steps?.length && !message.reasoning && !message.confirm) el.append(h("div", { class: "typing", "aria-label": "Answering" }, h("span"), h("span"), h("span")));
  for (const file of message.files ?? []) el.append(fileCard(file, sessionId));
  for (const item of message.apps ?? []) el.append(appLine(item, { here: appHere }));
  const sourceList = message.sources?.length ? sourceChips(message.sources) : null;
  if (sourceList) el.append(sourceList);
  if (message.confirm) {
    el.append(guardCard(message.confirm, (allow) => (onConfirm ? onConfirm(message, allow) : answerConfirm(sessionId, message, allow))));
  }
  if (message.error) el.append(errorLine(message.error));
  if (message.stopped) el.append(h("p", { class: "notice", text: "Stopped." }));
  // Memory it used, and lines saved or learned, with Undo (views/memory.js).
  const memBox = h("div", { class: "mem-box" });
  const paintMemory = () => mount(memBox, memoryLines(message.memory, {
    open: Boolean(message.memoryOpen),
    onToggle: (open) => { message.memoryOpen = open; paintMemory(); },
    onUndo: sessionId ? async (entry) => {
      try {
        await api.post("/api/memory/undo", { sessionId, id: entry.id });
        entry.undone = true;
        paintMemory();
      } catch (error) {
        toast(error.message);
      }
    } : null,
  }));
  paintMemory();
  if (memBox.childElementCount) el.append(memBox);
  const tools = [
    stamp(message.at),
    !streaming && message.text ? copyButton(() => message.text) : null,
    // Under the last answer when it failed or was stopped: ask again.
    onRetry ? h("button", { class: "btn sm ghost msg-retry", type: "button", title: "Answer the last message again", onclick: onRetry },
      icon("refresh", { size: 14 }), "Retry") : null,
    // On a phone (static/css/phone.css shows these there only): ask the last message again, and More.
    onAgain ? h("button", { class: "icon-btn p-only", type: "button", title: "Ask again", "aria-label": "Ask again", onclick: onAgain }, icon("refresh")) : null,
    onMore && !streaming && message.text ? h("button", { class: "icon-btn p-only", type: "button", title: "More", "aria-label": "More for this answer",
      onclick: () => onMore(message) }, icon("more")) : null,
  ].filter(Boolean);
  if (tools.length) el.append(h("div", { class: "msg-tools" }, tools));
  return el;
}

async function answerConfirm(sessionId, message, allow) {
  const confirm = message.confirm;
  if (!confirm || confirm.answered !== undefined) return;
  confirm.answered = allow;
  active.get(sessionId)?.notify();
  try {
    await api.post(`/api/chat/confirm/${confirm.id}`, { allow });
  } catch (error) {
    toast(error.message);
  }
}

/* ---------- Sending ---------- */

/**
 * The server asks the model again when an answer ran out of room: what the
 * first try wrote (`event.text` and `event.reasoning` characters) goes.
 */
export function rewind(turn, event) {
  turn.text = turn.text.slice(0, Math.max(0, turn.text.length - (event.text ?? 0))).trimEnd();
  if (turn.reasoning) turn.reasoning = turn.reasoning.slice(0, Math.max(0, turn.reasoning.length - (event.reasoning ?? 0)));
  // The new try starts a new paragraph, as a new round does.
  turn.afterTools = true;
}

function applyEvent(entry, event) {
  const turn = entry.messages[entry.messages.length - 1];
  switch (event.type) {
    case "start":
      // The saved message, keeping the time it started with when the server sends none.
      entry.messages[entry.messages.length - 2] = { at: entry.messages[entry.messages.length - 2]?.at, ...event.userMessage };
      if (event.title) store.emit("chat-title", { id: entry.id, title: event.title });
      break;
    case "text":
      // A new round of text after tools ran starts a new paragraph, as the saved chat does.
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
      turn.confirm = { id: event.id, title: event.title, detail: event.detail, tool: event.tool };
      break;
    case "confirmed":
      if (turn.confirm?.id === event.id) turn.confirm = null;
      break;
    case "notice":
      turn.notices.push(event.text);
      break;
    case "rewind":
      rewind(turn, event);
      break;
    case "app": {
      turn.apps ??= [];
      const at = turn.apps.findIndex((a) => a.app === event.app.app && a.key === event.app.key);
      if (at >= 0) turn.apps[at] = event.app;
      else turn.apps.push(event.app);
      store.emit("app-changed", event.app);
      break;
    }
    case "memory":
      turn.memory ??= { used: [], saved: [] };
      if (event.used) turn.memory.used = event.used;
      if (event.saved) turn.memory.saved.push(...event.saved);
      break;
    case "workflow":
      // The message named a workflow and it started: the card plays its start.
      turn.workflowRun = event.run.id;
      turn.workflowFresh = true;
      break;
    case "error":
      turn.error = event.message;
      break;
    case "done":
      if (event.title) store.emit("chat-title", { id: entry.id, title: event.title });
      break;
    default:
      break;
  }
}

function send(entry, body, shownReferences = []) {
  entry.running = true;
  native.tap();
  native.askToNotify();
  // A message being streamed gets its time when it starts; the saved time replaces it.
  const at = Date.now();
  entry.messages.push(
    { role: "user", text: body.text, attachments: body.attachments ?? [], references: shownReferences, at },
    { role: "assistant", text: "", steps: [], files: [], sources: [], notices: [], error: null, at, memory: { used: [], saved: [] } },
  );
  entry.notify();
  entry.stream = streamSSE(`/api/chat/sessions/${entry.id}/messages`, body, {
    onEvent: (event) => {
      applyEvent(entry, event);
      entry.notify(event.type);
    },
    onClose: () => {
      entry.running = false;
      entry.stream = null;
      entry.notify("closed");
      loadSessions();
    },
  });
}

/** Answer the chat's last message again, in place of the failed or stopped answer. */
function retry(entry, body) {
  if (entry.running) return;
  entry.running = true;
  entry.messages[entry.messages.length - 1] = { role: "assistant", text: "", steps: [], files: [], sources: [], notices: [], error: null, at: Date.now(),
    memory: { used: [], saved: [] } };
  entry.notify();
  entry.stream = streamSSE(`/api/chat/sessions/${entry.id}/retry`, body, {
    onEvent: (event) => {
      applyEvent(entry, event);
      entry.notify(event.type);
    },
    onClose: () => {
      entry.running = false;
      entry.stream = null;
      entry.notify("closed");
      loadSessions();
    },
  });
}

/* ---------- The view ---------- */

function modelLabel(model) {
  if (!model) return "Choose a model";
  return modelName(model) || model.label || model.provider;
}

function whereItRuns(model) {
  if (model.kind === "cloud") return `${modelLabel(model)} runs at ${model.label || model.provider}.`;
  if (model.kind === "server") return `${modelLabel(model)} runs on ${model.host || model.label}.`;
  return `${modelLabel(model)} runs on this computer.`;
}

/** Under the model's name in the phone's top row: "on Sam's Mac mini", "on 10.0.0.4", "at OpenRouter". */
export function phoneWhere(model) {
  if (model.kind === "cloud") return `at ${model.label || model.provider}`;
  if (model.kind === "server") return `on ${model.host || model.label}`;
  return `on ${store.state.session?.computer || "this computer"}`;
}

export function renderChat(route, { docked = false, appId = "", empty = null, hello = null, onSession = null, firstMessage = "", model = null } = {}) {
  const boot = store.state.boot ?? {};
  const prefs = boot.prefs ?? {};
  // Docked beside an app, a model picked before the chat exists stays with this panel.
  let ownPending = docked ? model : null;
  const getPending = () => (docked ? ownPending : pendingModel);
  const setPending = (m) => { if (docked) ownPending = m; else pendingModel = m; };
  const st = {
    id: (docked ? route?.sessionId : route.sub) || null,
    session: null,
    entry: null,
    web: prefs.chatWeb !== false,
    mode: prefs.permissionMode === "ask" ? "ask" : "auto",
    attachments: [],
    references: [],
    folderInput: false,
    loadError: "",
    flashId: null,
  };

  const title = h("h1", { id: "view-title", text: "New chat" });
  const thread = h("div", { class: "thread", role: "log", "aria-live": "polite" });
  const column = h("div", { class: "col" });
  thread.append(column);
  // The box: lists, tables and code look formatted while they are written (static/js/composerbox.js).
  const box = composerBox({
    rows: docked ? 2 : 1, label: "Message",
    placeholder: docked ? "Ask about this app or say what to change" : wantPhone() ? "Ask anything" : "Ask anything. Drop files here.",
    onEnter: () => submit(),
    onChange: () => renderPills(),
    onAt: () => openMention(),
    onFiles: (files) => uploadFiles(files),
    // A long paste goes as a file in Vault/Attachments, like an upload.
    onLongPaste: (item) => uploadFiles([new File([item.text], item.name, { type: "text/plain" })]),
  });
  // A new chat keeps what was written and picked until it is sent: leaving and coming back finds it as it was.
  const draft = {
    on: !docked && !route?.sub,
    // Nothing is saved until the draft was read back: an early render must not write an empty box over it.
    ready: false,
    save() {
      if (!this.on || !this.ready || st.id) return;
      try {
        localStorage.setItem(DRAFT_KEY, JSON.stringify({
          text: box.value, attachments: st.attachments, references: st.references, model: getPending(), web: st.web, mode: st.mode,
        }));
      } catch {
        /* private mode: no draft */
      }
    },
    restore() {
      if (!this.on) return;
      this.ready = true;
      let saved = null;
      try {
        saved = JSON.parse(localStorage.getItem(DRAFT_KEY) || "null");
      } catch {
        saved = null;
      }
      if (!saved || typeof saved !== "object") return;
      if (typeof saved.text === "string" && saved.text) box.value = saved.text;
      if (Array.isArray(saved.attachments)) st.attachments = saved.attachments.filter((a) => a?.path);
      if (Array.isArray(saved.references)) st.references = saved.references.filter((r) => r?.kind && r?.id);
      if (saved.model?.model && !getPending()) setPending(saved.model);
      if (typeof saved.web === "boolean") st.web = saved.web;
      if (saved.mode === "ask" || saved.mode === "auto") st.mode = saved.mode;
    },
    clear() {
      try {
        localStorage.removeItem(DRAFT_KEY);
      } catch {
        /* nothing kept */
      }
    },
  };
  const chipsRow = h("div", { class: "composer-chips" });
  const fileInput = h("input", { type: "file", multiple: true, hidden: true });
  const webPill = h("button", { class: "pill", type: "button", title: "Let Athena search and read the web" }, icon("globe", { size: 14 }), "Web");
  const modePill = h("button", { class: "pill", type: "button" }, icon("shield", { size: 14 }), h("span"));
  const modelPill = h("button", { class: "pill model-pill", type: "button", "aria-haspopup": "listbox" }, h("span"), icon("down", { size: 12 }));
  // How much the model thinks (static/js/reasoning.js): shown only for a model that can be steered.
  const reasonPill = h("button", { class: "pill reason-pill", type: "button", "aria-haspopup": "listbox", "aria-expanded": "false",
    title: "How much the model thinks before answering" }, icon("spark", { size: 14 }), h("span", { class: "rp-level" }), icon("down", { size: 12 }));
  const reasonMenu = h("div", { class: "menu right up reason-menu", hidden: true, role: "listbox" });
  const sendBtn = h("button", { class: "send", type: "button", "aria-label": "Send" }, icon("up"));
  const hint = h("div", { class: "hint" });
  const menu = h("div", { class: "menu", hidden: true, role: "menu" });
  const plusBtn = h("button", { class: "icon-btn", type: "button", title: "Add files or a folder", "aria-label": "Add files or a folder", "aria-haspopup": "menu" }, icon("plus"));
  const atBtn = h("button", { class: "icon-btn at-btn", type: "button", title: "Mention a file, email, chat or workflow", "aria-label": "Mention a file, email, chat or workflow", "aria-haspopup": "listbox", "aria-expanded": "false" }, icon("at"));
  const mention = mentionPalette({
    sessionId: () => st.id,
    onPick: (item) => {
      if (!st.references.some((r) => r.kind === item.kind && r.id === item.id)) {
        st.references.push({ kind: item.kind, id: item.id, label: item.label, detail: item.detail ?? "" });
      }
      renderChips();
      renderPills();
    },
    onClose: () => atBtn.setAttribute("aria-expanded", "false"),
    textarea: box,
    hasWorkflow: () => st.references.some((r) => r.kind === "workflow"),
  });
  // The phone's chat box is one row (static/css/phone.css): +, the text, and the mic or send.
  const phonePlus = h("button", { class: "p-only p-plus", type: "button", "aria-label": "Add", title: "Add",
    onclick: (event) => { event.stopPropagation(); openPlusSheet(); } }, icon("plus", { size: 22 }));
  const phoneMic = h("button", { class: "p-only p-mic", type: "button", "aria-label": "Dictate", title: "Dictate",
    onclick: () => { box.focus(); toast("Tap the mic on your keyboard to dictate."); } }, icon("mic", { size: 22 }));
  const more = h("button", { class: "icon-btn", type: "button", title: "More", "aria-label": "Chat options", hidden: true }, icon("more"));
  const moreMenu = h("div", { class: "menu right", hidden: true, role: "menu" });

  const composer = h("div", { class: "composer" },
    mention.el, chipsRow, phonePlus, box.el,
    h("div", { class: "crow" },
      h("div", { class: "menu-wrap" }, plusBtn, menu), atBtn, fileInput, webPill, modePill,
      h("span", { class: "sp" }),
      h("div", { class: "menu-wrap" }, reasonPill, reasonMenu),
      h("div", { class: "menu-wrap" }, modelPill, h("div", { class: "menu right up model-menu", hidden: true, role: "listbox" })),
      sendBtn),
    phoneMic);

  // The app this chat is about, on the Chat page: a chip that opens it.
  const appChip = h("a", { class: "chip app-chip", hidden: true });
  // The phone layout's top row (static/css/phone.css shows these there only): the drawer, the
  // model and where it runs, and a new chat.
  const phoneModel = h("button", { class: "p-model", type: "button", "aria-haspopup": "listbox", title: "Choose a model",
    onclick: (event) => { event.stopPropagation(); openPhoneModels(); } },
  h("span", { class: "p-model-n" }, h("span"), icon("down", { size: 14 })), h("span", { class: "p-model-w" }));
  const el = docked
    ? h("section", { class: "view chat docked", "aria-label": "Chat about this app" }, thread, h("div", { class: "composer-wrap" }, composer))
    : h("section", { class: "view chat", "aria-labelledby": "view-title" },
      h("header", { class: "bar" },
        menuButton(),
        title, appChip, phoneModel, h("span", { class: "sp" }), h("div", { class: "menu-wrap" }, more, moreMenu),
        h("a", { class: "p-round p-new", href: "#/chat", title: "New chat", "aria-label": "New chat" }, icon("compose", { size: 18 }))),
      thread,
      h("div", { class: "composer-wrap" }, composer, hint));
  if (docked) {
    // A narrow panel: the model and Send, with web and the permission mode as set in Chat.
    for (const node of [atBtn, webPill, modePill]) node.hidden = true;
  }

  const models = modelMenu(composer.querySelector(".model-menu"), {
    current: () => currentModel(),
    onPick: (model) => chooseModel(model),
    onClose: () => modelPill.setAttribute("aria-expanded", "false"),
  });

  /* -- rendering -- */

  function currentModel() {
    // A new chat starts on the model used last; the Settings default until one was used.
    return st.session?.model ?? getPending() ?? (st.id ? null : recentModels()[0]) ?? store.state.boot?.model ?? null;
  }

  function renderPills() {
    webPill.setAttribute("aria-pressed", String(st.web));
    webPill.classList.toggle("on", st.web);
    modePill.querySelector("span").textContent = st.mode === "ask" ? "Ask first" : "Auto";
    modePill.title = st.mode === "ask" ? "Asks before changing anything" : "Works without asking, except for important steps";
    const model = currentModel();
    modelPill.querySelector("span").textContent = modelLabel(model);
    phoneModel.querySelector(".p-model-n span").textContent = model ? modelLabel(model) : "Choose a model";
    phoneModel.querySelector(".p-model-w").textContent = model ? phoneWhere(model) : "";
    const kind = reasoning.controlOf(model);
    reasonPill.hidden = docked || !kind;
    reasonPill.dataset.level = reasoning.chosen(model);
    reasonPill.querySelector("span").textContent = reasoning.chosen(model) === "auto" ? "Reasoning" : reasoning.labelOf(model);
    hint.textContent = st.references.some((r) => r.kind === "workflow") ? "Runs the workflow with this message as its request."
      : !model ? "Choose a model in Settings, Models."
        : `${whereItRuns(model)}${st.session?.memory === false ? " Memory is off in this chat." : ""}`;
    const running = Boolean(st.entry?.running);
    mount(sendBtn, icon(running ? "stop" : "up"));
    sendBtn.setAttribute("aria-label", running ? "Stop" : "Send");
    sendBtn.disabled = !running && box.isEmpty() && !st.attachments.length && !st.references.length;
    // On a phone an empty box shows the mic where send is.
    composer.classList.toggle("is-empty", sendBtn.disabled);
    draft.save();
  }

  function renderChips() {
    const folders = st.session?.folders ?? [];
    mount(chipsRow,
      folders.map((path) => h("span", { class: "chip", title: path }, icon("folder", { size: 13 }), path.split(/[\\/]/).pop(),
        h("button", { type: "button", "aria-label": `Remove folder ${path}`, onclick: () => removeFolder(path) }, icon("close", { size: 11 })))),
      st.attachments.map((a, i) => h("span", { class: "chip", title: a.display }, icon("file", { size: 13 }), a.name,
        h("button", { type: "button", "aria-label": `Remove ${a.name}`, onclick: () => { st.attachments.splice(i, 1); renderChips(); renderPills(); } }, icon("close", { size: 11 })))),
      st.references.map((r, i) => refChip(r, () => { st.references.splice(i, 1); renderChips(); renderPills(); box.focus(); })),
      st.folderInput ? folderForm() : null);
    chipsRow.hidden = !folders.length && !st.attachments.length && !st.references.length && !st.folderInput;
  }

  function folderForm() {
    const input = h("input", { class: "input", type: "text", placeholder: "~/Documents/Project", spellcheck: "false",
      "aria-label": store.remote() ? "Folder path on the computer Project Athena runs on" : "Folder path",
      title: store.remote() ? "A folder on the computer Project Athena runs on" : null });
    setTimeout(() => input.focus(), 0);
    return h("form", { class: "inline folder-form", onsubmit: async (event) => {
      event.preventDefault();
      await ensureSession();
      try {
        const { session } = await api.post(`/api/chat/sessions/${st.id}/folders`, { path: input.value });
        st.session = session;
        st.folderInput = false;
        renderChips();
      } catch (error) {
        toast(error.message);
      }
    } }, input, h("button", { class: "btn sm", type: "submit", text: "Attach" }),
    h("button", { class: "btn sm ghost", type: "button", text: "Cancel", onclick: () => { st.folderInput = false; renderChips(); } }));
  }

  function renderThread() {
    const messages = st.entry?.messages ?? [];
    if (!messages.length && docked) {
      mount(column, (empty && !st.loadError ? empty() : null) ?? h("div", { class: "empty-line faint small", text: st.loadError || "Ask about this app, or say what to change." }));
      return;
    }
    if (!messages.length && hello && !st.loadError) {
      mount(column, hello());
      return;
    }
    if (!messages.length) {
      mount(column, h("div", { class: "hello" },
        h("i", { class: "mark", "aria-hidden": "true" }),
        h("h2", { class: "title", text: "What can I help with?" }),
        st.loadError ? errorLine(st.loadError) : null));
      return;
    }
    const last = messages.length - 1;
    const failed = (m) => m.role === "assistant" && (m.error || m.stopped);
    const nodes = [];
    let day = "";
    messages.forEach((m, i) => {
      // A divider before the first message of each day.
      if (m.at && new Date(m.at).toDateString() !== day) {
        day = new Date(m.at).toDateString();
        nodes.push(dayDivider(m.at));
      }
      const node = m.role === "user" ? renderUser(m) : renderAssistant(m, st.id, {
        appHere: appId || "",
        workflowCard: (message) => flowCardFor(message, messages[i - 1]),
        streaming: i === last && st.entry.running,
        onRetry: i === last && !st.entry.running && failed(m) ? () => retry(st.entry, { web: st.web, mode: st.mode }) : null,
        onAgain: i === last && !st.entry.running && !failed(m) && !docked ? () => askAgain() : null,
        onMore: docked ? null : (message) => answerSheet(message.text, { title: st.session?.title }),
      });
      if (st.flashId && m.id === st.flashId) node.classList.add("flash");
      nodes.push(node);
    });
    mount(column, nodes);
  }

  // A card grows after it is drawn (its run loads, a step opens, the answer comes): a chat read at the bottom stays at the bottom.
  // Only the person's own scrolling moves them off the bottom: the thread's own jumps land after a card has grown.
  let atBottom = true;
  let touched = 0;
  const SCROLL_KEYS = new Set(["PageUp", "PageDown", "ArrowUp", "ArrowDown", "Home", "End", " "]);
  const touch = () => { touched = Date.now(); };
  thread.addEventListener("wheel", touch, { passive: true });
  thread.addEventListener("touchmove", touch, { passive: true });
  thread.addEventListener("keydown", (event) => { if (SCROLL_KEYS.has(event.key)) touch(); });
  // The scroll bar is the thread itself; a click on a button in it is not a scroll.
  thread.addEventListener("pointerdown", (event) => { if (event.target === thread) touch(); });
  thread.addEventListener("scroll", () => {
    if (thread.scrollHeight - thread.scrollTop - thread.clientHeight < 120) atBottom = true;
    else if (Date.now() - touched < 1000) atBottom = false;
  });
  const cardSizes = typeof ResizeObserver === "function"
    ? new ResizeObserver(() => { if (atBottom) thread.scrollTop = thread.scrollHeight; })
    : null;

  /**
   * One card per workflow run, kept while the chat is open: the thread is
   * drawn again on every change, and the card keeps its canvas, its picked
   * step and its animations across those redraws.
   */
  const flowCards = new Map();
  function flowCardFor(message, asked) {
    let card = flowCards.get(message.workflowRun);
    if (!card) {
      card = workflowCard(message.workflowRun, {
        fresh: Boolean(message.workflowFresh),
        onAgain: asked?.role === "user" ? () => sendAgain(asked) : null,
      });
      flowCards.set(message.workflowRun, card);
      cardSizes?.observe(card.el);
    }
    return card.el;
  }

  /** Run again: the message that ran the workflow, sent once more. */
  async function sendAgain(asked) {
    if (st.entry?.running) return;
    const references = asked.references ?? [];
    send(st.entry, { text: asked.text ?? "", attachments: asked.attachments ?? [], references: references.map(({ kind, id }) => ({ kind, id })),
      web: st.web, mode: st.mode }, references);
    renderPills();
    thread.scrollTop = thread.scrollHeight;
  }

  /** Scroll to a message and mark it for a moment (a search result was picked). */
  let flashTimer = 0;
  function focusMessage(messageId) {
    const node = [...column.children].find((n) => n.dataset?.id === messageId);
    if (!node) {
      thread.scrollTop = thread.scrollHeight;
      return;
    }
    clearTimeout(flashTimer);
    st.flashId = messageId;
    for (const other of column.querySelectorAll(".flash")) other.classList.remove("flash");
    node.classList.add("flash");
    if (typeof node.scrollIntoView === "function") node.scrollIntoView({ block: "center" });
    else thread.scrollTop = node.offsetTop;
    flashTimer = setTimeout(() => {
      st.flashId = null;
      for (const other of column.querySelectorAll(".flash")) other.classList.remove("flash");
    }, 2400);
  }

  /** A search result asked for this chat: where to scroll, taken once. */
  function takeFocus() {
    const focus = store.state.chatFocus;
    if (!focus || focus.id !== st.id) return null;
    store.state.chatFocus = null;
    return focus;
  }

  let frame = 0;
  function scheduleThread() {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      const nearBottom = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 120;
      renderThread();
      if (nearBottom) thread.scrollTop = thread.scrollHeight;
    });
  }

  function attach(entry) {
    st.entry?.listeners.delete(onChange);
    st.entry = entry;
    entry.listeners.add(onChange);
  }

  function onChange(kind) {
    scheduleThread();
    if (kind === "closed" || kind === undefined) renderPills();
  }

  /** Something shared from another app (static/js/phone/share.js) goes into this chat's box, not sent yet. */
  function takeShared() {
    const shared = store.state.pendingShare;
    if (docked || !shared || (shared.chat ?? null) !== (st.id ?? null)) return;
    store.state.pendingShare = null;
    const added = (shared.attachments ?? []).filter((a) => a?.path && !st.attachments.some((b) => b.path === a.path));
    st.attachments = [...st.attachments, ...added];
    if (shared.text) box.value = box.value ? `${box.value}\n\n${shared.text}` : shared.text;
  }

  function entryFor(id, messages = []) {
    let entry = active.get(id);
    if (!entry) {
      entry = { id, messages, running: false, stream: null, listeners: new Set() };
      entry.notify = (kind) => { for (const fn of entry.listeners) fn(kind); };
      active.set(id, entry);
    }
    return entry;
  }

  /* -- loading -- */

  async function load() {
    if (!st.id) {
      if (!firstMessage) draft.restore();
      // "Ask about this" in the Vault opens a new chat with the file attached.
      if (!docked && store.state.pendingAttachments?.length) {
        const added = store.state.pendingAttachments.map(({ path, name, display, rel }) => ({ path: rel ?? path, name, display }));
        st.attachments = [...st.attachments.filter((a) => !added.some((b) => b.path === a.path)), ...added];
        store.state.pendingAttachments = null;
      }
      takeShared();
      attach(entryFor("__new__", []));
      active.delete("__new__");
      renderAll();
      // On a phone the keyboard would cover the new chat at once: it comes up when the box is tapped.
      if (!wantPhone()) setTimeout(() => box.focus(), 0);
      return;
    }
    const running = active.get(st.id);
    if (running?.running) {
      attach(running);
      takeShared();
      try {
        st.session = (await api.get(`/api/chat/sessions/${st.id}`)).session;
      } catch {
        /* keep what is streaming */
      }
      renderAll();
      const focus = takeFocus();
      if (focus) focusMessage(focus.messageId);
      return;
    }
    try {
      const data = await api.get(`/api/chat/sessions/${st.id}`);
      st.session = data.session;
      active.delete(st.id);
      attach(entryFor(st.id, data.messages));
      takeShared();
    } catch (error) {
      st.loadError = error.kind === "not-found" ? "This chat was deleted." : error.message;
      attach(entryFor("__missing__", []));
      active.delete("__missing__");
    }
    renderAll();
    const focus = takeFocus();
    if (focus) focusMessage(focus.messageId);
    else thread.scrollTop = thread.scrollHeight;
  }

  function renderAll() {
    title.textContent = st.session?.title ?? "New chat";
    more.hidden = !st.session;
    const app = st.session?.app;
    appChip.hidden = !app;
    if (app) {
      appChip.href = `#/apps/${encodeURIComponent(app)}`;
      appChip.title = `Open the app ${app}`;
      mount(appChip, icon("apps", { size: 12 }), h("span", { text: app }));
    }
    if (st.session) onSession?.(st.session);
    renderPills();
    renderChips();
    renderThread();
  }

  async function ensureSession() {
    if (st.id) return st.id;
    const body = appId ? { app: appId } : {};
    const start = getPending() ?? (docked ? null : recentModels()[0]);
    if (start) body.model = start;
    const { session } = await api.post("/api/chat/sessions", body);
    setPending(null);
    st.id = session.id;
    st.session = session;
    const entry = entryFor(session.id, st.entry?.messages ?? []);
    attach(entry);
    if (!docked) {
      history.replaceState(null, "", `#/chat/${session.id}`);
      store.state.route = { name: "chat", sub: session.id };
      store.emit("route", store.state.route);
    }
    onSession?.(session);
    loadSessions();
    return session.id;
  }

  /* -- actions -- */

  async function submit() {
    if (st.entry?.running) {
      st.entry.stream?.abort();
      api.post(`/api/chat/sessions/${st.id}/stop`).catch(() => {});
      return;
    }
    const text = box.value.trim();
    if (!text && !st.attachments.length && !st.references.length) return;
    const wasNew = !st.id;
    try {
      await ensureSession();
    } catch (error) {
      toast(error.message);
      return;
    }
    // The model a message goes to is the one used last, for the next new chat.
    if (currentModel()?.model) rememberModel(currentModel());
    const attachments = st.attachments.splice(0);
    const references = st.references.splice(0);
    mention.close({ restore: false });
    box.value = "";
    if (wasNew) draft.clear();
    renderChips();
    send(st.entry, { text, attachments, references: references.map(({ kind, id }) => ({ kind, id })), web: st.web, mode: st.mode }, references);
    renderPills();
    thread.scrollTop = thread.scrollHeight;
  }

  async function uploadFiles(files) {
    for (const file of files) {
      try {
        const { attachment } = await api.upload("/api/chat/upload", file);
        st.attachments.push(attachment);
      } catch (error) {
        toast(error.message);
      }
    }
    renderChips();
    renderPills();
  }

  async function removeFolder(path) {
    try {
      const { session } = await api.del(`/api/chat/sessions/${st.id}/folders?path=${encodeURIComponent(path)}`);
      st.session = session;
      renderChips();
    } catch (error) {
      toast(error.message);
    }
  }

  function closeMenus() {
    for (const m of el.querySelectorAll(".menu")) m.hidden = true;
    if (models?.isOpen()) models.close();
  }

  function openMenu(target, items) {
    const wasOpen = !target.hidden;
    closeMenus();
    if (wasOpen) return;
    mount(target, items);
    target.hidden = false;
  }

  async function chooseModel(model) {
    if (st.id) {
      try {
        st.session = (await api.patch(`/api/chat/sessions/${st.id}`, { model })).session;
      } catch (error) {
        toast(error.message);
      }
    } else {
      setPending(model);
    }
    renderPills();
  }

  function openReasonMenu() {
    const model = currentModel();
    const kind = reasoning.controlOf(model);
    if (!kind) return;
    const now = reasoning.chosen(model);
    openMenu(reasonMenu, [
      h("div", { class: "menu-label", text: `Reasoning for ${modelName(model)}` }),
      ...reasoning.ROWS[kind].map(([key, name, note]) => h("button", {
        class: "rm-row", type: "button", role: "option", "aria-selected": String(now === key),
        onclick: async (event) => {
          event.stopPropagation();
          closeMenus();
          try {
            await reasoning.choose(model, key);
          } catch (error) {
            toast(error.message);
          }
          renderPills();
        },
      }, h("span", { class: "rm-top" }, h("span", { class: "rm-name", text: name }), now === key ? icon("check", { size: 14 }) : null),
      h("span", { class: "rm-note", text: note }))),
      /opus-5|fable|mythos/.test((model?.model ?? "").toLowerCase())
        ? h("div", { class: "menu-note", text: "This model cannot turn thinking off; Off gives it the least." }) : null,
    ]);
    reasonPill.setAttribute("aria-expanded", String(!reasonMenu.hidden));
  }

  function openModelMenu() {
    if (models.isOpen()) {
      models.close();
      return;
    }
    closeMenus();
    modelPill.setAttribute("aria-expanded", "true");
    models.open();
  }

  /** Answer the last message again (a phone's Ask again under the last answer). */
  function askAgain() {
    if (st.entry?.running || !st.id) return;
    retry(st.entry, { web: st.web, mode: st.mode });
    renderPills();
  }

  /** Files from the phone: the camera, its photos, or any file. */
  function pickFiles(kind) {
    if (kind === "files") fileInput.removeAttribute("accept");
    else fileInput.accept = "image/*";
    if (kind === "camera") fileInput.setAttribute("capture", "environment");
    else fileInput.removeAttribute("capture");
    fileInput.click();
  }

  function openPlusSheet() {
    closeMenus();
    plusSheet({
      web: st.web,
      mode: st.mode,
      model: currentModel(),
      pickFiles,
      fromVault: () => openMention(),
      setWeb: (on) => { st.web = on; renderPills(); },
      setMode: (mode) => { st.mode = mode === "ask" ? "ask" : "auto"; renderPills(); },
      onReasoning: () => renderPills(),
    });
  }

  function openPhoneModels() {
    closeMenus();
    modelSheet({
      current: () => currentModel(),
      onPick: (model) => {
        rememberModel(model);
        chooseModel(model);
      },
    });
  }

  /* -- wiring -- */

  function openMention() {
    closeMenus();
    mention.open();
    atBtn.setAttribute("aria-expanded", "true");
  }
  sendBtn.addEventListener("click", submit);
  atBtn.addEventListener("click", (event) => {
    event.stopPropagation();
    if (mention.isOpen()) mention.close();
    else openMention();
  });
  webPill.addEventListener("click", () => { st.web = !st.web; renderPills(); });
  modePill.addEventListener("click", () => { st.mode = st.mode === "ask" ? "auto" : "ask"; renderPills(); });
  modelPill.addEventListener("click", (event) => { event.stopPropagation(); openModelMenu(); });
  reasonPill.addEventListener("click", (event) => { event.stopPropagation(); openReasonMenu(); });
  plusBtn.addEventListener("click", (event) => {
    event.stopPropagation();
    openMenu(menu, [
      h("button", { class: "menu-item", type: "button", role: "menuitem", onclick: () => { closeMenus(); fileInput.click(); } }, icon("upload", { size: 14 }), "Upload files"),
      h("button", { class: "menu-item", type: "button", role: "menuitem", onclick: () => { closeMenus(); st.folderInput = true; renderChips(); } }, icon("folder", { size: 14 }), "Attach a folder"),
    ]);
  });
  fileInput.addEventListener("change", () => {
    uploadFiles([...fileInput.files]);
    fileInput.value = "";
    fileInput.removeAttribute("accept");
    fileInput.removeAttribute("capture");
  });
  more.addEventListener("click", (event) => {
    event.stopPropagation();
    openMenu(moreMenu, [
      h("button", { class: "menu-item", type: "button", role: "menuitem", text: "Rename", onclick: async () => {
        closeMenus();
        const name = window.prompt("Name this chat", st.session?.title ?? "");
        if (!name?.trim()) return;
        try {
          st.session = (await api.patch(`/api/chat/sessions/${st.id}`, { title: name })).session;
          title.textContent = st.session.title;
          loadSessions();
        } catch (error) {
          toast(error.message);
        }
      } }),
      h("button", { class: "menu-item", type: "button", role: "menuitemcheckbox", "aria-checked": String(st.session?.memory === false),
        text: st.session?.memory === false ? "Use memory in this chat" : "Don't use memory in this chat", onclick: async () => {
          closeMenus();
          try {
            st.session = (await api.patch(`/api/chat/sessions/${st.id}`, { memory: st.session?.memory === false })).session;
            toast(st.session.memory === false ? "This chat does not use memory." : "This chat uses memory.");
            renderPills();
          } catch (error) {
            toast(error.message);
          }
        } }),
      h("button", { class: "menu-item danger", type: "button", role: "menuitem", text: "Delete", onclick: async () => {
        closeMenus();
        if (!window.confirm("Delete this chat? This cannot be undone.")) return;
        try {
          await api.del(`/api/chat/sessions/${st.id}`);
          active.delete(st.id);
          await loadSessions();
          location.hash = "#/chat";
        } catch (error) {
          toast(error.message);
        }
      } }),
    ]);
  });
  const onDocClick = (event) => {
    // A click that redrew a menu (its target is gone now) is not a click outside it.
    if (!event.target?.isConnected) return;
    if (!event.target.closest?.(".menu-wrap")) closeMenus();
    if (mention.isOpen() && !event.target.closest?.(".mention") && event.target !== atBtn) mention.close({ restore: false });
  };
  document.addEventListener("click", onDocClick);
  composer.addEventListener("dragover", (event) => { event.preventDefault(); composer.classList.add("drop"); });
  composer.addEventListener("dragleave", () => composer.classList.remove("drop"));
  composer.addEventListener("drop", (event) => {
    event.preventDefault();
    composer.classList.remove("drop");
    if (event.dataTransfer?.files?.length) uploadFiles([...event.dataTransfer.files]);
  });
  const offFocus = store.on("chat-focus", (focus) => {
    if (focus?.id === st.id && st.entry) {
      store.state.chatFocus = null;
      focusMessage(focus.messageId);
    }
  });
  // A review after the answer learned something: show it under that chat's last answer.
  const offMemory = store.on("live:memory", (data) => {
    const entry = data?.session ? active.get(data.session) : null;
    if (!entry || !data.saved?.length) return;
    const answer = [...entry.messages].reverse().find((m) => m.role === "assistant");
    if (!answer) return;
    answer.memory ??= { used: [], saved: [] };
    const have = new Set(answer.memory.saved.map((s) => s.id));
    answer.memory.saved.push(...data.saved.filter((s) => !have.has(s.id)));
    if (entry === st.entry) scheduleThread();
  });
  // The model named the chat after its first answer.
  const offNamed = store.on("live:chats", (data) => {
    if (data?.title && data.id) store.emit("chat-title", { id: data.id, title: data.title });
  });
  const offTitle = store.on("chat-title", ({ id, title: name }) => {
    if (id === st.id && st.session) {
      st.session.title = name;
      title.textContent = name;
    }
  });

  load().then(() => {
    // "Describe your own" in Apps: the description is this chat's first message.
    if (firstMessage && !st.entry?.messages?.length) {
      box.value = firstMessage;
      submit();
    }
  });
  return {
    el,
    focus: () => box.focus(),
    /** Send this text as the next message (an idea or Fix with the chat, beside an app). */
    send: (text) => {
      if (st.entry?.running) return;
      box.value = text;
      submit();
    },
    dispose: () => {
      st.entry?.listeners.delete(onChange);
      document.removeEventListener("click", onDocClick);
      offTitle();
      offNamed();
      offFocus();
      offMemory();
      cardSizes?.disconnect();
      for (const card of flowCards.values()) card.dispose();
      flowCards.clear();
      mention.dispose();
      box.destroy();
      clearTimeout(flashTimer);
      if (frame) cancelAnimationFrame(frame);
    },
  };
}

/** For tests. */
export function _active() {
  return active;
}
