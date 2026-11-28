/**
 * Apps: pages you build from a template or by describing them, kept as files
 * in Vault/Apps/<name>/.
 *
 * Routes: #/apps (the gallery), #/apps/new (templates and Describe your own),
 * #/apps/<name> (one app, full size, with Change this app under it).
 *
 * An app's page runs in an iframe with sandbox="allow-scripts" and nothing
 * else (src/apppage.py sends its policy: no network at all). This view is the
 * other end of its messages: it pushes the records in (`athena:data`), the
 * theme (`athena:theme`), and answers `athena:list`, `athena:save` and
 * `athena:delete` (and `athena:rename`) after checking each message's shape and size, only for the
 * frame it made, only for that app's own records.
 */

import { api } from "../api.js";
import { clockTime, dayLabel, h, mount } from "../dom.js";
import { icon } from "../icons.js";
import * as store from "../store.js";
import { errorLine, toast } from "../ui.js";

export const KIND_ICONS = { dashboard: "chart", tasks: "check", notes: "pen", tracker: "pulse", docs: "file", custom: "spark" };
const COLLECTION = /^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$/;
const RECORD_ID = /^[A-Za-z0-9][A-Za-z0-9 ._-]{0,79}$/;
const MESSAGE_ID = /^[A-Za-z0-9_-]{1,40}$/;
/** One record from a page, its fields and its text together. */
export const MAX_RECORD_CHARS = 250_000;
/** Requests a page may have waiting at once. */
const MAX_PENDING = 64;
/** This window's name on the live stream, so its own saves are not pushed back to it. */
const CLIENT = `w${Math.random().toString(36).slice(2, 10)}`;

let modelChoice = null;

const enc = (id) => encodeURIComponent(id);
export const appHash = (id) => `#/apps/${enc(id)}`;

/** "Changed today 09:10" or "Changed Mon, Nov 23". */
export function changedText(ms) {
  if (!ms) return "";
  const day = dayLabel(ms);
  return day === "Today" ? `Changed today ${clockTime(ms)}` : `Changed ${day}`;
}

