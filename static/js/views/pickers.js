/**
 * The two choices first run asks for, also used in Settings:
 * `vaultPicker` (an Obsidian folder) and `modelPicker` (a local model or a
 * cloud provider with a key). Each saves as soon as something is picked and
 * calls back with the saved value.
 */

import { api } from "../api.js";
import { h, mount, tildePath } from "../dom.js";
import { icon } from "../icons.js";
import { errorLine } from "../ui.js";

const SHOWN = 4;

function option({ checked, iconName, name, meta, onClick, disabled = false }) {
  return h("button", {
    class: "opt", type: "button", role: "radio", "aria-checked": String(Boolean(checked)), disabled: disabled || null, onclick: onClick,
    "aria-label": meta ? `${name}, ${meta}` : name,
  }, icon(iconName), h("span", { class: "name", text: name }), meta ? h("span", { class: "meta", text: meta }) : null);
}

/* ---------- The Vault ---------- */

export function vaultPicker({ current = null, onChosen } = {}) {
  const root = h("div", { class: "picker", role: "radiogroup", "aria-label": "Vault folder" });
  const st = { loading: true, vaults: [], suggested: "", current, error: "", other: false, all: false, busy: false };

  async function choose(body) {
    st.busy = true;
    st.error = "";
    render();
    try {
      const { vault } = await api.post("/api/setup/vault", body);
      st.current = vault;
      st.other = false;
      onChosen?.(vault);
      // The folder it made is taken now, so "Make a new Vault" names the next one.
      if (body.create) {
        api.get("/api/setup/vaults").then((data) => { st.suggested = data.suggested ?? st.suggested; render(); }, () => {});
      }
    } catch (error) {
      st.error = error.message;
    } finally {
      st.busy = false;
      render();
    }
  }

  function render() {
    if (st.loading) {
      mount(root, h("p", { class: "sub", text: "Looking for vaults..." }));
      return;
    }
    const list = [...st.vaults];
    if (st.current && !list.some((v) => v.path === st.current.path)) list.unshift({ ...st.current, source: "chosen" });
    const shown = st.all ? list : list.slice(0, SHOWN);
    const input = h("input", { class: "input", type: "text", placeholder: "~/Documents/Notes", "aria-label": "Folder path", spellcheck: "false" });
    mount(
      root,
      shown.map((vault) => option({
        checked: st.current?.path === vault.path, iconName: "folder", name: vault.name, meta: vault.display ?? tildePath(vault.path),
        disabled: st.busy, onClick: () => choose({ path: vault.path }),
      })),
      list.length > SHOWN && !st.all ? h("button", { class: "more", type: "button", text: `Show all ${list.length}`, onclick: () => { st.all = true; render(); } }) : null,
      option({ checked: false, iconName: "plus", name: "Make a new Vault", meta: st.suggested, disabled: st.busy, onClick: () => choose({ create: true }) }),
      option({ checked: st.other, iconName: "folder", name: "Use another folder", disabled: st.busy, onClick: () => { st.other = !st.other; render(); } }),
      st.other ? h("form", { class: "inline", onsubmit: (event) => { event.preventDefault(); choose({ path: input.value }); } },
        input, h("button", { class: "btn", type: "submit", text: "Use" })) : null,
      st.error ? errorLine(st.error) : null,
    );
    if (st.other) setTimeout(() => input.focus(), 0);
  }

  render();
  api.get("/api/setup/vaults").then(
    (data) => {
      st.vaults = data.vaults ?? [];
      st.suggested = data.suggested ?? "";
      st.current = st.current ?? data.current ?? null;
    },
    (error) => { st.error = error.message; },
  ).finally(() => { st.loading = false; render(); });
  return root;
}

/* ---------- A model ---------- */

const ADD_KINDS = [
  { value: "openai-compatible", label: "A server by address" },
  { value: "anthropic", label: "Anthropic" },
  { value: "openai", label: "OpenAI" },
  { value: "gemini", label: "Google Gemini" },
];

/** True when a model entry is the saved choice. */
function isCurrent(cur, m) {
  if (!cur) return false;
  if (cur.endpointId || m.endpointId) return cur.endpointId === m.endpointId && cur.model === m.model;
  return cur.kind === "local" && cur.provider === m.provider && cur.model === m.model;
}

/**
 * Every model the app can use (found on this computer, and on each model
 * server you added), plus a form to add a server by address or a cloud
 * provider with its key.
 */
