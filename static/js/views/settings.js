/**
 * Settings. Sections built so far: Models, Privacy, General. Later stages add
 * Mail, Calendar, Connections, Claude Desktop and Skills.
 */

import { api } from "../api.js";
import { bytes, clockTime, dayLabel, h, mount, tildePath } from "../dom.js";
import { icon } from "../icons.js";
import * as store from "../store.js";
import { errorLine, seg, switchEl, toast } from "../ui.js";
import { modelPicker, vaultPicker } from "./pickers.js";

export const SECTIONS = [
  { name: "models", label: "Models" },
  { name: "privacy", label: "Privacy" },
  { name: "general", label: "General" },
];

const ADVANCED_KEY = "athena-lite-advanced";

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
  let changing = false;
  let servers = null;

  const loadServers = async () => {
    try {
      servers = (await api.get("/api/endpoints")).endpoints ?? [];
    } catch {
      servers = [];
    }
    render();
  };

  const removeServer = async (server) => {
    if (!window.confirm(`Remove ${server.label}? Chats that used it will need another model.`)) return;
    try {
      await api.del(`/api/endpoints/${server.id}`);
      const state = await api.get("/api/state");
      store.state.boot.model = state.model;
      await loadServers();
      toast("Removed.");
    } catch (e) {
      toast(e.message);
    }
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
          h("button", { class: "btn sm", type: "button", text: changing ? "Done" : model ? "Change" : "Choose", onclick: () => { changing = !changing; render(); } }),
        ),
        changing ? h("div", { class: "pad" }, modelPicker({
          current: model,
          onSaved: (saved) => { store.state.boot.model = saved; changing = false; render(); loadServers(); toast("Model saved."); },
        })) : null,
      )),
      h("div", { class: "group" }, h("h3", { text: "Model servers" }), h("div", { class: "card" },
        servers === null ? h("p", { class: "pad faint", style: { margin: 0 }, text: "Loading..." })
          : servers.length === 0 ? h("p", { class: "pad faint", style: { margin: 0 }, text: "None added. Ollama and LM Studio on this computer are found on their own." })
            : servers.map((server) => h("div", { class: "srow" },
              icon(server.kind === "cloud" ? "key" : "chip"),
              h("div", { class: "txt" },
                h("div", { class: "t", text: server.label }),
                h("div", { class: "s path", text: [server.baseUrl, server.keySaved ? `key ending ${server.keyHint}` : ""].filter(Boolean).join(" · ") })),
              h("span", { class: "sp" }),
              h("button", { class: "btn sm ghost", type: "button", text: "Remove", "aria-label": `Remove ${server.label}`, onclick: () => removeServer(server) }))),
      )),
    );
  };
  render();
  loadServers();
  return { el: h("section", null, h("h1", { class: "title", style: { fontSize: "26px" }, text: "Models" }), body) };
}

/* ---------- Privacy ---------- */

const PURPOSES = { chat: "Chat", setup: "Setup", search: "Web search", mail: "Mail", calendar: "Calendar", agent: "Agent", graph: "Graphify", other: "Other" };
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
      h("td", { text: PURPOSES[e.purpose] ?? e.purpose }),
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
      h("div", { class: "group" }, h("h3", { text: "Network" }), h("div", { class: "card" },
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
      )),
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
          h("button", { class: "btn sm", type: "button", text: changing ? "Done" : "Change", onclick: () => { changing = !changing; render(); } }),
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
        webSearchRows(boot.prefs ?? {}, render),
        graphRows(),
        h("div", { class: "srow" }, h("div", { class: "t", text: "Version" }), h("span", { class: "sp" }), h("span", { class: "faint mono", text: boot.version ?? "" })),
      )),
    );
  };
  render();
  return { el: h("section", null, h("h1", { class: "title", style: { fontSize: "26px" }, text: "General" }), body) };
}

/* ---------- Knowledge graph (in General) ---------- */

const GRAPH_HELP = {
  links: "Maps notes, headings, links and properties. No model, nothing leaves this computer.",
  ai: "Also lets your default model read each note to find people, projects and ideas. Slower; a cloud model gets every note.",
  off: "No graph. Search and links still work.",
};

function graphRows() {
  const wrap = h("div");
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
    h("div", { class: "srow" },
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
    h("div", { class: "srow" },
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

const BUILDERS = { models: modelsSection, privacy: privacySection, general: generalSection };

export function renderSettings(route) {
  const name = BUILDERS[route.sub] ? route.sub : "models";
  const section = BUILDERS[name]();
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
    h("div", { class: "spane" }, h("div", { class: "wrap fade" }, section.el)),
  ));
  return { el, dispose: section.dispose };
}
