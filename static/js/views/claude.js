/**
 * Settings, Claude Desktop: what Claude can and cannot do, the status (on or
 * off, extension built, the key, the last request), Install in Claude
 * Desktop, Download the extension, the config-file way with its snippet and
 * Copy, and Reset key. GET /api/claude (routes/claude_routes.py).
 *
 * Install builds the `.mcpb` into the data folder and opens it with the
 * system, so Claude Desktop offers to install it. The config-file way only
 * shows what to add: the person's own config file is never touched.
 */

import { api } from "../api.js";
import { clockTime, dayLabel, h, mount } from "../dom.js";
import { icon } from "../icons.js";
import * as store from "../store.js";
import { errorLine, switchEl, toast } from "../ui.js";

const REFUSED = {
  "(turned off)": "refused while it was off",
  "(wrong key)": "refused: an old key",
  "(unknown tool)": "a tool Project Athena does not have",
  "(other)": "something Project Athena does not offer",
};

const TOOL_WORDS = {
  initialize: "connected", "tools/list": "read the tools",
  list_agents: "listed agents", read_agent: "read an agent", create_agent: "proposed an agent", edit_agent: "proposed a change to an agent",
  list_workflows: "listed workflows", read_workflow: "read a workflow", create_workflow: "proposed a workflow", edit_workflow: "proposed a change to a workflow",
  list_schedules: "listed schedules", read_schedule: "read a schedule", create_schedule: "proposed a schedule", edit_schedule: "proposed a change to a schedule",
  list_apps: "listed apps", read_app: "read an app", create_app: "proposed an app", edit_app: "proposed a change to an app",
  run_agent: "ran an agent", run_workflow: "ran a workflow", list_runs: "listed runs", read_run: "read a run", stop_run: "stopped a run",
};
/** While Claude may run things, what it makes and changes applies at once. */
const RUN_WORDS = {
  create_agent: "made an agent", edit_agent: "changed an agent", create_workflow: "made a workflow", edit_workflow: "changed a workflow",
};

const ADVANCED_KEY = "athena-lite-advanced";

function advancedOn() {
  try {
    return localStorage.getItem(ADVANCED_KEY) === "1";
  } catch {
    return false;
  }
}

function when(ms) {
  if (!ms) return "";
  const day = dayLabel(ms);
  return `${day === "Today" ? "today" : day === "Yesterday" ? "yesterday" : day} at ${clockTime(ms)}`;
}

/** "Last request today at 09:41: proposed an agent." */
export function lastWords(last, runs = false) {
  if (!last) return "No requests from Claude yet.";
  const what = REFUSED[last.what] ?? (runs ? RUN_WORDS[last.what] : null) ?? TOOL_WORDS[last.what] ?? last.what;
  return `Last request ${when(last.at)}: ${what}.`;
}

/** The status line under Claude Desktop. */
export function statusWords(status) {
  const parts = [status.enabled ? "On" : "Off"];
  parts.push(status.extension?.built ? `extension built ${when(status.extension.at)}` : "extension not built yet");
  return `${parts.join(", ")}.`;
}

