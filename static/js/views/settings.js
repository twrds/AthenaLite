/**
 * Settings: Models, Mail, Calendar, Connections, Skills, Memory, Claude
 * Desktop, Privacy, General. Connections, Skills, Memory and Claude Desktop
 * live in views/connections.js, views/skills.js, views/memory.js and
 * views/claude.js.
 */

import { api } from "../api.js";
import { bytes, clockTime, dayLabel, h, mount, tildePath } from "../dom.js";
import { icon } from "../icons.js";
import * as store from "../store.js";
import { errorLine, seg, switchEl, toast } from "../ui.js";
import { claudeSection } from "./claude.js";
import { connectionsSection } from "./connections.js";
import { devicesSection, hostNote, hostOnly, otherDevicesGroup } from "./devices.js";
import { memorySection } from "./memory.js";
import { modelPicker, serverForm, vaultPicker } from "./pickers.js";
import { skillsSection } from "./skills.js";

export const SECTIONS = [
  { name: "models", label: "Models" },
  { name: "mail", label: "Mail" },
  { name: "calendar", label: "Calendar" },
  { name: "connections", label: "Connections" },
  { name: "skills", label: "Skills" },
  { name: "memory", label: "Memory" },
  { name: "claude", label: "Claude Desktop" },
  { name: "devices", label: "Other devices" },
  { name: "privacy", label: "Privacy" },
  { name: "general", label: "General" },
];

const ADVANCED_KEY = "athena-lite-advanced";

/** Sections that only change the computer Project Athena runs on. */
const HOST_SECTIONS = new Set(["connections", "claude"]);

function advancedOn() {
  try {
    return localStorage.getItem(ADVANCED_KEY) === "1";
  } catch {
    return false;
  }
}

async function savePrefs(changes) {
  const prefs = await api.patch("/api/prefs", changes);
  store.setPrefs(prefs);
  return prefs;
}

/* ---------- Models ---------- */

function whereLabel(model) {
  if (!model) return "";
  if (model.kind === "local") return `${model.label} on this computer`;
  if (model.kind === "server") return `On ${model.host || model.label}`;
  return model.label;
}

function modelsSection() {
  const body = h("div");
  const st = { changing: false, adding: false, servers: null, counts: new Map(), fresh: null };

  const loadServers = async (refresh = false) => {
    try {
      const [{ endpoints }, { groups }] = await Promise.all([
        api.get("/api/endpoints"),
        api.get(`/api/chat/models${refresh ? "?refresh=1" : ""}`).catch(() => ({ groups: [] })),
      ]);
      st.servers = endpoints ?? [];
      st.counts = new Map((groups ?? []).filter((g) => g.endpointId).map((g) => [g.endpointId, g.models.length]));
    } catch {
      st.servers = [];
    }
    render();
  };

  const useModel = async (endpoint, model) => {
    try {
      const { model: saved } = await api.post("/api/setup/model", { endpointId: endpoint.id, model });
      store.state.boot.model = saved;
      st.fresh = null;
      render();
      toast("Model saved.");
    } catch (e) {
      toast(e.message);
    }
  };

  const addServer = async (payload) => {
    const { endpoint, models } = await api.post("/api/endpoints", payload);
    st.adding = false;
    st.fresh = { endpoint, models, made: false };
    // Its only model becomes the default only when there is none yet.
    if (models.length === 1 && !store.state.boot?.model) {
      const { model } = await api.post("/api/setup/model", { endpointId: endpoint.id, model: models[0].model });
      store.state.boot.model = model;
      st.fresh.made = true;
    }
    await loadServers(true);
  };

  const removeServer = async (server) => {
    if (!window.confirm(`Remove ${server.label}? Chats that used it will need another model.`)) return;
    try {
      await api.del(`/api/endpoints/${server.id}`);
      const state = await api.get("/api/state");
      store.state.boot.model = state.model;
      if (st.fresh?.endpoint.id === server.id) st.fresh = null;
      await loadServers();
      toast("Removed.");
    } catch (e) {
      toast(e.message);
    }
  };

  /** What a server just added brought, under its row. */
  const freshNote = ({ endpoint, models, made }) => {
    const cur = store.state.boot?.model;
    if (!models.length) {
      const input = h("input", { class: "input", type: "text", placeholder: "Model name", "aria-label": "Model name", spellcheck: "false" });
      return h("div", { class: "server-note" },
        h("p", { text: `${endpoint.label} lists no models. Type the model's name to use it.` }),
        h("form", { class: "inline", onsubmit: (event) => { event.preventDefault(); if (input.value.trim()) useModel(endpoint, input.value.trim()); } },
          input, h("button", { class: "btn sm", type: "submit", text: "Use" })));
    }
    if (models.length > 1) {
      return h("div", { class: "server-note" }, h("p", { text: `Connected. Its ${models.length} models are in the model list now.` }),
        h("button", { class: "btn sm", type: "button", text: "Choose one", onclick: () => { st.changing = true; st.fresh = null; render(); } }));
    }
    const only = models[0];
    const isDefault = cur?.endpointId === endpoint.id && cur?.model === only.model;
    return h("div", { class: "server-note" },
      h("p", { text: made || isDefault ? `Connected. ${only.display || only.model} is your default model now.` : `Connected. ${only.display || only.model} is in the model list now.` }),
      made || isDefault ? null : h("button", { class: "btn sm", type: "button", text: "Use as default", onclick: () => useModel(endpoint, only.model) }));
  };

  const countText = (server) => {
    if (!st.counts.has(server.id)) return "";
    const n = st.counts.get(server.id);
    return n ? `${n} ${n === 1 ? "model" : "models"}` : "Did not answer";
  };

  const render = () => {
    const model = store.state.boot?.model;
    mount(body,
      h("div", { class: "group" }, h("h3", { text: "Default model" }), h("div", { class: "card" },
        h("div", { class: "srow" },
          icon(model?.kind === "cloud" ? "key" : "chip"),
          h("div", { class: "txt" },
            h("div", { class: "t", text: model ? model.display || model.model : "No model yet" }),
            h("div", { class: "s", text: model ? whereLabel(model) : "Pick one to start chatting." })),
          h("span", { class: "sp" }),
          h("button", { class: "btn sm", type: "button", text: st.changing ? "Done" : model ? "Change" : "Choose", onclick: () => { st.changing = !st.changing; render(); } }),
        ),
        st.changing ? h("div", { class: "pad" }, modelPicker({
          current: model, adding: false,
          onSaved: (saved) => { store.state.boot.model = saved; st.changing = false; st.fresh = null; render(); toast("Model saved."); },
        })) : null,
      )),
      hostOnly(h("div", { class: "group" }, h("h3", { text: "Model servers" }), h("div", { class: "card" },
        st.servers === null ? h("p", { class: "pad faint", style: { margin: 0 }, text: "Loading..." })
          : st.servers.length === 0 ? h("p", { class: "pad faint server-empty", text: "None added. Ollama and LM Studio on this computer are found on their own." })
            : st.servers.flatMap((server) => [
              h("div", { class: `srow${st.fresh?.endpoint.id === server.id ? " fresh" : ""}` },
                icon(server.kind === "cloud" ? "key" : "chip"),
                h("div", { class: "txt" },
                  h("div", { class: "t", text: server.label }),
                  h("div", { class: "s path", text: [server.baseUrl, server.keySaved ? `key ending ${server.keyHint}` : ""].filter(Boolean).join(" · ") })),
                h("span", { class: "sp" }),
                h("span", { class: "count", text: countText(server) }),
                h("button", { class: "btn sm ghost", type: "button", text: "Remove", "aria-label": `Remove ${server.label}`, onclick: () => removeServer(server) })),
              st.fresh?.endpoint.id === server.id ? freshNote(st.fresh) : null,
            ]),
        st.adding
          ? h("div", { class: "pad add-server" }, serverForm({ onAdd: addServer, onCancel: () => { st.adding = false; render(); } }))
          : h("button", { class: "srow add-row", type: "button", onclick: () => { st.adding = true; st.fresh = null; render(); body.querySelector(".add-server [aria-label='Address']")?.focus(); } },
            icon("plus"), h("div", { class: "txt" }, h("div", { class: "t", text: "Add a model server" }),
              h("div", { class: "s", text: "An address on your network, or a cloud provider's key." }))),
      ))),
    );
  };
  render();
  loadServers();
  return { el: h("section", null, h("h1", { class: "title", style: { fontSize: "26px" }, text: "Models" }),
    h("p", { class: "lede", text: "The model the chat and agents use, and the servers you added." }), body) };
}

