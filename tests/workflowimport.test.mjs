/** Workflow import: the check screen before anything is made, the choice for a folder whose scripts are already
 * there, and the summary on the editor (static/js/views/flowfile.js, plan docs/PLAN-workflow-import.md). */

import assert from "node:assert/strict";
import { baseState, byText, calls, click, done, goTo, settle, startPage, test, text } from "./_env.mjs";

const NOW = Date.now();
const FILE = { format: "project-athena-workflow", version: 2, name: "Weekly campaign report", graph: { nodes: [], edges: [] }, agents: [],
  vault: { folders: ["Scripts"], files: [] } };
const CHECK = {
  name: "Weekly campaign report", steps: 3, vault: true, skipped: 0,
  agents: { made: ["Report writer"], used: ["Note reader"], plain: ["Checker"] },
  folders: ["Campaigns/Inputs"],
  files: { new: ["Campaigns/Inputs/prep.py"], same: ["Scripts/helper.py"] },
  conflicts: [
    { folder: "Scripts", files: ["Scripts/units.py"], copy: "Scripts 2", canCopy: true },
    { folder: "Big", files: ["Big/a.py", "Big/b.py"], copy: "Big 2", canCopy: false, why: "Over 100 MB, too big to copy." },
  ],
};
const SUMMARY = {
  vault: true, agents: { made: ["Report writer"], used: ["Note reader"], plain: ["Checker"] },
  folders: ["Campaigns/Inputs", "Scripts 2"], files: ["Campaigns/Inputs/prep.py", "Scripts 2/units.py"], replaced: ["Big"], kept: [],
  copies: [{ folder: "Scripts", copy: "Scripts 2" }], steps: ["Sum"], skipped: 0,
};
const MADE = { id: "w9", name: "Weekly campaign report", description: "", enabled: true, starred: false, template: "", createdAt: NOW, updatedAt: NOW,
  lastRunAt: null, running: false, problems: [],
  graph: { nodes: [{ id: "sum", kind: "python", label: "Sum", code: "print(1)" }], edges: [], layout: { sum: { x: 120, y: 120 } } } };

const routes = {
  "GET /api/state": () => baseState(),
  "GET /api/egress/summary": () => baseState().egress,
  "GET /api/chat/sessions": () => ({ sessions: [] }),
  "GET /api/agents": () => ({ agents: [], needs: [], templates: [], abilities: [], services: { vault: true } }),
  "GET /api/workflows": () => ({ workflows: [], needs: [], examples: [], services: { vault: true }, inserts: {} }),
  "POST /api/workflows/import/check": () => ({ check: CHECK }),
  "POST /api/workflows/import": () => ({ workflow: MADE, summary: SUMMARY }),
  "GET /api/workflows/w9": () => ({ workflow: MADE, runs: [] }),
};

const { document } = await startPage({ routes, hash: "#/agents/workflows" });
await settle(80);

const dialog = () => document.querySelector(".wfi[role='dialog']");
const conflict = (folder) => dialog().querySelector(`.wfi-conflict[data-folder='${folder}']`);
const lines = (root) => Object.fromEntries([...root.querySelectorAll(".wfi-line")].map((l) => [text(l.querySelector(".wfi-label")), text(l.querySelector(".wfi-items"))]));

async function choose(content) {
  const input = document.querySelector("input[type='file'][aria-label='Workflow file']");
  Object.defineProperty(input, "files", { value: [{ name: "report.workflow.json", text: async () => content }], configurable: true });
  input.dispatchEvent(new window.Event("change"));
  await settle(80);
}

await test("a file that is not JSON says so and opens nothing", async () => {
  await choose("not json");
  assert.equal(text(document.querySelector(".toast")), "That file is not a Project Athena workflow.");
  assert.equal(dialog(), null);
});

await test("choosing a file shows what it makes, and nothing is imported yet", async () => {
  await choose(JSON.stringify(FILE));
  assert.deepEqual(calls.filter((c) => c.path === "/api/workflows/import/check").at(-1).body, { workflow: FILE });
  assert.equal(calls.filter((c) => c.path === "/api/workflows/import").length, 0);
  assert.equal(dialog().getAttribute("aria-modal"), "true");
  assert.equal(text(dialog().querySelector("h2")), "Import Weekly campaign report");
  assert.equal(text(dialog().querySelector(".wfi-head p")), "3 steps");
  assert.deepEqual(lines(dialog()), {
    "Makes agents": "Report writer", "Uses yours": "Note reader", "Makes plain agents": "Checker",
    "Makes folders": "Vault/Campaigns/Inputs", "Adds scripts": "Vault/Campaigns/Inputs/prep.py", "Already there": "Vault/Scripts/helper.py",
  });
  assert.equal(text(dialog().querySelector(".wfi-note")), "Checker is not in the file, so it gets no instructions. Write them after the import.");
  assert.equal(document.activeElement, byText(".wfi button", "Import"), "Import has the focus");
});

