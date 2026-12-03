/**
 * Importing a workflow file (plan docs/PLAN-workflow-import.md): the check
 * screen before anything is made, and the summary card the editor shows once.
 *
 *   importFile(file, { onDone })  reads the file, asks the server what an import would
 *                                 do (POST /api/workflows/import/check), shows the check
 *                                 screen, imports with the person's choices and calls
 *                                 onDone(workflow)
 *   takeSummary(flowId)           the summary of an import just made, once
 *   summaryCard(summary, name, onClose)
 */

import { api } from "../api.js";
import { h } from "../dom.js";
import { icon } from "../icons.js";
import { seg, toast } from "../ui.js";
import { vaultHash } from "./vault.js";

const summaries = new Map();

/** The summary of the import that made this workflow, given once. */
export function takeSummary(flowId) {
  const summary = summaries.get(flowId) ?? null;
  summaries.delete(flowId);
  return summary;
}

const NOT_A_FILE = "That file is not a Project Athena workflow.";
const CHOICE_WORDS = {
  both: (c) => `Your folder stays as it is. A copy, ${c.copy}, gets the imported scripts, and the workflow uses the copy.`,
  replace: () => "The imported scripts overwrite yours. Other files in the folder stay.",
  mine: () => "Nothing is written there. The workflow uses your scripts.",
};

const names = (list) => list.join(", ");
const shown = (rel) => `Vault/${rel}`;

function line(label, items, link = null) {
  if (!items.length) return null;
  return h("li", { class: "wfi-line" }, h("span", { class: "wfi-label", text: label }),
    h("span", { class: "wfi-items" }, items.flatMap((item, i) => [i ? ", " : null,
      link ? h("a", { href: link(item), text: shown(item) }) : h("span", { text: item })]).filter(Boolean)));
}

/** The lines that have something in them, or nothing when none do. */
function list(...lines) {
  const kept = lines.filter(Boolean);
  return kept.length ? h("ul", { class: "wfi-list" }, kept) : null;
}

/** The check screen: what the import makes, and a choice for each folder with other versions of its scripts. */
function checkScreen(check, { onImport, onCancel }) {
  const choices = Object.fromEntries(check.conflicts.map((c) => [c.folder, c.canCopy ? "both" : "replace"]));
  const error = h("p", { class: "error", role: "alert", hidden: true });
  const go = h("button", { class: "btn primary", type: "button", text: "Import" });
  const agents = check.agents;
  const conflict = (c) => {
    const why = h("p", { class: "s wfi-why", text: CHOICE_WORDS[choices[c.folder]](c) });
    const options = [
      ...(c.canCopy ? [{ value: "both", label: "Keep both" }] : []),
      { value: "replace", label: "Replace" },
      { value: "mine", label: "Use mine" },
    ];
    const files = c.files.map((f) => f.split("/").pop());
    return h("div", { class: "wfi-conflict", dataset: { folder: c.folder } },
      h("p", { class: "wfi-conflict-t" }, h("span", { class: "mono", text: shown(c.folder || "") }),
        ` already has ${files.length === 1 ? "a different" : "different"} ${names(files)}.`),
      seg(options, choices[c.folder], (value) => { choices[c.folder] = value; why.textContent = CHOICE_WORDS[value](c); },
        `What to do with Vault/${c.folder}`),
      c.canCopy ? null : h("p", { class: "s faint", text: c.why || "It cannot be copied." }),
      why);
  };
  const scrim = h("div", { class: "wfi-scrim" });
  const card = h("div", { class: "wfi", role: "dialog", "aria-modal": "true", "aria-labelledby": "wfi-title" },
    h("header", { class: "wfi-head" },
      h("h2", { id: "wfi-title", text: `Import ${check.name}` }),
      h("p", { class: "s faint", text: `${check.steps} ${check.steps === 1 ? "step" : "steps"}` })),
    list(
      line("Makes agents", agents.made),
      line("Uses yours", agents.used),
      line("Makes plain agents", agents.plain),
      line("Makes folders", check.folders.map(shown)),
      line("Adds scripts", check.files.new.map(shown)),
      line("Already there", check.files.same.map(shown))),
    agents.plain.length ? h("p", { class: "s wfi-note", text: `${names(agents.plain)} ${agents.plain.length === 1 ? "is" : "are"} not in the file, so ${agents.plain.length === 1 ? "it gets" : "they get"} no instructions. Write them after the import.` }) : null,
    check.vault ? null : h("p", { class: "s wfi-note", text: "No Vault is set up, so the folders and scripts in the file are left out." }),
    check.conflicts.length ? h("div", { class: "wfi-conflicts" }, h("h3", { text: "Already in your Vault" }), check.conflicts.map(conflict)) : null,
    error,
    h("footer", { class: "wfi-foot" },
      h("button", { class: "btn ghost", type: "button", text: "Cancel", onclick: () => onCancel() }), go));
  go.addEventListener("click", async () => {
    go.disabled = true;
    error.hidden = true;
    try {
      await onImport(choices);
    } catch (e) {
      error.textContent = e.message;
      error.hidden = false;
      go.disabled = false;
    }
  });
  scrim.append(card);
  scrim.addEventListener("keydown", (event) => { if (event.key === "Escape") onCancel(); });
  scrim.addEventListener("click", (event) => { if (event.target === scrim) onCancel(); });
  return { el: scrim, focus: () => go.focus() };
}