/* ---------- Mail ---------- */

const SEND_CHOICES = [
  { value: "immediate:0", label: "Send at once" },
  { value: "confirm:0", label: "Ask before sending" },
  { value: "undo:10", label: "Undo for 10 seconds" },
  { value: "undo:30", label: "Undo for 30 seconds" },
  { value: "undo:300", label: "Undo for 5 minutes" },
];

function accountForm({ onDone, account = null }) {
  const st = { guessing: false, note: "", error: "", busy: false, servers: Boolean(account) };
  const field = (label, input) => h("label", { class: "field" }, h("span", { text: label }), input);
  const email = h("input", { class: "input", type: "email", value: account?.address ?? "", placeholder: "you@example.com", "aria-label": "Email address", autocomplete: "off", spellcheck: "false" });
  const password = h("input", { class: "input", type: "password", placeholder: account ? "Leave empty to keep the saved one" : "App password", "aria-label": "Password", autocomplete: "new-password" });
  const imapHost = h("input", { class: "input", type: "text", value: account?.host ?? "", "aria-label": "Incoming server", spellcheck: "false" });
  const imapPort = h("input", { class: "input", type: "number", value: account?.port ?? 993, "aria-label": "Incoming port" });
  const smtpHost = h("input", { class: "input", type: "text", value: account?.smtpHost ?? "", "aria-label": "Outgoing server", spellcheck: "false" });
  const smtpPort = h("input", { class: "input", type: "number", value: account?.smtpPort ?? 465, "aria-label": "Outgoing port" });
  let imapTls = account?.useTls ?? true;
  let smtpTls = account?.smtpUseTls ?? true;
  const username = h("input", { class: "input", type: "text", value: account?.username ?? "", placeholder: "Same as the address", "aria-label": "User name", spellcheck: "false" });
  const body = h("div");
  // Updated in place, so a guess that finishes while the person clicks
  // something never replaces the button under their pointer.
  const noteEl = h("p", { class: "sub", style: { margin: "6px 0 0" } });
  let lastGuessed = "";

  const guess = async () => {
    const address = email.value.trim();
    if (!address.includes("@") || account || address === lastGuessed) return;
    lastGuessed = address;
    st.guessing = true;
    try {
      const g = await api.get(`/api/mail/guess?email=${encodeURIComponent(address)}`);
      imapHost.value = g.imapHost ?? "";
      imapPort.value = g.imapPort ?? 993;
      imapTls = g.imapTls ?? true;
      smtpHost.value = g.smtpHost ?? "";
      smtpPort.value = g.smtpPort ?? 465;
      smtpTls = g.smtpTls ?? true;
      st.note = g.note ?? "";
    } catch {
      st.note = "";
    } finally {
      st.guessing = false;
      noteEl.textContent = st.note;
      noteEl.hidden = !st.note;
    }
  };
  email.addEventListener("change", guess);
  email.addEventListener("blur", guess);

  const submit = async (event) => {
    event.preventDefault();
    if (!imapHost.value.trim()) await guess();
    st.busy = true;
    st.error = "";
    render();
    const address = email.value.trim();
    try {
      const { account: saved } = await api.post("/api/mail/accounts", {
        id: account?.id, name: address, address, host: imapHost.value.trim(), port: Number(imapPort.value) || null, useTls: imapTls,
        username: username.value.trim(), password: password.value, smtpHost: smtpHost.value.trim(), smtpPort: Number(smtpPort.value) || null,
        smtpUseTls: smtpTls, smtpUsername: username.value.trim(), smtpPassword: password.value, enabled: true,
      });
      try {
        await api.post(`/api/mail/accounts/${saved.id}/test`);
      } catch (error) {
        st.error = `Saved, but it could not sign in: ${error.message}`;
        st.busy = false;
        st.servers = true;
        render();
        onDone?.(saved, false);
        return;
      }
      onDone?.(saved, true);
    } catch (error) {
      st.error = error.message;
      st.busy = false;
      render();
    }
  };

  const tlsSwitch = (get, set, label) => switchEl({ on: get(), label, onChange: (on) => set(on) });
  const render = () => mount(body,
    field("Email address", email),
    field("Password", password),
    h("p", { class: "sub", style: { margin: "6px 0 0" }, text: "Most providers want an app password. Make one in your account's security settings." }),
    noteEl,
    h("button", { class: "more", type: "button", text: st.servers ? "Hide server settings" : "Server settings", onclick: () => { st.servers = !st.servers; render(); } }),
    st.servers ? h("div", { class: "server-fields" },
      h("div", { class: "field-row" }, field("Incoming server (IMAP)", imapHost), field("Port", imapPort),
        h("label", { class: "field tls" }, h("span", { text: "TLS" }), tlsSwitch(() => imapTls, (on) => { imapTls = on; }, "Incoming TLS"))),
      h("div", { class: "field-row" }, field("Outgoing server (SMTP)", smtpHost), field("Port", smtpPort),
        h("label", { class: "field tls" }, h("span", { text: "TLS" }), tlsSwitch(() => smtpTls, (on) => { smtpTls = on; }, "Outgoing TLS"))),
      field("User name", username)) : null,
    st.error ? errorLine(st.error) : null,
    h("div", { class: "actions" },
      h("button", { class: "btn ghost sm", type: "button", text: "Cancel", onclick: () => onDone?.(null, false) }),
      h("button", { class: "btn primary sm", type: "submit", disabled: st.busy || null, text: st.busy ? "Signing in..." : account ? "Save" : "Add account" })));
  noteEl.hidden = true;
  render();
  return h("form", { class: "pad account-form", onsubmit: submit }, body);
}

/** Add a mailbox from classic Outlook on this PC: pick one, it is added and synced. */
function outlookForm({ stores, onDone }) {
  const st = { busy: "", error: "" };
  const body = h("div");

  const add = async (store) => {
    st.busy = store.id;
    st.error = "";
    render();
    try {
      const { account } = await api.post("/api/mail/accounts", { provider: "outlook", store: store.id });
      try {
        await api.post(`/api/mail/accounts/${account.id}/sync`, { folder: "INBOX" });
      } catch (error) {
        onDone?.(account, false, error.message);
        return;
      }
      onDone?.(account, true);
    } catch (error) {
      st.error = error.message;
      st.busy = "";
      render();
    }
  };

  const render = () => mount(body,
    h("p", { class: "sub", style: { margin: "0 0 8px" }, text: "Mail is read and sent through Outlook. No password needed." }),
    stores.length
      ? stores.map((store) => h("div", { class: "srow" },
        icon("mail"),
        h("div", { class: "txt" },
          h("div", { class: "t", text: store.name || store.address }),
          h("div", { class: "s", text: store.address && store.address !== store.name ? store.address : "In Outlook on this PC" })),
        h("span", { class: "sp" }),
        h("button", { class: "btn primary sm", type: "button", disabled: st.busy ? true : null, "aria-label": `Add ${store.name || store.address}`,
          text: st.busy === store.id ? "Adding..." : "Add", onclick: () => add(store) })))
      : h("p", { class: "faint", style: { margin: 0 }, text: "Outlook has no mailbox open." }),
    st.error ? errorLine(st.error) : null,
    h("div", { class: "actions" },
      h("button", { class: "btn ghost sm", type: "button", text: "Cancel", onclick: () => onDone?.(null, false) })));
  render();
  return h("div", { class: "pad account-form outlook-form" }, body);
}

