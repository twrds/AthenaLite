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

function sizeLabel(bytes) {
  return bytes > 0 ? `${(bytes / 1e9).toFixed(1)} GB` : "";
}

export function modelPicker({ current = null, onSaved } = {}) {
  const root = h("div", { class: "picker", role: "radiogroup", "aria-label": "Model" });
  const st = { loading: true, local: [], cloud: [], current, error: "", form: false, all: false, busy: false, provider: "anthropic" };

  async function save(body) {
    st.busy = true;
    st.error = "";
    render();
    try {
      const { model } = await api.post("/api/setup/model", body);
      st.current = model;
      st.form = false;
      onSaved?.(model);
    } catch (error) {
      st.error = error.message;
    } finally {
      st.busy = false;
      render();
    }
  }

  async function load() {
    st.loading = true;
    render();
    try {
      const data = await api.get("/api/setup/models");
      st.local = data.local ?? [];
      st.cloud = data.cloud ?? [];
    } catch (error) {
      st.error = error.message;
    } finally {
      st.loading = false;
      render();
    }
  }

  function cloudForm() {
    const provider = st.cloud.find((p) => p.provider === st.provider) ?? st.cloud[0];
    const select = h("select", { class: "input", "aria-label": "Provider", onchange: (event) => { st.provider = event.target.value; render(); } },
      st.cloud.map((p) => h("option", { value: p.provider, selected: p.provider === provider?.provider || null, text: p.label })));
    const baseUrl = h("input", { class: "input", type: "url", placeholder: "https://...", "aria-label": "Server address", spellcheck: "false" });
    const key = h("input", { class: "input", type: "password", placeholder: "API key", "aria-label": "API key", autocomplete: "off", spellcheck: "false" });
    const model = h("input", { class: "input", type: "text", placeholder: "Model name (optional)", "aria-label": "Model name", spellcheck: "false" });
    const needsUrl = provider?.provider === "openai-compatible";
    return h("form", {
      class: "cloud-form",
      onsubmit: (event) => {
        event.preventDefault();
        save({ kind: "cloud", provider: provider?.provider, apiKey: key.value, model: model.value, baseUrl: needsUrl ? baseUrl.value : undefined });
      },
    },
    h("label", { class: "field" }, h("span", { text: "Provider" }), select),
    needsUrl ? h("label", { class: "field" }, h("span", { text: "Server address" }), baseUrl) : null,
    h("label", { class: "field" }, h("span", { text: "API key" }), key),
    h("label", { class: "field" }, h("span", { text: "Model" }), model),
    h("div", { class: "actions" }, h("button", { class: "btn primary sm", type: "submit", disabled: st.busy || null, text: "Save" })));
  }

  function render() {
    if (st.loading) {
      mount(root, h("p", { class: "sub", text: "Looking for models on this computer..." }));
      return;
    }
    const models = st.local.flatMap((server) => (server.models ?? []).map((m) => ({ ...m, server })));
    const shown = st.all ? models : models.slice(0, SHOWN);
    const cur = st.current;
    const isCloud = cur?.kind === "cloud";
    mount(
      root,
      shown.map((m) => option({
        checked: cur?.kind === "local" && cur.provider === m.server.provider && cur.model === m.name,
        iconName: "chip", name: m.name, meta: [m.server.label, sizeLabel(m.size)].filter(Boolean).join(" · "), disabled: st.busy,
        onClick: () => save({ kind: "local", provider: m.server.provider, baseUrl: m.server.baseUrl, model: m.name }),
      })),
      models.length > SHOWN && !st.all ? h("button", { class: "more", type: "button", text: `Show all ${models.length}`, onclick: () => { st.all = true; render(); } }) : null,
      models.length === 0 ? h("p", { class: "sub" }, "No model found on this computer. ",
        h("a", { href: "https://ollama.com", target: "_blank", rel: "noopener noreferrer", text: "Get Ollama" }), " or ",
        h("button", { class: "more", type: "button", style: { marginTop: 0 }, text: "check again", onclick: load }), ".") : null,
      option({
        checked: isCloud || st.form, iconName: "key",
        name: isCloud && !st.form ? `${cur.label}${cur.model ? ` · ${cur.model}` : ""}` : "Use an API key",
        meta: isCloud && !st.form && cur.keyHint ? `key ending ${cur.keyHint}` : "", disabled: st.busy,
        onClick: () => { st.form = !st.form; render(); },
      }),
      st.form ? cloudForm() : null,
      st.error ? errorLine(st.error) : null,
    );
  }

  load();
  return root;
}