export function modelPicker({ current = null, onSaved } = {}) {
  const root = h("div", { class: "picker", role: "radiogroup", "aria-label": "Model" });
  const st = { loading: true, groups: [], current, error: "", form: false, all: false, busy: false, kind: "openai-compatible", typed: null };

  async function save(body) {
    st.busy = true;
    st.error = "";
    render();
    try {
      const { model } = await api.post("/api/setup/model", body);
      st.current = model;
      onSaved?.(model);
    } catch (error) {
      st.error = error.message;
    } finally {
      st.busy = false;
      render();
    }
  }

  async function load(refresh = false) {
    st.loading = true;
    render();
    try {
      const data = await api.get(`/api/chat/models${refresh ? "?refresh=1" : ""}`);
      st.groups = data.groups ?? [];
    } catch (error) {
      st.error = error.message;
    } finally {
      st.loading = false;
      render();
    }
  }

  async function addServer(body) {
    st.busy = true;
    st.error = "";
    render();
    try {
      const { endpoint, models } = await api.post("/api/endpoints", body);
      st.form = false;
      // A server that lists no models gets a box to type the model's name.
      st.typed = models.length ? null : endpoint;
      await load(true);
      if (models.length === 1) await save({ endpointId: endpoint.id, model: models[0].model });
    } catch (error) {
      st.error = error.message;
      st.busy = false;
      render();
    }
  }

  function addForm() {
    const select = h("select", { class: "input", "aria-label": "Kind of server", onchange: (event) => { st.kind = event.target.value; render(); } },
      ADD_KINDS.map((k) => h("option", { value: k.value, selected: k.value === st.kind || null, text: k.label })));
    const isServer = st.kind === "openai-compatible";
    const address = h("input", { class: "input", type: "text", placeholder: "http://192.168.1.20:8080", "aria-label": "Address", spellcheck: "false" });
    const key = h("input", { class: "input", type: "password", placeholder: isServer ? "Only if the server needs one" : "API key", "aria-label": "API key", autocomplete: "off", spellcheck: "false" });
    const name = h("input", { class: "input", type: "text", placeholder: "Optional", "aria-label": "Name", spellcheck: "false" });
    return h("form", {
      class: "cloud-form",
      onsubmit: (event) => {
        event.preventDefault();
        addServer({ provider: st.kind, baseUrl: isServer ? address.value : undefined, apiKey: key.value, label: name.value || undefined });
      },
    },
    h("label", { class: "field" }, h("span", { text: "Kind" }), select),
    isServer ? h("label", { class: "field" }, h("span", { text: "Address" }), address) : null,
    h("label", { class: "field" }, h("span", { text: isServer ? "API key (optional)" : "API key" }), key),
    isServer ? h("label", { class: "field" }, h("span", { text: "Name" }), name) : null,
    h("div", { class: "actions" }, h("button", { class: "btn primary sm", type: "submit", disabled: st.busy || null, text: st.busy ? "Checking..." : "Connect" })));
  }

  function typedForm(endpoint) {
    const input = h("input", { class: "input", type: "text", placeholder: "Model name", "aria-label": "Model name", spellcheck: "false" });
    return h("form", { class: "inline", onsubmit: (event) => { event.preventDefault(); save({ endpointId: endpoint.id, model: input.value }); } },
      input, h("button", { class: "btn sm", type: "submit", text: "Use" }));
  }

  function render() {
    if (st.loading) {
      mount(root, h("p", { class: "sub", text: "Looking for models..." }));
      return;
    }
    const models = st.groups.flatMap((g) => g.models.map((m) => ({ ...m, group: g.label })));
    const shown = st.all ? models : models.slice(0, SHOWN);
    const unreachable = st.groups.filter((g) => g.endpointId && !g.models.length);
    const cur = st.current;
    const curListed = cur && models.some((m) => isCurrent(cur, m));
    mount(
      root,
      cur && !curListed ? option({ checked: true, iconName: cur.kind === "cloud" ? "key" : "chip", name: cur.display || cur.model, meta: cur.label, onClick: () => {} }) : null,
      shown.map((m) => option({
        checked: isCurrent(cur, m), iconName: m.kind === "cloud" ? "key" : "chip", name: m.display || m.model, meta: m.group,
        disabled: st.busy, onClick: () => save(m.endpointId ? { endpointId: m.endpointId, model: m.model } : { kind: "local", provider: m.provider, baseUrl: m.baseUrl, model: m.model }),
      })),
      models.length > SHOWN && !st.all ? h("button", { class: "more", type: "button", text: `Show all ${models.length}`, onclick: () => { st.all = true; render(); } }) : null,
      unreachable.map((g) => h("p", { class: "sub", text: `${g.label} did not answer.` })),
      models.length === 0 && !unreachable.length ? h("p", { class: "sub" }, "No model found yet. ",
        h("a", { href: "https://ollama.com", target: "_blank", rel: "noopener noreferrer", text: "Get Ollama" }), ", add a server below, or ",
        h("button", { class: "more", type: "button", style: { marginTop: 0 }, text: "check again", onclick: () => load(true) }), ".") : null,
      st.typed ? h("div", null, h("p", { class: "sub", text: `${st.typed.label} lists no models. Type the model's name.` }), typedForm(st.typed)) : null,
      option({ checked: st.form, iconName: "plus", name: "Add a model server", meta: "An address or an API key", disabled: st.busy, onClick: () => { st.form = !st.form; render(); } }),
      st.form ? addForm() : null,
      st.error ? errorLine(st.error) : null,
    );
  }

  load();
  return root;
}