function mailSection() {
  const body = h("div");
  let accounts = null;
  let adding = false;
  let editing = null;
  let error = "";
  // Shown only when classic Outlook on this PC can be used.
  let outlook = null;
  let kind = "imap";
  // What the attachment rule has saved so far (src/mailsave.py status).
  let saved = null;

  const loadOutlook = async () => {
    try {
      outlook = await api.get("/api/mail/outlook/status");
    } catch {
      outlook = null;
    }
    if (!outlook?.available) kind = "imap";
    render();
  };

  const load = async () => {
    try {
      const data = await api.get("/api/mail/accounts");
      accounts = data.accounts ?? [];
      saved = data.settings?.mailSave ?? null;
      error = "";
    } catch (e) {
      accounts = [];
      error = e.message;
    }
    render();
  };

  const remove = async (account) => {
    const where = account.provider === "outlook" ? "in Outlook" : "on the server";
    if (!window.confirm(`Remove ${account.address || account.name}? Mail stays ${where}; the copy here is deleted.`)) return;
    try {
      await api.del(`/api/mail/accounts/${account.id}`);
      await load();
      toast("Removed.");
    } catch (e) {
      toast(e.message);
    }
  };

  const status = (account) => {
    if (account.lastError) return `Could not sync: ${account.lastError}`;
    if (account.lastSyncAt) return `Synced ${new Date(account.lastSyncAt).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}`;
    return "Not synced yet";
  };

  const render = () => {
    const prefs = store.state.boot?.prefs ?? {};
    const sendMode = prefs.mailSendMode ?? "undo";
    const sendValue = `${sendMode}:${sendMode === "undo" ? prefs.mailSendDelay ?? 300 : 0}`;
    const sendSelect = h("select", { class: "input", style: { width: "220px" }, "aria-label": "When I press Send", onchange: async (event) => {
      const [mode, delay] = event.target.value.split(":");
      try {
        await savePrefs({ mailSendMode: mode, mailSendDelay: Number(delay) });
        toast("Saved.");
      } catch (e) {
        toast(e.message);
      }
    } }, SEND_CHOICES.map((c) => h("option", { value: c.value, selected: c.value === sendValue || null, text: c.label })));
    if (!SEND_CHOICES.some((c) => c.value === sendValue)) {
      sendSelect.prepend(h("option", { value: sendValue, selected: true, text: `Undo for ${prefs.mailSendDelay} seconds` }));
    }
    mount(body,
      h("div", { class: "group" }, h("h3", { text: "Accounts" }), h("div", { class: "card" },
        accounts === null ? h("p", { class: "pad faint", style: { margin: 0 }, text: "Loading..." }) : null,
        (accounts ?? []).map((account) => editing === account.id
          ? accountForm({ account, onDone: async () => { editing = null; await load(); } })
          : h("div", { class: "srow" },
            h("span", { class: "av", "aria-hidden": "true", text: (account.address || account.name || "?").slice(0, 1).toUpperCase() }),
            h("div", { class: "txt" },
              h("div", { class: "t", text: account.address || account.name }),
              h("div", { class: "s", text: `${account.provider === "outlook" ? "Outlook on this PC" : account.host} · ${status(account)}` })),
            h("span", { class: "sp" }),
            account.provider === "outlook" ? null
              : h("button", { class: "btn sm ghost", type: "button", text: "Edit", onclick: () => { editing = account.id; render(); } }),
            h("button", { class: "btn sm ghost", type: "button", text: "Remove", "aria-label": `Remove ${account.address || account.name}`, onclick: () => remove(account) }))),
        adding && outlook?.available
          ? h("div", { class: "pad add-kind" }, seg([{ value: "imap", label: "Email (IMAP)" }, { value: "outlook", label: "Outlook on this PC" }], kind,
            (value) => { kind = value; render(); }, "Account type"))
          : null,
        adding && kind === "outlook" && outlook?.available
          ? outlookForm({ stores: outlook.stores ?? [], onDone: async (saved, ok, problem) => {
            if (saved) toast(ok ? "Account added. Fetching mail." : `Added, but the first sync failed: ${problem}`);
            adding = false;
            kind = "imap";
            await load();
          } })
          : null,
        adding && kind !== "outlook"
          ? accountForm({ onDone: async (saved, ok) => {
            adding = !saved ? false : !ok;
            if (saved) toast(ok ? "Account added. Fetching mail." : "Saved. Fix the sign-in below.");
            if (saved && !ok) editing = saved.id;
            adding = false;
            await load();
          } })
          : null,
        adding ? null
          : h("button", { class: "srow add-row", type: "button", onclick: () => { adding = true; render(); } },
            icon("plus"), h("div", { class: "txt" }, h("div", { class: "t", text: "Add an account" }), h("div", { class: "s", text: "Any email with IMAP: Gmail, iCloud, Fastmail and most others." }))),
      )),
      error ? errorLine(error) : null,
      h("div", { class: "group" }, h("h3", { text: "Reading" }), h("div", { class: "card" },
        h("div", { class: "srow" },
          h("div", { class: "txt" }, h("div", { class: "t", text: "Images" }), h("div", { class: "s", text: "Tracking pixels are always removed." })),
          h("span", { class: "sp" }),
          seg([{ value: "always", label: "Show" }, { value: "blocked", label: "On click" }, { value: "text", label: "Text only" }], prefs.mailRender ?? "always",
            async (value) => { try { await savePrefs({ mailRender: value }); } catch (e) { toast(e.message); } }, "Images")),
        h("div", { class: "srow" },
          h("div", { class: "t", text: "Mark as read when opened" }),
          h("span", { class: "sp" }),
          switchEl({ on: prefs.mailMarkRead !== false, label: "Mark as read when opened", onChange: (on) => savePrefs({ mailMarkRead: on }) })),
      )),
      attachmentsGroup(prefs),
      h("div", { class: "group" }, h("h3", { text: "Sending" }), h("div", { class: "card" },
        h("div", { class: "srow" }, h("div", { class: "t", text: "When I press Send" }), h("span", { class: "sp" }), sendSelect))),
      advancedOn() ? h("div", { class: "group" }, h("h3", { text: "Fetching" }), h("div", { class: "card" },
        h("div", { class: "srow" },
          h("div", { class: "txt" }, h("div", { class: "t", text: "Fetch mail in the background" }), h("div", { class: "s", text: "Also while no window is open." })),
          h("span", { class: "sp" }),
          switchEl({ on: prefs.mailAutoFetch !== false, label: "Fetch mail in the background", onChange: (on) => savePrefs({ mailAutoFetch: on }) })),
        h("div", { class: "srow" },
          h("div", { class: "txt" }, h("div", { class: "t", text: "Push mail (IDLE)" }), h("div", { class: "s", text: "New mail arrives at once where the server allows it." })),
          h("span", { class: "sp" }),
          switchEl({ on: prefs.mailIdle !== false, label: "Push mail", onChange: (on) => savePrefs({ mailIdle: on }) })))) : null,
    );
  };

  const savePref = async (change, input) => {
    try {
      await savePrefs(change);
      toast("Saved.");
      render();
    } catch (e) {
      toast(e.message);
      if (input) input.focus();
    }
  };

  const attachmentsGroup = (prefs) => {
    const choice = prefs.mailSaveAttachments ?? "off";
    const folder = h("input", { class: "input save-folder", value: prefs.mailSaveFolder ?? "Attachments", "aria-label": "Attachments folder",
      spellcheck: "false", autocomplete: "off", onchange: (event) => savePref({ mailSaveFolder: event.target.value }, event.target) });
    const senders = h("textarea", { class: "input save-senders", rows: 3, "aria-label": "Senders", spellcheck: "false",
      placeholder: "sam@example.com\n@example.com",
      onchange: (event) => savePref({ mailSaveSenders: event.target.value.split(/[\n,;]/).map((line) => line.trim()).filter(Boolean) }, event.target) });
    senders.value = (prefs.mailSaveSenders ?? []).join("\n");
    return h("div", { class: "group" }, h("h3", { text: "Attachments" }), h("div", { class: "card" },
      h("div", { class: "srow" },
        h("div", { class: "txt" }, h("div", { class: "t", text: "Save to the Vault automatically" }), h("div", { class: "s", text: saveStatus(choice, saved) })),
        h("span", { class: "sp" }),
        seg([{ value: "off", label: "Off" }, { value: "all", label: "Everyone" }, { value: "senders", label: "Some senders" }], choice,
          (value) => savePref({ mailSaveAttachments: value }), "Save attachments automatically")),
      choice === "off" ? null : h("div", { class: "srow" },
        h("div", { class: "txt" }, h("div", { class: "t", text: "Folder" }), h("div", { class: "s", text: "Inside the Vault, made if it is not there." })),
        h("span", { class: "sp" }), folder),
      choice === "senders" ? h("div", { class: "srow srow-top" },
        h("div", { class: "txt" }, h("div", { class: "t", text: "Senders" }),
          h("div", { class: "s", text: "One per line. An address, or @example.com for everyone there." })),
        h("span", { class: "sp" }), senders) : null));
  };

  render();
  load();
  loadOutlook();
  const offAdv = store.on("advanced", render);
  const offLive = store.on("live:mail", () => { if (!adding && !editing) load(); });
  return {
    el: h("section", null, h("h1", { class: "title", style: { fontSize: "26px" }, text: "Mail" }),
    h("p", { class: "lede", text: "Your accounts, and how mail is shown and sent." }), body),
    dispose: () => { offAdv(); offLive(); },
  };
}