await test("a folder with other versions of its scripts offers Keep both, Replace and Use mine, Keep both first", async () => {
  const scripts = conflict("Scripts");
  assert.equal(text(scripts.querySelector(".wfi-conflict-t")), "Vault/Scripts already has a different units.py.");
  assert.deepEqual([...scripts.querySelectorAll(".seg button")].map(text), ["Keep both", "Replace", "Use mine"]);
  assert.equal(scripts.querySelector(".seg [aria-pressed='true']").textContent, "Keep both");
  assert.equal(text(scripts.querySelector(".wfi-why")),
    "Your folder stays as it is. A copy, Scripts 2, gets the imported scripts, and the workflow uses the copy.");
  click(byText(".wfi-conflict[data-folder='Scripts'] .seg button", "Use mine"));
  assert.equal(text(scripts.querySelector(".wfi-why")), "Nothing is written there. The workflow uses your scripts.");
  click(byText(".wfi-conflict[data-folder='Scripts'] .seg button", "Replace"));
  assert.equal(text(scripts.querySelector(".wfi-why")), "The imported scripts overwrite yours. Other files in the folder stay.");
  click(byText(".wfi-conflict[data-folder='Scripts'] .seg button", "Keep both"));
});

await test("a folder too big to copy offers only Replace and Use mine, and says why", () => {
  const big = conflict("Big");
  assert.equal(text(big.querySelector(".wfi-conflict-t")), "Vault/Big already has different a.py, b.py.");
  assert.deepEqual([...big.querySelectorAll(".seg button")].map(text), ["Replace", "Use mine"]);
  assert.match(text(big), /Over 100 MB, too big to copy\./);
});

await test("Cancel and Escape close it without importing", async () => {
  click(byText(".wfi button", "Cancel"));
  assert.equal(dialog(), null);
  await choose(JSON.stringify(FILE));
  document.querySelector(".wfi-scrim").dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  assert.equal(dialog(), null);
  assert.equal(calls.filter((c) => c.path === "/api/workflows/import").length, 0);
});

await test("an import that fails says why in the screen and lets the person try again", async () => {
  routes["POST /api/workflows/import"] = () => {
    throw { status: 400, kind: "bad-request", message: "Vault/Big cannot be copied. Choose Replace or Use mine." };
  };
  await choose(JSON.stringify(FILE));
  click(byText(".wfi button", "Import"));
  await settle(80);
  assert.ok(dialog(), "it stays open");
  assert.match(text(dialog().querySelector(".error")), /cannot be copied/);
  assert.equal(byText(".wfi button", "Import").disabled, false);
  click(byText(".wfi button", "Cancel"));
});

await test("Import sends the choices, opens the editor and shows what it made, once", async () => {
  routes["POST /api/workflows/import"] = () => ({ workflow: MADE, summary: SUMMARY });
  await choose(JSON.stringify(FILE));
  click(byText(".wfi-conflict[data-folder='Big'] .seg button", "Use mine"));
  click(byText(".wfi button", "Import"));
  await settle(150);
  assert.deepEqual(calls.filter((c) => c.path === "/api/workflows/import").at(-1).body, { workflow: FILE, choices: { Scripts: "both", Big: "mine" } });
  assert.equal(dialog(), null);
  assert.equal(window.location.hash, "#/agents/workflows/w9/edit");
  const card = document.querySelector(".wf-stage .wfi-done");
  assert.ok(card, "the editor shows the summary");
  assert.equal(text(card.querySelector("h2")), "Imported Weekly campaign report");
  assert.deepEqual(lines(card), {
    "Made agents": "Report writer", "Used yours": "Note reader", "Made folders": "Vault/Campaigns/Inputs, Vault/Scripts 2",
    "Added scripts": "Vault/Campaigns/Inputs/prep.py, Vault/Scripts 2/units.py", "Replaced in": "Vault/Big",
  });
  assert.equal(card.querySelector(".wfi-line a").getAttribute("href").startsWith("#/vault/"), true);
  assert.match(text(card), /Vault\/Scripts: kept both, the workflow uses Vault\/Scripts 2\./);
  assert.match(text(card), /Pointed at the copy: Sum\. Open it to look\./);
  assert.match(text(card), /Check these: Checker has no instructions yet\./);
  click(card.querySelector("[aria-label='Close']"));
  assert.equal(document.querySelector(".wfi-done"), null);
  await goTo("#/agents/workflows");
  await settle(60);
  await goTo("#/agents/workflows/w9/edit");
  await settle(100);
  assert.equal(document.querySelector(".wfi-done"), null, "only once");
});

await test("with no Vault the screen and the summary say the files are left out", async () => {
  routes["POST /api/workflows/import/check"] = () => ({ check: { ...CHECK, vault: false, folders: [], files: { new: [], same: [] }, conflicts: [],
    agents: { made: [], used: [], plain: [] }, skipped: 2 } });
  routes["POST /api/workflows/import"] = () => ({ workflow: MADE, summary: { ...SUMMARY, vault: false, folders: [], files: [], replaced: [], copies: [], steps: [],
    agents: { made: [], used: [], plain: [] } } });
  await goTo("#/agents/workflows");
  await settle(60);
  await choose(JSON.stringify(FILE));
  assert.equal(text(dialog().querySelector(".wfi-note")), "No Vault is set up, so the folders and scripts in the file are left out.");
  click(byText(".wfi button", "Import"));
  await settle(150);
  assert.match(text(document.querySelector(".wfi-done")), /No Vault is set up: the folders and scripts were left out\./);
});

done();