export function claudeSection() {
  const body = h("div");
  const st = { status: null, error: "", config: null, busy: "" };
  /** The control that was used, so focus stays on it when the section is drawn again. */
  let focusAct = "";

  async function load() {
    try {
      st.status = await api.get("/api/claude");
      st.error = "";
    } catch (error) {
      st.error = error.message;
    }
    render();
  }

  async function act(name, run) {
    if (st.busy) return;
    focusAct = name;
    st.busy = name;
    render();
    try {
      await run();
    } catch (error) {
      toast(error.message);
    } finally {
      st.busy = "";
      render();
    }
  }

  const install = () => act("install", async () => {
    st.status = await api.post("/api/claude/install", {});
    toast("Claude Desktop should now offer to install Project Athena. Say Install there.");
  });

  const download = () => act("download", async () => {
    st.status = await api.post("/api/claude/build", {});
    const link = h("a", { href: "/api/claude/extension", download: "project-athena.mcpb", hidden: true });
    document.body.append(link);
    link.click();
    link.remove();
    toast("Open the downloaded file to install it in Claude Desktop.");
  });

  const showConfig = () => {
    if (st.config) {
      st.config = null;
      focusAct = "config";
      render();
      return;
    }
    act("config", async () => {
      const answer = await api.post("/api/claude/config", {});
      st.status = answer;
      st.config = answer.config;
    });
  };

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(st.config.text);
      toast("Copied.");
    } catch {
      toast("Could not copy. Select the text and copy it yourself.");
    }
  };

  const resetKey = () => {
    if (!window.confirm("Make a new key? Claude Desktop stops working until you install the extension again.")) return;
    act("reset", async () => {
      st.status = await api.post("/api/claude/reset-key", {});
      st.config = null;
      toast("New key made. Install the extension again.");
    });
  };

  const setOn = async (on) => {
    st.status = await api.patch("/api/claude", { enabled: on });
    focusAct = "switch";
    render();
  };

  const setRuns = async (on) => {
    try {
      st.status = await api.patch("/api/claude", { runs: on });
    } catch (error) {
      toast(error.message);
    }
    focusAct = "runs";
    render();
  };

  const onOff = (s) => {
    const sw = switchEl({ on: s.enabled, label: "Let Claude Desktop in", onChange: setOn });
    sw.dataset.act = "switch";
    return sw;
  };

  const can = (text, sub = "") => h("div", { class: "srow claude-can" }, icon("check"),
    h("div", { class: "txt" }, h("div", { class: "t", text }), sub ? h("div", { class: "s", text: sub }) : null));
  const never = (text) => h("div", { class: "srow claude-lock" }, icon("lock"), h("span", { text }));

  function render() {
    const s = st.status;
    if (!s) {
      mount(body, st.error ? errorLine(st.error) : h("p", { class: "faint", text: "Loading..." }));
      return;
    }
    const busy = (name, idle, working) => (st.busy === name ? working : idle);
    mount(body,
      h("div", { class: "group" }, h("div", { class: "card" },
        h("div", { class: "srow srow-pair" },
          icon("plug"),
          h("div", { class: "txt" },
            h("div", { class: "t", text: "Claude Desktop" }),
            h("div", { class: "s claude-status", text: statusWords(s) })),
          h("span", { class: "sp" }),
          onOff(s)),
        h("div", { class: "srow srow-sub claude-last" }, h("span", { class: "s", text: lastWords(s.last, s.runs) })),
        s.waiting ? h("div", { class: "srow claude-waiting" },
          h("span", { text: `${s.waiting} ${s.waiting === 1 ? "change waits" : "changes wait"} for you under Needs you.` }),
          h("span", { class: "sp" }),
          h("a", { class: "btn sm", href: "#/agents", text: "Open Needs you" })) : null,
        h("div", { class: "pad claude-acts" },
          h("button", { class: "btn primary", type: "button", dataset: { act: "install" }, disabled: st.busy ? true : null, onclick: install,
            text: busy("install", "Install in Claude Desktop", "Opening...") }),
          h("button", { class: "btn", type: "button", dataset: { act: "download" }, disabled: st.busy ? true : null, onclick: download,
            text: busy("download", "Download the extension", "Building...") }),
          h("button", { class: "btn ghost", type: "button", dataset: { act: "config" }, "aria-expanded": String(Boolean(st.config)), disabled: st.busy ? true : null,
            onclick: showConfig, text: st.config ? "Hide the config file" : "Use the config file instead" })),
        st.config ? h("div", { class: "pad claude-config" },
          h("p", { class: "s claude-config-t", text: "Add this to Claude Desktop's config file, then restart Claude Desktop. This way needs Node.js on this computer." }),
          h("pre", { class: "mono claude-snippet", tabindex: "0", "aria-label": "The lines to add", text: st.config.text }),
          h("div", { class: "claude-config-foot" },
            h("span", { class: "s" }, "The file is ", h("span", { class: "mono", text: st.config.file }), "."),
            h("span", { class: "sp" }),
            h("button", { class: "btn sm", type: "button", onclick: copy }, icon("copy", { size: 14 }), "Copy"))) : null)),
      s.runs
        ? h("div", { class: "group" }, h("h3", { text: "Claude can" }), h("div", { class: "card" },
          can("Create and edit agents and workflows", "They are ready to run at once."),
          can("Run agents and workflows", "And read how each run went: its steps, its answer, the files it made and why it failed."),
          can("Export workflows to a file", "With the scripts their Python steps name in the Vault. You import the file yourself."),
          can("Create and edit schedules"),
          can("Create and edit apps", "Their page, name and description. Never what you saved in them."),
          h("div", { class: "srow claude-can" }, icon("lock"),
            h("div", { class: "txt" }, h("div", { class: "t", text: "Schedules and apps wait for your OK" }),
              h("div", { class: "s", text: "They show under Needs you in Agents. So does an OK a run needs." })),
            h("span", { class: "sp" }), h("span", { class: "chip", text: "Always" }))))
        : h("div", { class: "group" }, h("h3", { text: "Claude can" }), h("div", { class: "card" },
          can("Create and edit agents and workflows"),
          can("Export workflows to a file", "With the scripts their Python steps name in the Vault. You import the file yourself."),
          can("Create and edit schedules"),
          can("Create and edit apps", "Their page, name and description. Never what you saved in them."),
          h("div", { class: "srow claude-can" }, icon("lock"),
            h("div", { class: "txt" }, h("div", { class: "t", text: "Changes wait for your OK" }),
              h("div", { class: "s", text: "They show under Needs you in Agents. Claude cannot start runs or turn anything on." })),
            h("span", { class: "sp" }), h("span", { class: "chip", text: "Always" })))),
      h("div", { class: "group" }, h("h3", { text: "Claude never sees" }), h("div", { class: "card" },
        never("Mail"), never("Calendar"), never("Chats"), never("Other files in the Vault"), never("What apps saved"),
        s.runs ? null : never("What runs did"), never("Connections, skills and keys"), never("Settings"),
        s.runs ? h("div", { class: "srow claude-note" },
          h("span", { class: "s", text: "A run's steps and answer can show what it read, such as an email or a file. Claude reads them when it checks a run." })) : null)),
      advancedOn() ? h("div", { class: "group" }, h("h3", { text: "Advanced" }), h("div", { class: "card" },
        h("div", { class: "srow" },
          h("div", { class: "txt" }, h("div", { class: "t", text: "Claude can run agents and workflows" }),
            h("div", { class: "s", text: "Off: everything Claude makes or changes waits under Needs you, and it never sees a run." })),
          h("span", { class: "sp" }),
          (() => {
            const sw = switchEl({ on: s.runs, label: "Claude can run agents and workflows", onChange: setRuns });
            sw.dataset.act = "runs";
            return sw;
          })()))) : null,
      h("div", { class: "group" }, h("h3", { text: "Key" }), h("div", { class: "card" },
        h("div", { class: "srow" }, icon("key"),
          h("div", { class: "txt" },
            h("div", { class: "t", text: "Key" }),
            h("div", { class: "s", text: s.key?.set ? `Made ${when(s.key.at)}. Claude Desktop sends it with every request.`
              : "Made when you install the extension." })),
          h("span", { class: "sp" }),
          s.key?.set ? h("button", { class: "btn sm", type: "button", dataset: { act: "reset" }, disabled: st.busy ? true : null, onclick: resetKey,
            text: busy("reset", "Reset key", "Resetting...") }) : null))),
      st.error ? errorLine(st.error) : null);
    const again = focusAct && !st.busy ? body.querySelector(`[data-act="${focusAct}"]`) : null;
    if (again) {
      again.focus();
      focusAct = "";
    }
  }

  render();
  load();
  let timer = 0;
  const offLive = store.on("live:claude", () => {
    clearTimeout(timer);
    timer = setTimeout(load, 300);
  });
  const offAdvanced = store.on("advanced", render);
  const offWaiting = store.on("live:agents", () => {
    clearTimeout(timer);
    timer = setTimeout(load, 300);
  });
  return {
    el: h("section", null, h("h1", { class: "title", style: { fontSize: "26px" }, text: "Claude Desktop" }),
      h("p", { class: "lede", text: "Let Claude Desktop build agents, workflows and apps here." }), body),
    dispose: () => { clearTimeout(timer); offLive?.(); offWaiting?.(); offAdvanced?.(); },
  };
}