/** The line under "Save to the Vault automatically". */
export function saveStatus(choice, saved) {
  if (choice === "off") return "Attachments of new mail go into a Vault folder as they arrive.";
  const skipped = "Programs, scripts, macro files and small pictures such as logos are left out.";
  if (!saved?.saved) return `Nothing saved yet. ${skipped}`;
  const when = saved.lastAt ? new Date(saved.lastAt).toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "";
  return `${saved.saved} ${saved.saved === 1 ? "file" : "files"} saved so far${when ? `, the last on ${when}` : ""}. ${skipped}`;
}

/* ---------- Calendar ---------- */

const REFRESH_CHOICES = [5, 15, 30, 60];

function agoText(ms, now = Date.now()) {
  const minutes = Math.round((now - ms) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  return new Date(ms).toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

/** "CalDAV · caldav.nordvik.example · can edit", "Calendar link · read only · updated 5 min ago". */
export function calendarStatus(calendar, now = Date.now()) {
  if (calendar.kind === "local") return "On this computer · can edit";
  const where = calendar.kind === "caldav" ? `CalDAV · ${calendar.host}` : calendar.kind === "outlook" ? "Outlook on this PC" : "Calendar link";
  if (calendar.lastError) return `${where} · Could not refresh: ${calendar.lastError}`;
  const updated = calendar.lastSyncAt ? ` · updated ${agoText(calendar.lastSyncAt, now)}` : "";
  return `${where} · ${calendar.readOnly ? "read only" : "can edit"}${updated}`;
}

function calendarForm({ calendar, onDone }) {
  const st = { busy: false, error: "" };
  const field = (label, input) => h("label", { class: "field" }, h("span", { text: label }), input);
  const name = h("input", { class: "input", value: calendar.name, "aria-label": "Name", autocomplete: "off" });
  const username = h("input", { class: "input", value: calendar.username ?? "", "aria-label": "User name", spellcheck: "false", autocomplete: "off" });
  const password = h("input", { class: "input", type: "password", placeholder: "Leave empty to keep the saved one", "aria-label": "App password", autocomplete: "new-password" });
  const link = h("input", { class: "input", placeholder: "Paste a new link to replace it", "aria-label": "Calendar link", spellcheck: "false" });
  const body = h("div");

  const submit = async (event) => {
    event.preventDefault();
    st.busy = true;
    st.error = "";
    render();
    const change = { name: name.value.trim() };
    if (calendar.kind === "caldav") {
      change.username = username.value.trim();
      if (password.value) change.password = password.value;
    }
    if (calendar.kind === "ics" && link.value.trim()) change.address = link.value.trim();
    try {
      const { calendar: saved } = await api.patch(`/api/calendar/calendars/${calendar.id}`, change);
      onDone?.(saved);
    } catch (error) {
      st.error = error.message;
      st.busy = false;
      render();
    }
  };

  const render = () => mount(body,
    field("Name", name),
    calendar.kind === "caldav" ? [field("User name", username), field("App password", password)] : null,
    calendar.kind === "ics" ? field("Calendar link", link) : null,
    st.error ? errorLine(st.error) : null,
    h("div", { class: "actions" },
      h("button", { class: "btn ghost sm", type: "button", text: "Cancel", onclick: () => onDone?.(null) }),
      h("button", { class: "btn primary sm", type: "submit", disabled: st.busy || null, text: st.busy ? "Saving..." : "Save" })));
  render();
  return h("form", { class: "pad account-form", onsubmit: submit, "aria-label": `Edit ${calendar.name}` }, body);
}

/** Calendars in classic Outlook on this PC, each with Add until it is added. */
function outlookCalendarRows({ found, onAdded }) {
  const st = { busy: "", error: "" };
  const body = h("div");
  const add = async (calendar) => {
    st.busy = calendar.id;
    st.error = "";
    render();
    try {
      const answer = await api.post("/api/calendar/calendars", { kind: "outlook", storeId: calendar.storeId, folderId: calendar.id });
      toast(`Added ${answer.calendars?.[0]?.name ?? calendar.name}.`);
      onAdded?.();
    } catch (error) {
      st.error = error.message;
    }
    st.busy = "";
    render();
  };
  const render = () => mount(body,
    found.calendars.map((calendar) => h("div", { class: "srow" },
      icon("calendar"),
      h("div", { class: "txt" },
        h("div", { class: "t", text: calendar.default ? `${calendar.name} (main)` : calendar.name }),
        h("div", { class: "s", text: calendar.store })),
      h("span", { class: "sp" }),
      calendar.added ? h("span", { class: "faint small", text: "Added" })
        : h("button", { class: "btn sm", type: "button", disabled: st.busy ? true : null, "aria-label": `Add ${calendar.path} from Outlook`,
          text: st.busy === calendar.id ? "Adding..." : "Add", onclick: () => add(calendar) }))),
    st.error ? h("div", { class: "pad" }, errorLine(st.error)) : null);
  render();
  return body;
}

function addCalendarCard({ onAdded }) {
  const st = { needsLogin: false, busy: false, error: "" };
  const address = h("input", { class: "input", placeholder: "CalDAV address or a calendar link (.ics)", "aria-label": "Calendar address", spellcheck: "false", autocomplete: "off" });
  const username = h("input", { class: "input", placeholder: "Usually your email address", "aria-label": "User name", spellcheck: "false", autocomplete: "off" });
  const password = h("input", { class: "input", type: "password", placeholder: "App password", "aria-label": "App password", autocomplete: "new-password" });
  const body = h("div");
  const field = (label, input) => h("label", { class: "field" }, h("span", { text: label }), input);

  const added = (calendars) => {
    address.value = "";
    username.value = "";
    password.value = "";
    st.needsLogin = false;
    st.busy = false;
    const names = calendars.map((c) => c.name);
    toast(names.length === 1 ? `Added ${names[0]}.` : `Added ${names.slice(0, -1).join(", ")} and ${names.at(-1)}.`);
    onAdded?.();
    render();
  };

  const submit = async (event) => {
    event.preventDefault();
    if (!address.value.trim()) {
      st.error = "Type the calendar's address.";
      render();
      return;
    }
    st.busy = true;
    st.error = "";
    render();
    try {
      const body = { address: address.value.trim() };
      if (st.needsLogin) Object.assign(body, { username: username.value.trim(), password: password.value });
      const answer = await api.post("/api/calendar/calendars", body);
      if (answer.needsLogin) {
        st.needsLogin = true;
        st.busy = false;
        render();
        username.focus();
        return;
      }
      added(answer.calendars ?? []);
    } catch (error) {
      st.error = error.message;
      st.busy = false;
      render();
    }
  };

  const keepLocal = async () => {
    try {
      const answer = await api.post("/api/calendar/calendars", { kind: "local", name: "My calendar" });
      added(answer.calendars ?? []);
    } catch (error) {
      toast(error.message);
    }
  };

  const render = () => mount(body,
    h("div", { class: "cal-add-t", text: "Add a calendar" }),
    h("div", { class: "inline" }, address,
      st.needsLogin ? null : h("button", { class: "btn primary", type: "submit", disabled: st.busy || null, text: st.busy ? "Adding..." : "Add" })),
    st.needsLogin ? h("div", { class: "cal-login" },
      h("p", { class: "sub", style: { margin: "8px 0 0" }, text: "This server wants a user name and an app password. Make one in your account's security settings." }),
      field("User name", username), field("App password", password),
      h("div", { class: "actions" },
        h("button", { class: "btn ghost sm", type: "button", text: "Cancel", onclick: () => { st.needsLogin = false; st.error = ""; render(); } }),
        h("button", { class: "btn primary sm", type: "submit", disabled: st.busy || null, text: st.busy ? "Connecting..." : "Connect" }))) : null,
    st.error ? errorLine(st.error) : null,
    h("p", { class: "faint cal-add-local" }, "Or ",
      h("button", { class: "more cal-local", type: "button", text: "keep a calendar on this computer only", onclick: keepLocal }), "."));
  render();
  return h("form", { class: "pad", onsubmit: submit, "aria-label": "Add a calendar" }, body);
}

function calendarSection() {
  const body = h("div");
  let calendars = null;
  let editing = null;
  let error = "";
  const refreshing = new Set();
  // Shown only when classic Outlook on this PC can be used.
  let outlook = null;

  const loadOutlook = async () => {
    try {
      outlook = await api.get("/api/calendar/outlook");
    } catch {
      outlook = null;
    }
    render();
  };

  const load = async () => {
    try {
      calendars = (await api.get("/api/calendar/calendars")).calendars ?? [];
      error = "";
    } catch (e) {
      calendars = [];
      error = e.message;
    }
    render();
  };

  const refresh = async (calendar) => {
    refreshing.add(calendar.id);
    render();
    try {
      await api.post(`/api/calendar/calendars/${calendar.id}/refresh`);
      toast(`${calendar.name} is up to date.`);
    } catch (e) {
      toast(e.message);
    }
    refreshing.delete(calendar.id);
    await load();
  };

  const remove = async (calendar) => {
    const what = calendar.kind === "local" ? "Its events are deleted." : "Its events stay where they came from; the copy here is deleted.";
    if (!window.confirm(`Remove ${calendar.name}? ${what}`)) return;
    try {
      await api.del(`/api/calendar/calendars/${calendar.id}`);
      toast("Removed.");
      await load();
      if (calendar.kind === "outlook") loadOutlook();
    } catch (e) {
      toast(e.message);
    }
  };

  const render = () => {
    const prefs = store.state.boot?.prefs ?? {};
    const minutes = Number(prefs.calendarRefreshMinutes ?? 15);
    const choices = REFRESH_CHOICES.includes(minutes) ? REFRESH_CHOICES : [...REFRESH_CHOICES, minutes].sort((a, b) => a - b);
    mount(body,
      h("div", { class: "group" }, h("h3", { text: "Calendars" }), h("div", { class: "card" },
        calendars === null ? h("p", { class: "pad faint", style: { margin: 0 }, text: "Loading..." })
          : calendars.length === 0 ? h("p", { class: "pad faint", style: { margin: 0 }, text: "No calendars yet. Add one below." }) : null,
        (calendars ?? []).map((calendar) => editing === calendar.id
          ? calendarForm({ calendar, onDone: async (saved) => { editing = null; if (saved) toast("Saved."); await load(); } })
          : h("div", { class: "srow" },
            h("span", { class: `sw${calendar.readOnly ? " ro" : ""}`, "aria-hidden": "true" }),
            h("div", { class: "txt" },
              h("div", { class: "t", text: calendar.name }),
              h("div", { class: "s", text: calendarStatus(calendar) })),
            h("span", { class: "sp" }),
            h("button", { class: "btn sm ghost", type: "button", text: "Edit", "aria-label": `Edit ${calendar.name}`, onclick: () => { editing = calendar.id; render(); } }),
            calendar.kind === "local" ? null : h("button", { class: "btn sm ghost", type: "button", disabled: refreshing.has(calendar.id) || null,
              text: refreshing.has(calendar.id) ? "Refreshing..." : "Refresh", "aria-label": `Refresh ${calendar.name}`, onclick: () => refresh(calendar) }),
            h("button", { class: "btn sm ghost", type: "button", text: "Remove", "aria-label": `Remove ${calendar.name}`, onclick: () => remove(calendar) }))),
      )),
      error ? errorLine(error) : null,
      outlook?.available && outlook.calendars.length ? h("div", { class: "group" }, h("h3", { text: "Outlook on this PC" }),
        h("p", { class: "sub", style: { margin: "0 0 8px" }, text: "Read and changed through Outlook. Meetings you send go out from Outlook." }),
        h("div", { class: "card" }, outlookCalendarRows({ found: outlook, onAdded: () => { load(); loadOutlook(); } }))) : null,
      h("div", { class: "group" }, h("div", { class: "card" }, addCalendarCard({ onAdded: load }))),
      h("div", { class: "group" }, h("h3", { text: "View" }), h("div", { class: "card" },
        h("div", { class: "srow" },
          h("div", { class: "txt" }, h("div", { class: "t", text: "Only show weekdays" }), h("div", { class: "s", text: "Week and month leave out the weekend." })),
          h("span", { class: "sp" }),
          switchEl({ on: prefs.calendarWeekdays === true, label: "Only show weekdays", onChange: (on) => savePrefs({ calendarWeekdays: on }) })))),
      advancedOn() ? h("div", { class: "group" }, h("h3", { text: "Refreshing" }), h("div", { class: "card" },
        h("div", { class: "srow" },
          h("div", { class: "txt" }, h("div", { class: "t", text: "Read calendars again every" }), h("div", { class: "s", text: "Calendar links, CalDAV and Outlook calendars." })),
          h("span", { class: "sp" }),
          h("select", { class: "input", style: { width: "140px" }, "aria-label": "Read calendars again every", onchange: async (event) => {
            try {
              await savePrefs({ calendarRefreshMinutes: Number(event.target.value) });
              toast("Saved.");
            } catch (e) {
              toast(e.message);
            }
          } }, choices.map((m) => h("option", { value: String(m), selected: m === minutes || null, text: `${m} minutes` })))))) : null,
    );
  };

  const savePref = async (change, input) => {
    try {
      await savePrefs(change);
      toast("Saved.");
      render();
    } catch (e) {
      toast(e.message);
      if (input) input.focus();
    }
  };

  const attachmentsGroup = (prefs) => {
    const choice = prefs.mailSaveAttachments ?? "off";
    const folder = h("input", { class: "input save-folder", value: prefs.mailSaveFolder ?? "Attachments", "aria-label": "Attachments folder",
      spellcheck: "false", autocomplete: "off", onchange: (event) => savePref({ mailSaveFolder: event.target.value }, event.target) });
    const senders = h("textarea", { class: "input save-senders", rows: 3, "aria-label": "Senders", spellcheck: "false",
      placeholder: "sam@example.com\n@example.com",
      onchange: (event) => savePref({ mailSaveSenders: event.target.value.split(/[\n,;]/).map((line) => line.trim()).filter(Boolean) }, event.target) });
    senders.value = (prefs.mailSaveSenders ?? []).join("\n");
    return h("div", { class: "group" }, h("h3", { text: "Attachments" }), h("div", { class: "card" },
      h("div", { class: "srow" },
        h("div", { class: "txt" }, h("div", { class: "t", text: "Save to the Vault automatically" }), h("div", { class: "s", text: saveStatus(choice, saved) })),
        h("span", { class: "sp" }),
        seg([{ value: "off", label: "Off" }, { value: "all", label: "Everyone" }, { value: "senders", label: "Some senders" }], choice,
          (value) => savePref({ mailSaveAttachments: value }), "Save attachments automatically")),
      choice === "off" ? null : h("div", { class: "srow" },
        h("div", { class: "txt" }, h("div", { class: "t", text: "Folder" }), h("div", { class: "s", text: "Inside the Vault, made if it is not there." })),
        h("span", { class: "sp" }), folder),
      choice === "senders" ? h("div", { class: "srow srow-top" },
        h("div", { class: "txt" }, h("div", { class: "t", text: "Senders" }),
          h("div", { class: "s", text: "One per line. An address, or @example.com for everyone there." })),
        h("span", { class: "sp" }), senders) : null));
  };

  render();
  load();
  loadOutlook();
  const offAdv = store.on("advanced", render);
  const offLive = store.on("live:calendar", () => { if (!editing && !refreshing.size) load(); });
  return {
    el: h("section", null, h("h1", { class: "title", style: { fontSize: "26px" }, text: "Calendar" }),
    h("p", { class: "lede", text: "Your calendars and calendar links." }), body),
    dispose: () => { offAdv(); offLive(); },
  };
}

/* ---------- Privacy ---------- */

const PURPOSES = {
  chat: "Chat", setup: "Setup", search: "Web search", mail: "Mail", "mail images": "Mail images", calendar: "Calendar", agent: "Agent",
  graph: "Graphify", update: "Updates", docker: "Docker", skill: "Skills", connection: "Connection", helper: "Helper program", other: "Other",
};

/** "connection:GitHub" is "Connection: GitHub"; "helper:GitHub" is "Helper program: GitHub". */
export function purposeLabel(purpose) {
  const [kind, ...rest] = String(purpose || "other").split(":");
  const name = rest.join(":").trim();
  const label = PURPOSES[kind] ?? kind;
  return name && (kind === "connection" || kind === "helper") ? `${label}: ${name}` : PURPOSES[purpose] ?? label;
}
const RESULTS = { sent: "Sent", failed: "Failed", blocked: "Blocked" };

function logTable(entries) {
  if (!entries.length) {
    return h("p", { class: "pad faint", style: { margin: 0 }, text: "Nothing has left this computer." });
  }
  return h("table", { class: "t log" },
    h("thead", null, h("tr", null, ["When", "To", "Why", "Sent", "Result"].map((label, i) => h("th", { class: i === 3 ? "num" : null, text: label })))),
    h("tbody", null, entries.map((e) => h("tr", null,
      h("td", { class: "mono", title: new Date(e.at).toLocaleString("en-US") }, `${dayLabel(e.at) === "Today" ? "" : `${dayLabel(e.at)} `}${clockTime(e.at)}`),
      h("td", { class: "host", title: `${e.host}${e.path || ""}` }, e.host),
      h("td", { class: "why", title: purposeLabel(e.purpose), text: purposeLabel(e.purpose) }),
      h("td", { class: "num", text: e.result === "blocked" ? "" : bytes(e.bytesOut) }),
      h("td", { class: `res-${e.result}`, title: e.reason || null, text: RESULTS[e.result] ?? e.result }),
    ))),
  );
}

function privacySection() {
  const body = h("div");
  let entries = null;
  let error = "";

  const load = async () => {
    try {
      const data = await api.get("/api/egress/log?days=7&limit=300");
      entries = data.entries ?? [];
      store.setEgress({ today: data.today, blockedToday: data.blockedToday, keep: data.keep });
      error = "";
    } catch (e) {
      error = e.message;
    }
    render();
  };

  const render = () => {
    const prefs = store.state.boot?.prefs ?? {};
    const today = store.state.boot?.egress ?? {};
    const advanced = advancedOn();
    const hostInput = h("input", { class: "input", type: "text", placeholder: "api.example.com", "aria-label": "Host name", spellcheck: "false" });
    const addHost = async (event) => {
      event.preventDefault();
      const host = hostInput.value.trim();
      if (!host) return;
      try {
        await savePrefs({ allowedHosts: [...(prefs.allowedHosts ?? []), host] });
        render();
      } catch (e) {
        toast(e.message);
      }
    };
    const removeHost = async (host) => {
      await savePrefs({ allowedHosts: (prefs.allowedHosts ?? []).filter((x) => x !== host) });
      render();
    };
    const count = Number(today.today) || 0;
    const blocked = Number(today.blockedToday) || 0;
    mount(body,
      h("p", { class: "lede", text: `${count === 0 ? "Nothing" : count === 1 ? "1 request" : `${count} requests`} left this computer today.${blocked ? ` ${blocked} blocked.` : ""}` }),
      others,
      hostOnly(h("div", { class: "group" }, h("h3", { text: "Network" }), h("div", { class: "card" },
        h("div", { class: "srow" },
          h("div", { class: "txt" }, h("div", { class: "t", text: "Only allow places I turned on" }), h("div", { class: "s", text: "Everything else is blocked and listed below." })),
          h("span", { class: "sp" }),
          switchEl({ on: prefs.networkPolicy === "allowed", label: "Only allow places I turned on", disabled: prefs.networkPolicy === "loopback",
            onChange: async (on) => { await savePrefs({ networkPolicy: on ? "allowed" : "open" }); render(); } }),
        ),
        prefs.networkPolicy === "allowed" ? h("div", { class: "pad" },
          h("div", { class: "s faint small", text: "Allowed places. Your model provider and mail servers are added when you set them up." }),
          h("form", { class: "inline", onsubmit: addHost }, hostInput, h("button", { class: "btn", type: "submit", text: "Add" })),
          h("div", { class: "chips" }, (prefs.allowedHosts ?? []).map((host) => h("span", { class: "chip" }, host,
            h("button", { type: "button", "aria-label": `Remove ${host}`, onclick: () => removeHost(host) }, icon("close", { size: 12 }))))),
        ) : null,
        advanced ? h("div", { class: "srow" },
          h("div", { class: "txt" }, h("div", { class: "t", text: "This computer only" }), h("div", { class: "s", text: "Blocks your own network and the internet." })),
          h("span", { class: "sp" }),
          switchEl({ on: prefs.networkPolicy === "loopback", label: "This computer only",
            onChange: async (on) => { await savePrefs({ networkPolicy: on ? "loopback" : "open" }); render(); } }),
        ) : null,
        advanced ? h("div", { class: "srow" },
          h("div", { class: "txt" }, h("div", { class: "t", text: "Log" }), h("div", { class: "s", text: "What the list below keeps." })),
          h("span", { class: "sp" }),
          seg([{ value: "public", label: "Leaving" }, { value: "all", label: "Everything" }, { value: "off", label: "Off" }], prefs.egressLog ?? "public",
            async (value) => { try { await savePrefs({ egressLog: value }); } catch (e) { toast(e.message); } }, "Log"),
        ) : null,
      ))),
      h("div", { class: "group" },
        h("div", { class: "group-head" },
          h("h3", { text: "Last 7 days" }),
          entries?.length ? h("button", { class: "btn sm ghost", type: "button", text: "Clear", onclick: async () => {
            try {
              store.setEgress(await api.del("/api/egress/log"));
              entries = [];
              render();
            } catch (e) {
              toast(e.message);
            }
          } }) : null),
        h("div", { class: "card" }, entries === null ? h("p", { class: "pad faint", style: { margin: 0 }, text: "Loading..." }) : logTable(entries)),
        error ? errorLine(error) : null,
      ),
    );
  };

  const others = otherDevicesGroup();
  render();
  load();
  let timer = null;
  const offLive = store.on("live:egress", () => {
    clearTimeout(timer);
    timer = setTimeout(load, 300);
  });
  const offAdv = store.on("advanced", render);
  return {
    el: h("section", null, h("h1", { class: "title", style: { fontSize: "26px" }, text: "Privacy" }), body),
    dispose: () => { offLive(); offAdv(); clearTimeout(timer); },
  };
}

/* ---------- General ---------- */

function generalSection() {
  const body = h("div");
  let changing = false;

  const render = () => {
    const boot = store.state.boot ?? {};
    const vault = boot.vault;
    const theme = window.__athenaTheme?.get() ?? boot.prefs?.theme ?? "system";
    mount(body,
      h("div", { class: "group" }, h("div", { class: "card" },
        h("div", { class: "srow" },
          icon("folder"),
          h("div", { class: "txt" },
            h("div", { class: "t", text: "Vault" }),
            h("div", { class: "s path", title: vault?.path ?? "", text: vault ? vault.display ?? tildePath(vault.path) : "Not chosen" })),
          h("span", { class: "sp" }),
          store.remote() ? null : h("button", { class: "btn sm", type: "button", text: changing ? "Done" : "Change", onclick: () => { changing = !changing; render(); } }),
        ),
        vault && !vault.exists ? h("div", { class: "pad" }, errorLine("This folder is missing. Choose it again or pick another.")) : null,
        changing ? h("div", { class: "pad" }, vaultPicker({
          current: vault,
          onChosen: (chosen) => { store.state.boot.vault = chosen; changing = false; render(); toast("Vault saved."); },
        })) : null,
        h("div", { class: "srow" },
          h("div", { class: "t", text: "Appearance" }),
          h("span", { class: "sp" }),
          seg([{ value: "light", label: "Light" }, { value: "dark", label: "Dark" }, { value: "system", label: "System" }], theme, async (value) => {
            window.__athenaTheme?.set(value);
            try {
              await savePrefs({ theme: value });
            } catch (e) {
              toast(e.message);
            }
          }, "Appearance"),
        ),
        hostOnly(h("div", null, webSearchRows(boot.prefs ?? {}, render))),
        graphRows(),
        hostOnly(h("div", null, pythonRow())),
      )),
      background.el,
      updates.el,
    );
  };
  const background = backgroundGroup();
  const updates = updateGroup();
  render();
  return { el: h("section", null, h("h1", { class: "title", style: { fontSize: "26px" }, text: "General" }),
    h("p", { class: "lede", text: "The Vault, the look, web search and updates." }), body),
  dispose: () => { updates.dispose?.(); background.dispose?.(); } };
}

/* ---------- Running in the background (in General, desktop app only) ---------- */

function backgroundGroup() {
  const wrap = h("div", { class: "group", hidden: true });
  let data = null;
  const change = async (changes) => {
    data = await api.patch("/api/background", changes);
    paint();
  };
  const paint = () => {
    wrap.hidden = !data?.available || store.remote();
    if (wrap.hidden) return;
    mount(wrap, h("h3", { text: "When the window closes" }), h("div", { class: "card" },
      h("div", { class: "srow" },
        h("div", { class: "txt" }, h("div", { class: "t", text: "Keep running in the background" }),
          h("div", { class: "s", text: "Closing the window leaves an icon in the menu bar, with Open and Quit. Schedules and other devices keep working." })),
        h("span", { class: "sp" }),
        switchEl({ on: data.keepRunning, label: "Keep running in the background", onChange: (on) => change({ keepRunning: on }) })),
      h("div", { class: "srow" },
        h("div", { class: "txt" }, h("div", { class: "t", text: "Open at login" }),
          h("div", { class: "s", text: "Starts with no window after the computer restarts, so it is always there." })),
        h("span", { class: "sp" }),
        switchEl({ on: data.openAtLogin, label: "Open at login", onChange: (on) => change({ openAtLogin: on }) }))));
  };
  api.get("/api/background").then((got) => { data = got; paint(); }, () => {});
  const off = store.on("live:prefs", async (event) => {
    if (!event?.keys?.includes("keepRunning")) return;
    try {
      data = await api.get("/api/background");
      paint();
    } catch {
      /* stays as it was */
    }
  });
  return { el: wrap, dispose: off };
}

/* ---------- Updates (in General) ---------- */

/** What is running, whether GitHub has newer code, and the Update button.
 *  After an update through the launcher the app restarts; the page waits
 *  for it to answer with the new commit, then reloads. The desktop app
 *  (`packaged`) checks GitHub's releases instead and links to the new one. */
function updateGroup() {
  const wrap = h("div", { class: "group" });
  let data = null;
  let checking = false;
  let error = "";
  let waiting = null;

  const version = () => {
    const here = data?.local ?? {};
    if (!here.git) return store.state.boot?.version ?? "";
    const day = here.dateMs ? new Date(here.dateMs).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }) : "";
    return [here.branch, here.short, day].filter(Boolean).join(" · ");
  };

  const state = () => {
    if (!data) return "Loading...";
    if (data.busy === "restarting") return "Restarting with the new version...";
    if (data.busy === "updating") return "Updating...";
    if (data.busy === "downloading") return data.percent ? `Downloading the new version: ${data.percent}%` : "Downloading the new version...";
    if (data.busy === "installing") return "Installing the new version. Project Athena starts again by itself.";
    if (data.status === "available" && data.packaged) return `Version ${data.release?.version ?? ""} is available.`;
    if (data.status === "available") return data.behind === 1 ? "1 update available." : `${data.behind} updates available.`;
    if (data.status === "current") return data.checkedAt ? `Up to date. Checked ${dayLabel(data.checkedAt).toLowerCase()} at ${clockTime(data.checkedAt)}.` : "Up to date.";
    if (data.status === "ahead") return "This copy is newer than GitHub.";
    if (data.status === "diverged") return "This copy and GitHub have different changes.";
    return "Not checked yet.";
  };

  const waitForRestart = (before) => {
    clearInterval(waiting);
    const started = Date.now();
    waiting = setInterval(async () => {
      if (Date.now() - started > 600_000) {
        clearInterval(waiting);
        error = "Project Athena did not come back. Start it again from Project Athena.cmd.";
        data = { ...data, busy: null };
        render();
        return;
      }
      try {
        const now = await api.get("/api/updates");
        if (now.local?.short && now.local.short !== before) {
          clearInterval(waiting);
          location.reload();
        }
      } catch {
        /* still restarting */
      }
    }, 1500);
  };

  const update = async () => {
    const before = data?.local?.short;
    data = { ...data, busy: "updating" };
    error = "";
    render();
    try {
      data = await api.post("/api/updates/apply");
      if (data.restarting) waitForRestart(before);
    } catch (e) {
      error = e.message;
      data = { ...data, busy: null };
    }
    render();
  };

  const checkNow = async () => {
    checking = true;
    error = "";
    render();
    try {
      data = await api.post("/api/updates/check");
    } catch (e) {
      error = e.message;
    }
    checking = false;
    render();
  };

  const render = () => {
    if (store.remote()) {
      // Only the computer Project Athena runs on installs updates; this page reloads when it has.
      mount(wrap, h("h3", { text: "Updates" }), h("div", { class: "card" }, h("div", { class: "srow" },
        h("div", { class: "txt" }, h("div", { class: "t", text: "Version" }), h("div", { class: "s mono update-version", text: store.state.boot?.version ?? "" })),
        h("span", { class: "sp" }),
        h("span", { class: "faint small", text: "Updates are installed on the computer Project Athena runs on." }))));
      return;
    }
    const prefs = store.state.boot?.prefs ?? {};
    const available = data?.status === "available";
    const busy = Boolean(data?.busy);
    const commits = data?.commits ?? [];
    mount(wrap,
      h("h3", { text: "Updates" }),
      h("div", { class: "card" },
        h("div", { class: "srow" },
          h("div", { class: "txt" }, h("div", { class: "t", text: "Version" }), h("div", { class: "s mono update-version", text: version() })),
          h("span", { class: "sp" }),
          h("button", { class: "btn sm", type: "button", text: checking ? "Checking..." : "Check now", disabled: checking || busy || null, onclick: checkNow })),
        h("div", { class: "srow" },
          h("div", { class: "txt" },
            h("div", { class: "t update-state", text: state() }),
            available && commits.length ? h("ul", { class: "update-list" },
              commits.slice(0, 5).map((c) => h("li", { text: c.title })),
              commits.length > 5 || data.behind > 5 ? h("li", { class: "faint", text: `and ${data.behind - 5} more` }) : null) : null),
          h("span", { class: "sp" }),
          available && data.packaged && !data.selfUpdate && data.release?.url ? h("a", {
            class: "btn sm primary update-download", href: data.release.url, target: "_blank", rel: "noopener noreferrer",
            text: "Download the new version",
          }) : available || data?.busy ? h("button", {
            class: "btn sm primary update-apply", type: "button", text: busy ? "Updating..." : "Update",
            disabled: busy || Boolean(data?.blocked) || null, title: data?.blocked || null, onclick: update,
          }) : null),
        available && data?.blocked ? h("div", { class: "pad" }, errorLine(data.blocked)) : null,
        data?.message ? h("div", { class: "pad s update-message", text: data.message }) : null,
        error || data?.error ? h("div", { class: "pad" }, errorLine(error || data.error)) : null,
        h("div", { class: "srow" },
          h("div", { class: "txt" }, h("div", { class: "t", text: "Check for updates" }),
            h("div", { class: "s", text: "Asks GitHub once a day, and gets the phone app when a phone updates. Each is listed in Privacy." })),
          h("span", { class: "sp" }),
          switchEl({ on: prefs.updateCheck !== false, label: "Check for updates",
            onChange: async (on) => { try { await savePrefs({ updateCheck: on }); } catch (e) { toast(e.message); } render(); } })),
      ));
  };

  const load = async () => {
    try {
      data = await api.get("/api/updates");
    } catch (e) {
      error = e.message;
    }
    render();
  };
  render();
  load();
  const off = store.on("live:updates", (event) => {
    // The desktop app's download: the bar moves without asking the server each time.
    if (data && event?.busy === "downloading" && typeof event.percent === "number") {
      data = { ...data, busy: "downloading", percent: event.percent };
      render();
      return;
    }
    if (!waiting) load();
  });
  return { el: wrap, dispose: () => { off(); clearInterval(waiting); } };
}