/** Read a chosen file, show the check screen, import on Import. */
export async function importFile(file, { onDone }) {
  let workflow;
  try {
    workflow = JSON.parse(await file.text());
  } catch {
    toast(NOT_A_FILE);
    return;
  }
  let check;
  try {
    ({ check } = await api.post("/api/workflows/import/check", { workflow }));
  } catch (error) {
    toast(error.message);
    return;
  }
  const back = document.activeElement;
  const close = () => {
    screen.el.remove();
    back?.focus?.();
  };
  const screen = checkScreen(check, {
    onCancel: close,
    onImport: async (choices) => {
      const { workflow: made, summary } = await api.post("/api/workflows/import", { workflow, choices });
      summaries.set(made.id, summary);
      close();
      onDone(made);
    },
  });
  document.body.append(screen.el);
  screen.focus();
}

/** What an import made, shown once on top of the editor. */
export function summaryCard(summary, name, onClose) {
  const a = summary.agents ?? { made: [], used: [], plain: [] };
  const copies = (summary.copies ?? []).map((c) => `${shown(c.folder)}: kept both, the workflow uses ${shown(c.copy)}.`);
  return h("section", { class: "wfi-done", role: "status", "aria-label": "What the import made" },
    h("header", { class: "wfi-done-head" },
      icon("check", { size: 14 }),
      h("h2", { text: `Imported ${name}` }),
      h("span", { class: "sp" }),
      h("button", { class: "icon-btn", type: "button", "aria-label": "Close", title: "Close", onclick: onClose }, icon("close", { size: 14 }))),
    list(
      line("Made agents", a.made),
      line("Used yours", a.used),
      line("Made folders", summary.folders ?? [], vaultHash),
      line("Added scripts", summary.files ?? [], vaultHash),
      line("Replaced in", summary.replaced ?? [], vaultHash),
      line("Kept yours in", summary.kept ?? [], vaultHash)),
    copies.map((text) => h("p", { class: "s", text })),
    (summary.steps ?? []).length ? h("p", { class: "s", text: `Pointed at the copy: ${names(summary.steps)}. Open ${summary.steps.length === 1 ? "it" : "them"} to look.` }) : null,
    a.plain.length ? h("p", { class: "s wfi-note", text: `Check these: ${names(a.plain)} ${a.plain.length === 1 ? "has" : "have"} no instructions yet.` }) : null,
    summary.vault === false ? h("p", { class: "s wfi-note", text: "No Vault is set up: the folders and scripts were left out." }) : null);
}