function theme() {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

/** What a page sent, checked: `{ok: true, value}` or `{ok: false, error}`. */
export function checkMessage(message) {
  if (!message || typeof message !== "object" || Array.isArray(message)) return { ok: false, error: "Not a message." };
  const { type } = message;
  if (type === "athena:ready" || type === "athena:error") return { ok: true, value: message };
  if (!["athena:list", "athena:save", "athena:delete", "athena:rename"].includes(type)) return { ok: false, error: "Unknown message." };
  if (typeof message.id !== "string" || !MESSAGE_ID.test(message.id)) return { ok: false, error: "A request needs an id." };
  if (typeof message.collection !== "string" || !COLLECTION.test(message.collection)) {
    return { ok: false, error: "A collection name is 1 to 40 letters, digits, - or _." };
  }
  if ((type === "athena:delete" || type === "athena:rename") && (typeof message.recordId !== "string" || !RECORD_ID.test(message.recordId))) {
    return { ok: false, error: "That record id is not valid." };
  }
  if (type === "athena:rename" && message.to !== undefined && message.to !== null && message.to !== "" && (typeof message.to !== "string" || !RECORD_ID.test(message.to))) {
    return { ok: false, error: "That record id is not valid." };
  }
  if (type === "athena:save") {
    const record = message.record;
    if (!record || typeof record !== "object" || Array.isArray(record)) return { ok: false, error: "A record must be an object." };
    if (Object.keys(record).some((k) => !["id", "data", "body"].includes(k))) return { ok: false, error: "A record has only id, data and body." };
    if (record.id !== undefined && (typeof record.id !== "string" || !RECORD_ID.test(record.id))) return { ok: false, error: "That record id is not valid." };
    if (record.data !== undefined && (!record.data || typeof record.data !== "object" || Array.isArray(record.data))) {
      return { ok: false, error: "A record's data must be an object." };
    }
    if (record.body !== undefined && typeof record.body !== "string") return { ok: false, error: "A record's body must be text." };
    let size = 0;
    try {
      size = JSON.stringify(record).length;
    } catch {
      return { ok: false, error: "That record cannot be saved." };
    }
    if (size > MAX_RECORD_CHARS) return { ok: false, error: "That record is too large." };
  }
  return { ok: true, value: message };
}

/* ---------- The frame ---------- */

/**
 * The sandboxed page for one app and the messages to and from it. `onError`
 * hears what the page reported; `reload()` loads the page again.
 */
export function appFrame(app, { onError = () => {} } = {}) {
  const frame = h("iframe", { class: "app-frame", title: app.name, sandbox: "allow-scripts", referrerpolicy: "no-referrer" });
  let pending = 0;
  let lastPush = "";
  let disposed = false;
  let stamp = Date.now();

  const src = () => `/api/apps/${enc(app.id)}/page?theme=${theme()}&v=${stamp}`;
  frame.setAttribute("src", src());

  const post = (message) => frame.contentWindow?.postMessage(message, "*");
  const reply = (id, ok, payload) => post(ok ? { type: "athena:reply", id, ok: true, result: payload } : { type: "athena:reply", id, ok: false, error: payload });

  async function push(force = false) {
    try {
      const data = await api.get(`/api/apps/${enc(app.id)}/data`);
      const text = JSON.stringify(data);
      if (!force && text === lastPush) return;
      lastPush = text;
      post({ type: "athena:data", records: data.records ?? {}, source: data.source ?? null, app: data.app ?? null });
    } catch (error) {
      onError(error.message);
    }
  }

  async function answer(message) {
    if (pending >= MAX_PENDING) {
      reply(message.id, false, "Too many requests at once.");
      return;
    }
    pending += 1;
    try {
      const base = `/api/apps/${enc(app.id)}/records/${enc(message.collection)}`;
      if (message.type === "athena:list") {
        const { records } = await api.get(base);
        reply(message.id, true, records);
      } else if (message.type === "athena:save") {
        const { record } = await api.post(base, { record: message.record, client: CLIENT });
        reply(message.id, true, record);
      } else if (message.type === "athena:rename") {
        const { record } = await api.post(`${base}/${enc(message.recordId)}/rename`, { to: message.to ?? "", client: CLIENT });
        reply(message.id, true, record);
      } else {
        const result = await api.del(`${base}/${enc(message.recordId)}?client=${CLIENT}`);
        reply(message.id, true, { id: result.id });
      }
      // The page has changed what it holds: the next push must not be skipped as "the same".
      lastPush = "";
    } catch (error) {
      reply(message.id, false, error.message);
    } finally {
      pending -= 1;
    }
  }

  const onMessage = (event) => {
    if (disposed || event.source !== frame.contentWindow) return;
    const checked = checkMessage(event.data);
    if (!checked.ok) {
      if (event.data && typeof event.data.id === "string" && MESSAGE_ID.test(event.data.id)) reply(event.data.id, false, checked.error);
      return;
    }
    const message = checked.value;
    if (message.type === "athena:ready") {
      post({ type: "athena:theme", theme: theme() });
      push(true);
    } else if (message.type === "athena:error") {
      onError(String(message.message ?? "The page reported an error.").slice(0, 300));
    } else {
      answer(message);
    }
  };
  window.addEventListener("message", onMessage);

  const Observer = window.MutationObserver;
  const observer = typeof Observer === "function" ? new Observer(() => post({ type: "athena:theme", theme: theme() })) : null;
  observer?.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

  return {
    el: frame,
    frame,
    push,
    reload() {
      stamp = Date.now();
      lastPush = "";
      frame.setAttribute("src", src());
    },
    client: CLIENT,
    dispose() {
      disposed = true;
      window.removeEventListener("message", onMessage);
      observer?.disconnect();
    },
  };
}

/* ---------- The view ---------- */

function modelWords(m) {
  return m ? m.display || m.model : "";
}

function modelSelect(groups) {
  const select = h("select", { class: "input app-model", "aria-label": "Model", title: "Model" });
  const choices = [];
  const fallback = store.state.boot?.model;
  select.append(h("option", { value: "", text: "Default model" }));
  if (fallback) select.title = `Default model: ${modelWords(fallback)}`;
  for (const group of groups ?? []) {
    const optgroup = h("optgroup", { label: group.label });
    for (const m of group.models ?? []) {
      choices.push(m);
      optgroup.append(h("option", { value: String(choices.length - 1), text: m.display || m.model }));
    }
    if (optgroup.children.length) select.append(optgroup);
  }
  const at = modelChoice ? choices.findIndex((m) => m.model === modelChoice.model && (m.endpointId ?? null) === (modelChoice.endpointId ?? null)) : -1;
  select.value = at >= 0 ? String(at) : "";
  select.addEventListener("change", () => { modelChoice = select.value === "" ? null : choices[Number(select.value)]; });
  return select;
}

let modelGroups = null;
async function loadModels() {
  if (modelGroups) return modelGroups;
  try {
    modelGroups = (await api.get("/api/chat/models")).groups ?? [];
  } catch {
    modelGroups = [];
  }
  return modelGroups;
}

/** "Writing the page, 4,210 characters, 1:12". */
export function jobLine(job, now = Date.now()) {
  if (!job) return "";
  const secs = Math.max(0, Math.round(((job.endedAt ?? now) - job.startedAt) / 1000));
  const time = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
  if (job.status === "working") {
    if (job.phase === "writing") return `Writing the page, ${Number(job.chars).toLocaleString("en-US")} characters, ${time}`;
    if (job.phase === "thinking") {
      const thought = Number(job.thought) > 0 ? ` (${Number(job.thought).toLocaleString("en-US")} characters)` : "";
      return `${job.model || "The model"} is thinking${thought}, ${time}`;
    }
    return `Waiting for ${job.model || "the model"}, ${time}`;
  }
  if (job.status === "done") return job.kind === "make" ? `Made in ${time}.` : `Changed in ${time}.`;
  if (job.status === "stopped") return "Stopped. The page is as it was.";
  return job.error || "That did not work.";
}

export function renderApps(route) {
  const el = h("section", { class: "view apps-view", "aria-labelledby": "view-title" });
  const lede = h("span", { class: "faint small" });
  const list = h("nav", { class: "applist-items", "aria-label": "Your apps" });
  const main = h("div", { class: "apps-main" });
  const side = h("aside", { class: "applist" },
    h("a", { class: "btn applist-new", href: "#/apps/new" }, icon("plus"), "New app"),
    list);
  mount(el,
    h("header", { class: "bar" }, h("h1", { id: "view-title", text: "Apps" }), lede, h("span", { class: "sp" })),
    h("div", { class: "apps" }, side, main));

  const data = { apps: [], templates: [], vault: true, loaded: false, error: "" };
  let screen = null;
  let current = "";

  async function load() {
    try {
      const got = await api.get("/api/apps");
      Object.assign(data, got, { loaded: true, error: "" });
    } catch (error) {
      Object.assign(data, { loaded: true, error: error.message });
    }
    paintList();
  }

  function paintList() {
    const open = decodeSub(current);
    lede.textContent = !data.loaded || data.error || !data.vault ? "" : data.apps.length
      ? `${data.apps.length === 1 ? "1 app" : `${data.apps.length} apps`} in Vault/Apps` : "";
    mount(list, data.apps.map((a) => h("a", {
      class: "nav", href: appHash(a.id), "aria-current": a.id === open ? "page" : null, title: a.name,
    }, icon(KIND_ICONS[a.kind] ?? "apps"), h("span", { class: "applist-name", text: a.name }),
    a.working ? h("span", { class: "dot", role: "img", "aria-label": "Being changed" }) : null)));
  }

  const decodeSub = (sub) => String(sub || "").split("?")[0];

  let shownKey = null;

  async function show(r) {
    const sub = decodeSub(r.sub);
    const key = `${r.sub ?? ""}${location.hash.includes("?") ? `?${location.hash.split("?")[1]}` : ""}`;
    if (screen && shownKey === key) return;
    shownKey = key;
    current = sub;
    screen?.dispose?.();
    screen = null;
    if (!data.loaded) await load();
    else paintList();
    if (shownKey !== key) return;
    if (!data.vault) screen = noVault();
    else if (!sub) screen = gallery();
    else if (sub === "new") screen = newApp();
    else screen = appScreen(sub);
    mount(main, screen.el);
    screen.ready?.();
  }

  /* ---------- No Vault ---------- */

  function noVault() {
    return {
      el: h("div", { class: "empty" }, h("div", null,
        h("i", { class: "mark", "aria-hidden": "true" }),
        h("p", { text: "Apps keep their files in the Vault. Choose one first." }),
        h("p", null, h("a", { class: "btn sm", href: "#/settings/general", style: { marginTop: "12px" }, text: "Settings, General" })))),
    };
  }

  /* ---------- Gallery ---------- */

  function gallery() {
    const node = h("div", { class: "page apps-page" });
    const paint = () => {
      if (data.error) {
        mount(node, errorLine(data.error));
        return;
      }
      if (!data.apps.length) {
        mount(node,
          h("div", { class: "apps-head" }, h("div", null, h("h2", { class: "title", text: "Make your first app" }),
            h("p", { class: "lede", text: "Start from a template, or describe what you need." }))),
          templateGrid((kind) => { location.hash = `#/apps/new?${kind}`; }));
        return;
      }
      mount(node,
        h("div", { class: "apps-head" }, h("div", null, h("h2", { class: "title", text: "Your apps" }),
          h("p", { class: "lede", text: "Each one is a folder in Vault/Apps, with its records as files." }))),
        h("div", { class: "app-gallery" },
          data.apps.map((a) => h("a", { class: "card app-card", href: appHash(a.id) },
            h("span", { class: "app-card-icon" }, icon(KIND_ICONS[a.kind] ?? "apps", { size: 18 })),
            h("span", { class: "app-card-name", text: a.name }),
            h("span", { class: "app-card-meta" }, h("span", { class: "chip", text: a.kindLabel }),
              h("span", { class: "faint small", text: a.working ? "Being changed" : changedText(a.updatedAt) })))),
          h("a", { class: "app-card app-card-new", href: "#/apps/new" }, icon("plus", { size: 18 }), h("span", { text: "New app" }))));
    };
    paint();
    return { el: node, refresh: paint };
  }

  function templateGrid(onPick, picked = "") {
    const choices = [...data.templates, { kind: "custom", label: "Describe your own", line: "Say what you need and the model writes it" }];
    return h("div", { class: "app-templates", role: "radiogroup", "aria-label": "Template" },
      choices.map((t) => h("button", {
        class: "card app-template", type: "button", role: "radio", "aria-checked": String(t.kind === picked), dataset: { kind: t.kind },
        onclick: () => onPick(t.kind),
      }, h("span", { class: "app-card-icon" }, icon(KIND_ICONS[t.kind] ?? "apps", { size: 18 })),
      h("span", { class: "app-template-text" }, h("span", { class: "app-card-name", text: t.label }), h("span", { class: "faint small", text: t.line })))));
  }

  /* ---------- New app ---------- */

  function newApp() {
    const node = h("div", { class: "page apps-page" });
    const st = { kind: (location.hash.split("?")[1] || "").trim(), busy: false, error: "" };
    const modelHolder = h("span", { class: "app-new-model" }, modelSelect(modelGroups ?? []));

    function paint() {
      const template = data.templates.find((t) => t.kind === st.kind);
      const custom = st.kind === "custom";
      const name = h("input", { class: "input", type: "text", "aria-label": "Name", placeholder: custom ? "Reading list" : template?.label ?? "", spellcheck: "false",
        value: custom ? "" : template?.label ?? "" });
      const source = h("input", { class: "input", type: "text", "aria-label": "Data file", placeholder: "Sales/2026.csv", spellcheck: "false" });
      const describe = h("textarea", { class: "input", rows: 5, "aria-label": "What should it do?",
        placeholder: "A reading list: books with an author, a status (to read, reading, done) and a rating, with a chart of books finished per month." });
      const submit = h("button", { class: "btn primary", type: "submit", text: custom ? "Make it" : "Make the app" });
      const errorBox = h("div", null, st.error ? errorLine(st.error) : null);
      const form = !st.kind ? null : h("form", {
        class: "app-new-form card",
        onsubmit: async (event) => {
          event.preventDefault();
          if (st.busy) return;
          st.busy = true;
          st.error = "";
          mount(errorBox);
          submit.disabled = true;
          submit.textContent = custom ? "Starting..." : "Making...";
          try {
            const body = { kind: st.kind, name: name.value.trim() };
            if (st.kind === "dashboard" && source.value.trim()) body.source = source.value.trim();
            if (custom) Object.assign(body, { describe: describe.value.trim(), model: modelChoice });
            const { app } = await api.post("/api/apps", body);
            data.loaded = false;
            location.hash = appHash(app.id);
          } catch (error) {
            st.busy = false;
            st.error = error.message;
            submit.disabled = false;
            submit.textContent = custom ? "Make it" : "Make the app";
            mount(errorBox, errorLine(error.message));
          }
        },
      },
      h("label", { class: "field" }, h("span", { text: "Name" }), name),
      st.kind === "dashboard" ? h("label", { class: "field" }, h("span", { text: "Data file in the Vault (optional)" }), source,
        h("small", { class: "faint", text: "A CSV, Excel or JSON file. You can also paste rows in the app." })) : null,
      custom ? h("label", { class: "field" }, h("span", { text: "What should it do?" }), describe) : null,
      custom ? h("div", { class: "field" }, h("span", { text: "Model" }), modelHolder) : null,
      custom ? h("p", { class: "faint small app-new-note", text: "Local models can take a few minutes. You can leave this page while it works." }) : null,
      errorBox,
      h("div", { class: "actions" }, h("a", { class: "btn ghost", href: "#/apps", text: "Cancel" }), submit));
      mount(node,
        h("div", { class: "apps-head" },
          h("a", { class: "icon-btn", href: "#/apps", title: "Back to your apps", "aria-label": "Back to your apps" }, icon("back")),
          h("div", null, h("h2", { class: "title", text: "New app" }), h("p", { class: "lede", text: "Every template works without a model." }))),
        templateGrid((kind) => {
          st.kind = kind;
          st.error = "";
          history.replaceState(null, "", `#/apps/new?${kind}`);
          paint();
          setTimeout(() => node.querySelector(kind === "custom" ? "textarea" : "input")?.focus(), 0);
        }, st.kind),
        form);
    }

    paint();
    if (!modelGroups) loadModels().then((groups) => mount(modelHolder, modelSelect(groups)));
    return { el: node };
  }

  /* ---------- One app ---------- */

  function appScreen(appId) {
    const st = { app: null, job: null, error: "", pageErrors: [], menu: false, confirm: false, renaming: false, sourcing: false, history: false };
    const node = h("div", { class: "app-screen" });
    const head = h("div", { class: "app-top" });
    const sourceBox = h("div", { class: "app-source-box" });
    const frameBox = h("div", { class: "app-frame-box" });
    const below = h("div", { class: "app-below" });
    const input = h("input", { class: "app-ask-input", type: "text", "aria-label": "Change this app", autocomplete: "off",
      placeholder: "Change this app: \"add a chart by region\"" });
    const sendBtn = h("button", { class: "send", type: "submit", title: "Send", "aria-label": "Send" }, icon("up"));
    const modelHolder = h("span", { class: "app-model-holder" });
    const ask = h("form", { class: "askbar", onsubmit: (event) => { event.preventDefault(); change(); } },
      icon("spark"), input, modelHolder, sendBtn);
    const status = h("div", { class: "app-status", "aria-live": "polite" });
    mount(node, head, sourceBox, frameBox, h("div", { class: "app-bottom" }, below, status, ask));
    let frame = null;
    let tick = 0;

    const onDoc = (event) => {
      // A click that redrew the menu (its button is gone now) is not a click outside it.
      if (!event.target?.isConnected) return;
      if ((st.menu || st.history) && !event.target.closest?.(".app-top .menu-wrap")) {
        st.menu = false;
        st.history = false;
        st.confirm = false;
        paintHead();
      }
    };
    document.addEventListener("click", onDoc);

    async function load() {
      try {
        const { app } = await api.get(`/api/apps/${enc(appId)}`);
        st.app = app;
        // A finished job this window heard about stays until it is closed.
        st.job = app.job ?? (st.job && st.job.status !== "working" ? st.job : null);
        st.error = "";
      } catch (error) {
        st.error = error.message;
      }
    }

    function paintHead() {
      const app = st.app;
      if (!app) {
        mount(head, st.error ? h("div", { class: "app-missing" }, errorLine(st.error), h("a", { class: "btn sm", href: "#/apps", text: "Back to your apps" })) : null);
        return;
      }
      const title = st.renaming
        ? h("form", { class: "inline app-rename", onsubmit: (event) => { event.preventDefault(); rename(event.target.elements.name.value); } },
          h("input", { class: "input", name: "name", value: app.name, "aria-label": "App name", spellcheck: "false" }),
          h("button", { class: "btn sm primary", type: "submit", text: "Rename" }),
          h("button", { class: "btn sm ghost", type: "button", text: "Cancel", onclick: () => { st.renaming = false; paintHead(); } }))
        : h("h2", { class: "title app-title", text: app.name });
      const working = st.job?.status === "working";
      const versions = app.versions ?? [];
      mount(head,
        h("a", { class: "icon-btn apps-back", href: "#/apps", title: "Your apps", "aria-label": "Your apps" }, icon("back")),
        h("div", { class: "app-top-text" }, title,
          h("p", { class: "lede app-lede" }, h("span", { text: app.kindLabel }), h("span", { text: " · " }),
            h("a", { class: "app-folder", href: `#/vault/${app.folder.split("/").map(enc).join("/")}`, title: "Show in the Vault", text: app.display }),
            h("span", { text: ` · ${changedText(app.updatedAt)}` }))),
        h("span", { class: "sp" }),
        h("button", { class: "btn sm", type: "button", disabled: working || !versions.length || null, title: versions.length ? versions[0].note || "Undo the last change" : "Nothing to undo",
          onclick: undo }, icon("undo", { size: 14 }), "Undo"),
        h("div", { class: "menu-wrap" },
          h("button", { class: "btn sm", type: "button", "aria-haspopup": "menu", "aria-expanded": String(st.history), disabled: !versions.length || null,
            onclick: () => { st.history = !st.history; st.menu = false; paintHead(); } }, icon("clock", { size: 14 }), "Versions"),
          st.history ? historyMenu(versions, working) : null),
        h("div", { class: "menu-wrap" },
          h("button", { class: "icon-btn", type: "button", title: "More", "aria-label": "More", "aria-haspopup": "menu", "aria-expanded": String(st.menu),
            onclick: () => { st.menu = !st.menu; st.history = false; st.confirm = false; paintHead(); } }, icon("more")),
          st.menu ? moreMenu(app) : null));
      mount(sourceBox, st.sourcing ? sourceForm(app) : null);
    }

    function historyMenu(versions, working) {
      return h("div", { class: "menu app-menu app-versions", role: "menu", "aria-label": "Versions" },
        h("div", { class: "menu-label", text: "Earlier pages" }),
        versions.map((v) => h("button", { class: "menu-item", type: "button", role: "menuitem", disabled: working || null, onclick: () => restore(v.id) },
          h("span", { class: "app-version-note", text: v.note || "An earlier page" }),
          h("span", { class: "faint small app-version-at", text: `${dayLabel(v.at)} ${clockTime(v.at)}` }))));
    }

    function moreMenu(app) {
      if (st.confirm) {
        return h("div", { class: "menu app-menu", role: "dialog", "aria-label": "Delete this app" },
          h("p", { class: "menu-note", text: `Move ${app.name} and its records to the Vault's trash?` }),
          h("div", { class: "inline app-confirm" },
            h("button", { class: "btn sm primary", type: "button", text: "Delete", onclick: remove }),
            h("button", { class: "btn sm ghost", type: "button", text: "Cancel", onclick: () => { st.confirm = false; paintHead(); } })));
      }
      return h("div", { class: "menu app-menu", role: "menu" },
        h("button", { class: "menu-item", type: "button", role: "menuitem", onclick: () => { st.menu = false; st.renaming = true; paintHead(); head.querySelector("input")?.select(); } },
          icon("pen", { size: 14 }), "Rename"),
        app.kind === "dashboard" || app.source ? h("button", { class: "menu-item", type: "button", role: "menuitem",
          onclick: () => { st.menu = false; st.sourcing = true; paintHead(); } }, icon("file", { size: 14 }), "Data file") : null,
        h("button", { class: "menu-item", type: "button", role: "menuitem", onclick: () => { st.menu = false; paintHead(); frame?.reload(); } },
          icon("refresh", { size: 14 }), "Reload the page"),
        h("button", { class: "menu-item danger", type: "button", role: "menuitem", onclick: (event) => { event.stopPropagation(); st.confirm = true; paintHead(); } },
          icon("trash", { size: 14 }), "Delete app"));
    }

    function sourceForm(app) {
      const field = h("input", { class: "input", name: "source", value: app.source || "", placeholder: "Sales/2026.csv", "aria-label": "Data file", spellcheck: "false" });
      const err = h("div");
      const save = async (value) => {
        try {
          const { app: next } = await api.patch(`/api/apps/${enc(app.id)}`, { source: value });
          st.app = { ...st.app, ...next };
          st.sourcing = false;
          paintHead();
          frame?.push(true);
        } catch (error) {
          mount(err, errorLine(error.message));
        }
      };
      return h("form", { class: "app-source", onsubmit: (event) => { event.preventDefault(); save(field.value.trim()); } },
        h("label", { class: "field" }, h("span", { text: "Data file in the Vault: a CSV, Excel or JSON file" }), field),
        h("div", { class: "inline" },
          h("button", { class: "btn sm primary", type: "submit", text: "Use it" }),
          app.source ? h("button", { class: "btn sm", type: "button", text: "Stop using a file", onclick: () => save("") }) : null,
          h("button", { class: "btn sm ghost", type: "button", text: "Cancel", onclick: () => { st.sourcing = false; paintHead(); } })),
        err);
    }

    function paintBelow() {
      const errors = st.pageErrors;
      mount(below, errors.length ? h("div", { class: "app-errors" },
        icon("alert", { size: 14 }),
        h("span", { class: "app-errors-text", text: `The page reported: ${errors[errors.length - 1]}` }),
        h("button", { class: "btn sm", type: "button", text: "Ask to fix it", onclick: () => { input.value = `Fix this error: ${errors[errors.length - 1]}`; input.focus(); } }),
        h("button", { class: "icon-btn", type: "button", title: "Hide", "aria-label": "Hide", onclick: () => { st.pageErrors = []; paintBelow(); } }, icon("close", { size: 14 })))
        : null);
    }

    function paintStatus() {
      const job = st.job;
      clearInterval(tick);
      const working = job?.status === "working";
      input.disabled = working;
      sendBtn.disabled = working;
      if (!job) {
        mount(status);
        return;
      }
      const line = h("span", { class: "app-status-line", text: jobLine(job) });
      const notes = job.status === "done" && job.notes?.length ? h("span", { class: "faint", text: job.notes.join(" ") }) : null;
      mount(status,
        working ? h("span", { class: "spin", "aria-hidden": "true" }) : job.status === "failed" ? icon("alert", { size: 14 }) : icon("check", { size: 14 }),
        line, notes,
        h("span", { class: "sp" }),
        working ? h("button", { class: "btn sm", type: "button", onclick: stopJob }, icon("stop", { size: 14 }), "Stop") : null,
        job.status === "done" && job.kind === "change" ? h("button", { class: "btn sm", type: "button", onclick: undo }, icon("undo", { size: 14 }), "Undo") : null,
        job.status === "failed" ? h("button", { class: "btn sm", type: "button", text: "Try again", onclick: () => { input.value = job.request; change(); } }) : null,
        !working ? h("button", { class: "icon-btn", type: "button", title: "Close", "aria-label": "Close", onclick: dismiss }, icon("close", { size: 14 })) : null);
      status.dataset.status = job.status;
      if (working) tick = setInterval(() => { line.textContent = jobLine(st.job); }, 1000);
    }

    function mountFrame() {
      frame?.dispose();
      frame = appFrame(st.app, { onError: (message) => { if (!st.pageErrors.includes(message)) st.pageErrors = [...st.pageErrors, message].slice(-5); paintBelow(); } });
      mount(frameBox, frame.el);
    }

    async function change() {
      const request = input.value.trim();
      if (!request || !st.app) return;
      try {
        const { job } = await api.post(`/api/apps/${enc(st.app.id)}/change`, { request, model: modelChoice });
        st.job = job;
        input.value = "";
        paintStatus();
      } catch (error) {
        st.job = { status: "failed", error: error.message, request, kind: "change", startedAt: Date.now(), endedAt: Date.now() };
        paintStatus();
      }
    }

    async function stopJob() {
      try {
        const { job } = await api.post(`/api/apps/${enc(st.app.id)}/job/stop`);
        st.job = job;
        paintStatus();
      } catch (error) {
        toast(error.message);
      }
    }

    async function dismiss() {
      st.job = null;
      paintStatus();
      try {
        await api.del(`/api/apps/${enc(st.app.id)}/job`);
      } catch {
        /* nothing to put away */
      }
    }

    async function undo() {
      try {
        const { app } = await api.post(`/api/apps/${enc(st.app.id)}/undo`);
        st.app = app;
        st.job = null;
        st.pageErrors = [];
        paintHead();
        paintStatus();
        paintBelow();
        frame?.reload();
        toast("Back to the page before.");
      } catch (error) {
        toast(error.message);
      }
    }

    async function restore(versionId) {
      st.history = false;
      try {
        const { app } = await api.post(`/api/apps/${enc(st.app.id)}/versions/${enc(versionId)}/restore`);
        st.app = app;
        st.job = null;
        st.pageErrors = [];
        paintHead();
        paintStatus();
        paintBelow();
        frame?.reload();
      } catch (error) {
        toast(error.message);
      }
    }

    async function rename(name) {
      try {
        const { app } = await api.patch(`/api/apps/${enc(st.app.id)}`, { name });
        st.renaming = false;
        if (app.id !== st.app.id) {
          data.loaded = false;
          location.hash = appHash(app.id);
          return;
        }
        st.app = { ...st.app, ...app };
        paintHead();
        await loadList();
      } catch (error) {
        toast(error.message);
      }
    }

    async function remove() {
      try {
        await api.del(`/api/apps/${enc(st.app.id)}`);
        toast(`${st.app.name} is in the Vault's trash.`);
        data.loaded = false;
        location.hash = "#/apps";
      } catch (error) {
        toast(error.message);
      }
    }

    async function refresh() {
      await load();
      paintHead();
      paintStatus();
    }

    let liveTimer = 0;
    const offApps = store.on("live:apps", (event) => {
      if (!st.app || String(event?.app ?? "").toLowerCase() !== st.app.id.toLowerCase()) return;
      if (event.job) {
        const before = st.job?.status;
        st.job = event.job;
        paintStatus();
        if (before === "working" && event.job.status === "done") {
          st.pageErrors = [];
          paintBelow();
          refresh().then(() => frame?.reload());
        }
        return;
      }
      if (event.change === "deleted") {
        location.hash = "#/apps";
        return;
      }
      if (event.change === "page") {
        refresh().then(() => frame?.reload());
        return;
      }
      if (event.change === "records" && event.client === CLIENT) return;
      clearTimeout(liveTimer);
      liveTimer = setTimeout(() => frame?.push(), 250);
    });
    // Files changed outside Athena Lite (in Obsidian, say) reach the page too.
    const offVault = store.on("live:vault", (event) => {
      if (!event?.scan || !frame) return;
      clearTimeout(liveTimer);
      liveTimer = setTimeout(() => frame?.push(), 400);
    });

    return {
      el: node,
      async ready() {
        await load();
        paintHead();
        if (!st.app) return;
        mountFrame();
        paintStatus();
        loadModels().then((groups) => mount(modelHolder, modelSelect(groups)));
      },
      refresh,
      dispose() {
        frame?.dispose();
        offApps();
        offVault();
        clearInterval(tick);
        clearTimeout(liveTimer);
        document.removeEventListener("click", onDoc);
      },
    };
  }

  async function loadList() {
    data.loaded = false;
    await load();
  }

  let listTimer = 0;
  const offLive = store.on("live:apps", (event) => {
    if (event?.job && event.job.status === "working" && data.apps.some((a) => a.working)) return;
    clearTimeout(listTimer);
    listTimer = setTimeout(async () => {
      await loadList();
      if (!current) screen?.refresh?.();
    }, 300);
  });

  show(route);
  return {
    el,
    update: (r) => show(r),
    dispose: () => {
      offLive();
      clearTimeout(listTimer);
      screen?.dispose?.();
    },
  };
}