/* ---------- Knowledge graph (in General) ---------- */

const GRAPH_HELP = {
  links: "Maps notes, headings, links and properties. No model, nothing leaves this computer.",
  ai: "Also lets your default model read each note to find people, projects and ideas. Slower; a cloud model gets every note.",
  off: "No graph. Search and links still work.",
};

function graphRows() {
  const wrap = h("div", { class: "rows" });
  let status = null;
  let setting = "links";
  const describe = () => {
    const g = status?.graph ?? {};
    if (g.state === "ready") return `Ready${g.nodes ? `, ${g.nodes.toLocaleString("en-US")} nodes` : ""}.`;
    if (g.state === "running") return "Building now.";
    if (g.state === "error") return `Failed: ${g.error || "unknown error"}`;
    if (g.state === "unavailable") return "Graphify is not installed.";
    if (g.state === "off") return "Off.";
    return "Waiting for its next update.";
  };
  const render = () => mount(wrap,
    h("div", { class: "srow srow-pair" },
      h("div", { class: "txt" }, h("div", { class: "t", text: "Knowledge graph" }), h("div", { class: "s", text: GRAPH_HELP[setting] })),
      h("span", { class: "sp" }),
      seg([{ value: "links", label: "Links only" }, { value: "ai", label: "With AI" }, { value: "off", label: "Off" }], setting, async (value) => {
        try {
          setting = (await api.patch("/api/vault/graph", { model: value })).graphModel;
          render();
        } catch (e) {
          toast(e.message);
        }
      }, "Knowledge graph")),
    h("div", { class: "srow srow-sub" },
      h("div", { class: "s", text: describe() }),
      h("span", { class: "sp" }),
      h("button", { class: "btn sm", type: "button", text: "Rebuild", disabled: status?.graph?.state === "running" || status?.graph?.state === "unavailable" || null,
        onclick: async () => {
          try {
            await api.post("/api/vault/graph/rebuild");
            toast("Rebuilding the graph.");
          } catch (e) {
            toast(e.message);
          }
        } })));
  api.get("/api/vault/status").then((data) => { status = data; setting = data.graphModel ?? "links"; render(); }, () => render());
  render();
  return wrap;
}

/* ---------- Docker and Python (in General) ---------- */

/** Docker: not installed, installed but not running, or ready (src/dockerbox.py).
 *  When it is ready, Python goes to it unless the switch is off, and builds and
 *  tests (docker_run) always run in it. */
function pythonRow() {
  const wrap = h("div", { class: "rows" });
  let status = null;
  let error = "";
  let timer = 0;
  let checking = false;
  const inDocker = () => status?.mode === "docker";
  const words = () => {
    if (!status) return "Looking for Docker...";
    const version = status.version ? `Docker ${status.version}` : "Docker";
    if (!status.installed) return "Docker is not on this computer. Python runs contained, in a folder of its own, and builds and tests are off.";
    if (!status.docker) return "Docker is installed but not running. Open Docker Desktop, then Check again.";
    if (status.fetching) return `${version} is running. Building the Python image...`;
    if (!status.image) return `${version} is running, so builds and tests can use it. Get the Python image to run Python in it too.`;
    if (!status.wanted) return `${version} is running. Builds and tests use it; Python runs contained.`;
    return `${version} is running. Python, builds and tests run in it.`;
  };
  const checkAgain = async () => {
    checking = true;
    render();
    await load(true);
    checking = false;
    render();
  };
  const render = () => mount(wrap,
    h("div", { class: "srow", dataset: { row: "python" } },
      h("div", { class: "txt" },
        h("div", { class: "t", text: `Python: ${inDocker() ? "Docker" : "contained"}` }),
        h("div", { class: "s", text: words() })),
      h("span", { class: "sp" }),
      status && !status.installed ? h("a", { class: "btn sm ghost", href: "https://www.docker.com/products/docker-desktop/", target: "_blank",
        rel: "noopener noreferrer", text: "Get Docker" }) : null,
      status && !status.docker ? h("button", { class: "btn sm", type: "button", text: checking ? "Checking..." : "Check again",
        disabled: checking || null, onclick: checkAgain }) : null,
      status?.docker && !status.image ? h("button", { class: "btn sm", type: "button", text: status.fetching ? "Building..." : "Get the image",
        disabled: status.fetching || null, onclick: fetchImage }) : null),
    status?.docker && status.image ? h("div", { class: "srow", dataset: { row: "python-docker" } },
      h("div", { class: "txt" },
        h("div", { class: "t", text: "Run Python in Docker" }),
        h("div", { class: "s", text: "Chat, agents, workflows and schedules. Off: Python runs contained." })),
      h("span", { class: "sp" }),
      switchEl({ on: status.wanted, label: "Run Python in Docker", onChange: async (on) => {
        try {
          await savePrefs({ pythonDocker: on });
          await load(true);
        } catch (e) {
          toast(e.message);
        }
      } })) : null,
    error || status?.fetchError ? h("div", { class: "pad" }, errorLine(error || status.fetchError)) : null);
  const load = async (refresh = false) => {
    try {
      status = await api.get(`/api/schedules/python${refresh ? "?refresh=true" : ""}`);
      error = "";
    } catch (e) {
      error = e.message;
    }
    render();
    clearTimeout(timer);
    if (status?.fetching && wrap.isConnected) timer = setTimeout(() => load(true), 3000);
  };
  const fetchImage = async () => {
    error = "";
    try {
      status = await api.post("/api/schedules/python/fetch");
      toast("Building the Python image. It is listed in Privacy.");
    } catch (e) {
      error = e.message;
    }
    render();
    clearTimeout(timer);
    if (status?.fetching) timer = setTimeout(() => load(true), 3000);
  };
  render();
  load();
  return wrap;
}

/* ---------- Web search (in General) ---------- */

const ENGINES = [
  { value: "duckduckgo", label: "DuckDuckGo" },
  { value: "searxng", label: "SearXNG" },
  { value: "brave", label: "Brave" },
];

function webSearchRows(prefs, rerender) {
  const engine = prefs.searchEngine ?? "duckduckgo";
  const rows = [h("div", { class: "srow" },
    h("div", { class: "txt" }, h("div", { class: "t", text: "Web search" }),
      h("div", { class: "s", text: engine === "duckduckgo" ? "No setup needed." : engine === "searxng" ? "Your own SearXNG server." : "Needs a Brave Search API key." })),
    h("span", { class: "sp" }),
    seg(ENGINES, engine, async (value) => {
      try {
        await savePrefs({ searchEngine: value });
        rerender();
      } catch (e) {
        toast(e.message);
      }
    }, "Web search"))];
  if (engine === "searxng") {
    const input = h("input", { class: "input", type: "url", value: prefs.searxngUrl ?? "", placeholder: "http://127.0.0.1:8888", "aria-label": "SearXNG address", spellcheck: "false" });
    rows.push(h("form", { class: "pad inline", onsubmit: async (event) => {
      event.preventDefault();
      try {
        await savePrefs({ searxngUrl: input.value });
        toast("Saved.");
      } catch (e) {
        toast(e.message);
      }
    } }, input, h("button", { class: "btn", type: "submit", text: "Save" })));
  }
  if (engine === "brave") {
    const input = h("input", { class: "input", type: "password", placeholder: "Brave Search API key", "aria-label": "Brave Search API key", autocomplete: "off" });
    const note = h("span", { class: "faint small" });
    api.get("/api/prefs/search-key").then((r) => { note.textContent = r.saved ? "A key is saved." : ""; }, () => {});
    rows.push(h("form", { class: "pad inline", onsubmit: async (event) => {
      event.preventDefault();
      try {
        await api.post("/api/prefs/search-key", { key: input.value });
        input.value = "";
        note.textContent = "A key is saved.";
      } catch (e) {
        toast(e.message);
      }
    } }, input, h("button", { class: "btn", type: "submit", text: "Save" }), note));
  }
  return rows;
}

/* ---------- Page ---------- */

const BUILDERS = {
  models: modelsSection, mail: mailSection, calendar: calendarSection, connections: connectionsSection, skills: skillsSection, memory: memorySection,
  claude: claudeSection, devices: devicesSection, privacy: privacySection, general: generalSection,
};

export function renderSettings(route) {
  const name = BUILDERS[route.sub] ? route.sub : "models";
  const section = BUILDERS[name]();
  // On another device, what changes the computer itself is shown but not changed (core/middleware.py).
  if (HOST_SECTIONS.has(name)) hostOnly(section.el);
  const advanced = switchEl({
    on: advancedOn(), label: "Show advanced settings",
    onChange: (on) => {
      try {
        localStorage.setItem(ADVANCED_KEY, on ? "1" : "0");
      } catch {
        /* private mode: the switch still works for this page */
      }
      store.emit("advanced", on);
    },
  });
  const el = h("section", { class: "view" }, h("div", { class: "settings" },
    h("nav", { class: "snav", "aria-label": "Settings sections" },
      SECTIONS.map((s) => h("a", { class: "nav", href: `#/settings/${s.name}`, "aria-current": s.name === name ? "page" : null, text: s.label })),
      h("label", { class: "adv" }, advanced, "Show advanced"),
    ),
    h("div", { class: "spane" }, h("div", { class: "wrap fade" }, HOST_SECTIONS.has(name) ? hostNote() : null, section.el)),
  ));
  return { el, dispose: section.dispose };
}
