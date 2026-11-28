/** Skills: Settings, Skills (a GitHub link, a folder or a zip; what it holds before installing; the list with
 *  View, Remove and on/off) and the "Learn this skill" card under a chat message with a GitHub skill link. */

import assert from "node:assert/strict";
import { baseState, byText, calls, click, done, goTo, settle, startPage, test, text } from "./_env.mjs";

const NOW = Date.now();
let installed = [
  { name: "excel-formulas", title: "Excel formulas", description: "Writes and checks Excel formulas.", enabled: true, origin: "https://github.com/owner/kit/tree/main/excel-formulas",
    source: "github", installedAt: NOW, files: 3, hasScripts: false },
];
const STAGED = {
  token: "t1",
  skill: { name: "contract-review", title: "Contract review", description: "Checks a contract for risky terms. Use when reading a contract.",
    origin: "https://github.com/owner/skills/tree/main/contract-review", source: "github", total: 2400, skipped: [".git/config"], exists: false, hasScripts: true,
    files: [{ path: "SKILL.md", size: 1200 }, { path: "scripts/score.py", size: 1200 }] },
};
let previewAnswer = () => STAGED;

const routes = {
  "GET /api/state": () => baseState(),
  "GET /api/egress/summary": () => baseState().egress,
  "GET /api/chat/sessions": () => ({ sessions: [] }),
  "GET /api/skills": () => ({ skills: installed }),
  "POST /api/skills/preview": (body) => previewAnswer(body),
  "POST /api/skills/preview-zip": () => ({ ...STAGED, token: "t2" }),
  "POST /api/skills/install": (body) => {
    const skill = { ...STAGED.skill, enabled: true, installedAt: NOW, files: 2 };
    installed = [...installed.filter((s) => s.name !== skill.name), skill];
    return { skill, token: body.token };
  },
  "GET /api/skills/excel-formulas": () => ({ skill: installed[0], text: "---\nname: excel-formulas\ndescription: x\n---\n# Excel formulas\n\nUse **SUMIFS** for sums.",
    files: [{ path: "SKILL.md", size: 80 }, { path: "reference.md", size: 400 }] }),
  "PATCH /api/skills/excel-formulas": (body) => { installed = installed.map((s) => (s.name === "excel-formulas" ? { ...s, enabled: body.enabled } : s)); return { skill: installed[0] }; },
  "DELETE /api/skills/contract-review": () => { installed = installed.filter((s) => s.name !== "contract-review"); return { ok: true }; },
  "GET /api/chat/sessions/s-link": () => ({
    session: { id: "s-link", title: "Skill", createdAt: 1, updatedAt: 2, model: null, folders: [], running: false },
    messages: [
      { id: "m1", role: "user", text: "Can you learn https://github.com/owner/skills/tree/main/contract-review please?", attachments: [], at: NOW },
      { id: "m2", role: "assistant", text: "Sure.", steps: [], files: [], sources: [], notices: [], error: null, at: NOW },
      { id: "m3", role: "user", text: "And this repo: https://github.com/owner/tools is not a skill.", attachments: [], at: NOW },
    ],
  }),
  "GET /api/chat/models": () => ({ groups: [], default: baseState().model }),
  "GET /api/chat/sessions/s-asked": () => ({
    session: { id: "s-asked", title: "Install skills", createdAt: 1, updatedAt: 2, model: null, folders: [], running: false },
    messages: [
      { id: "q1", role: "user", text: "Install the useful ones from https://github.com/owner/skills/tree/main/skills please", attachments: [], at: NOW },
      { id: "q2", role: "assistant", text: "Installed two skills.", files: [], sources: [], notices: [], error: null, at: NOW,
        steps: [{ id: "x1", label: "Found 3 skills at owner/skills", status: "done", tool: "skill_browse" },
          { id: "x2", label: "Installed 2 skills", status: "done", tool: "skill_install" }] },
    ],
  }),
};

await startPage({ routes, hash: "#/settings/skills" });
const pane = () => document.querySelector(".spane");
const rowOf = (name) => [...pane().querySelectorAll(".skill-row")].find((n) => text(n.querySelector(".t")) === name);
const { skillLinks } = await import(new URL("../static/js/views/skills.js", import.meta.url).href);

await test("skill links are found in a message, other GitHub links are not", () => {
  assert.deepEqual(skillLinks("See https://github.com/owner/skills/tree/main/pdf-tools."), ["https://github.com/owner/skills/tree/main/pdf-tools"]);
  assert.deepEqual(skillLinks("https://github.com/owner/repo/blob/main/tools/SKILL.md"), ["https://github.com/owner/repo/blob/main/tools/SKILL.md"]);
  assert.deepEqual(skillLinks("https://raw.githubusercontent.com/owner/my-skill/main/SKILL.md"), ["https://raw.githubusercontent.com/owner/my-skill/main/SKILL.md"]);
  assert.deepEqual(skillLinks("https://github.com/owner/agent-skills"), ["https://github.com/owner/agent-skills"]);
  assert.deepEqual(skillLinks("https://github.com/owner/tools and https://example.com/skill"), []);
  assert.deepEqual(skillLinks("https://github.com/owner/skills/issues/3"), []);
});

await test("Skills lists what is installed, where it came from, with View, Remove and a switch", async () => {
  assert.equal(text(pane().querySelector("h1")), "Skills");
  assert.equal(text(pane().querySelector(".lede")), "Instructions for kinds of tasks. Paste a GitHub link here or in chat.");
  const row = rowOf("Excel formulas");
  assert.match(text(row.querySelector(".srow .s")), /^excel-formulas · From github\.com · added .+ · 3 files$/);
  assert.equal(text(row.querySelector(".skill-desc")), "Writes and checks Excel formulas.");
  const controls = [...row.querySelector(".srow").children].slice(-3);
  assert.deepEqual(controls.map((n) => n.matches(".switch") ? "switch" : text(n)), ["View", "Remove", "switch"]);
});

await test("Skills lists what you have first and the add box below, as Calendar and Connections do", () => {
  const groups = [...pane().querySelectorAll(".group")];
  const installed = groups.findIndex((g) => g.querySelector(".skill-row"));
  const adder = groups.findIndex((g) => g.querySelector(".skill-add"));
  assert.ok(installed >= 0 && adder > installed, "the list comes before the add box");
  assert.equal(text(pane().querySelector(".skill-add .cal-add-t")), "Add a skill");
});

await test("View shows the instructions without the front matter, and its files", async () => {
  click(byText(".skill-row button", "View"));
  await settle(40);
  const view = rowOf("Excel formulas").querySelector(".skill-view");
  assert.equal(text(view.querySelector(".skill-md h1")), "Excel formulas");
  assert.doesNotMatch(text(view), /description: x/);
  assert.deepEqual([...view.querySelectorAll(".skill-files .mono")].map(text), ["SKILL.md", "reference.md"]);
  click(byText(".skill-row button", "Hide"));
  await settle();
  assert.equal(rowOf("Excel formulas").querySelector(".skill-view"), null);
});

await test("the switch turns a skill off", async () => {
  click(rowOf("Excel formulas").querySelector(".switch"));
  await settle(40);
  assert.deepEqual(calls.filter((c) => c.path === "/api/skills/excel-formulas" && c.method === "PATCH").at(-1).body, { enabled: false });
});

await test("Learn shows what the skill holds and installs only after Install", async () => {
  const input = pane().querySelector("[aria-label='GitHub link to a skill']");
  assert.equal(input.placeholder, "github.com/owner/repo/tree/main/skills/...");
  input.value = "https://github.com/owner/skills/tree/main/contract-review";
  pane().querySelector(".skill-link-form").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(40);
  assert.deepEqual(calls.filter((c) => c.path === "/api/skills/preview").at(-1).body, { link: "https://github.com/owner/skills/tree/main/contract-review" });
  assert.equal(calls.filter((c) => c.path === "/api/skills/install").length, 0);
  const preview = pane().querySelector(".skill-preview");
  assert.equal(text(preview.querySelector(".t")), "Contract review");
  assert.equal(text(preview.querySelector(".skill-preview-head .mono")), "contract-review");
  assert.equal(text(preview.querySelector(".skill-preview-desc")), "Checks a contract for risky terms. Use when reading a contract.");
  assert.match(text(preview), /It has scripts\. They run only in the Python sandbox, never in a shell\./);
  assert.match(text(preview), /Left out: \.git\/config\./);
  assert.equal(preview.querySelector(".skill-files"), null);
  click(byText(".skill-preview button", "Show files"));
  await settle();
  assert.deepEqual([...pane().querySelectorAll(".skill-preview .skill-files .mono")].map(text), ["SKILL.md", "scripts/score.py"]);
  click(byText(".skill-preview button", "Install"));
  await settle(60);
  assert.deepEqual(calls.filter((c) => c.path === "/api/skills/install").at(-1).body, { token: "t1", replace: false });
  assert.equal(text(document.querySelector(".toast")), "Installed contract-review.");
  assert.equal(pane().querySelector(".skill-preview"), null);
  assert.ok(rowOf("Contract review"));
});

await test("a skill that is already here offers Replace", async () => {
  previewAnswer = () => ({ ...STAGED, token: "t3", skill: { ...STAGED.skill, exists: true } });
  const input = pane().querySelector("[aria-label='GitHub link to a skill']");
  input.value = "https://github.com/owner/skills/tree/main/contract-review";
  pane().querySelector(".skill-link-form").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(40);
  assert.match(text(pane().querySelector(".skill-preview")), /A skill called contract-review is already here\. Replace swaps it for this one\./);
  click(byText(".skill-preview button", "Replace"));
  await settle(60);
  assert.deepEqual(calls.filter((c) => c.path === "/api/skills/install").at(-1).body, { token: "t3", replace: true });
});

await test("a link with several skills lets you pick one", async () => {
  previewAnswer = (body) => (body.link.endsWith("/skills")
    ? { choices: [{ name: "pdf-tools", path: "skills/pdf-tools", link: "https://github.com/owner/kit/tree/main/skills/pdf-tools" },
      { name: "slides", path: "skills/slides", link: "https://github.com/owner/kit/tree/main/skills/slides" }], more: 0 }
    : STAGED);
  const input = pane().querySelector("[aria-label='GitHub link to a skill']");
  input.value = "https://github.com/owner/kit/tree/main/skills";
  pane().querySelector(".skill-link-form").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(40);
  assert.match(text(pane().querySelector(".skill-preview")), /This link holds several skills\. Pick one\./);
  assert.deepEqual([...pane().querySelectorAll(".skill-choices button")].map(text), ["pdf-tools", "slides"]);
  click(byText(".skill-choices button", "slides"));
  await settle(40);
  assert.equal(calls.filter((c) => c.path === "/api/skills/preview").at(-1).body.link, "https://github.com/owner/kit/tree/main/skills/slides");
  click(byText(".skill-preview button", "Cancel"));
  await settle();
  assert.equal(pane().querySelector(".skill-preview"), null);
});

await test("a folder or a zip file can be looked at too, and errors are shown", async () => {
  previewAnswer = (body) => {
    if (body.folder === "/nowhere") throw { status: 400, kind: "bad-request", message: "That folder does not exist." };
    return STAGED;
  };
  click(byText(".skill-add button", "a folder"));
  await settle();
  const folder = pane().querySelector("[aria-label='Folder with a skill']");
  folder.value = "/nowhere";
  folder.closest("form").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(40);
  assert.deepEqual(calls.filter((c) => c.path === "/api/skills/preview").at(-1).body, { folder: "/nowhere" });
  assert.equal(text(pane().querySelector(".skill-add .error")), "That folder does not exist.");
  const zip = pane().querySelector("[aria-label='Zip file with a skill']");
  assert.equal(zip.type, "file");
  window.FormData = class { append() {} };
  globalThis.FormData = window.FormData;
  Object.defineProperty(zip, "files", { value: [{ name: "skill.zip" }], configurable: true });
  zip.dispatchEvent(new window.Event("change"));
  await settle(40);
  assert.ok(calls.some((c) => c.path === "/api/skills/preview-zip"));
  assert.ok(pane().querySelector(".skill-preview"));
});

await test("Remove asks and deletes the skill", async () => {
  window.confirm = () => true;
  click(rowOf("Contract review").querySelector("[aria-label='Remove contract-review']"));
  await settle(60);
  assert.ok(calls.some((c) => c.method === "DELETE" && c.path === "/api/skills/contract-review"));
  assert.equal(rowOf("Contract review"), undefined);
});

await test("in chat, a GitHub skill link offers Learn this skill, which shows the skill before installing", async () => {
  previewAnswer = () => STAGED;
  await goTo("#/chat/s-link");
  await settle(80);
  const cards = [...document.querySelectorAll(".msg-user .learn-card")];
  assert.equal(cards.length, 1, "only the skill link gets a card");
  const card = cards[0];
  assert.equal(text(card.querySelector(".aicard-title")), "A skill on GitHub");
  assert.equal(text(card.querySelector(".learn-link")), "github.com/owner/skills/tree/main/contract-review");
  assert.match(text(card), /You see what it holds before anything is installed\./);
  const installsBefore = calls.filter((c) => c.path === "/api/skills/install").length;
  click(byText(".learn-card button", "Learn this skill"));
  await settle(40);
  assert.equal(calls.filter((c) => c.path === "/api/skills/install").length, installsBefore, "looking installs nothing");
  assert.equal(text(card.querySelector(".skill-preview .t")), "Contract review");
  click(byText(".learn-card button", "Install"));
  await settle(60);
  assert.deepEqual(calls.filter((c) => c.path === "/api/skills/install").at(-1).body, { token: "t1", replace: false });
  assert.equal(text(card.querySelector(".aicard-title")), "Skill learned");
  assert.equal(text(card.querySelector(".learn-line")), "Learned contract-review. It is on, in Settings, Skills.");
  // The card keeps its state when the chat repaints.
  await goTo("#/settings/skills");
  await goTo("#/chat/s-link");
  await settle(80);
  assert.equal(text(document.querySelector(".learn-card .aicard-title")), "Skill learned");
});

await test("when the answer installs the skills itself, the message has no Learn card", async () => {
  await goTo("#/chat/s-asked");
  await settle(80);
  assert.equal(document.querySelectorAll(".learn-card").length, 0);
  assert.deepEqual([...document.querySelectorAll(".ai .step")].map(text), ["Found 3 skills at owner/skills", "Installed 2 skills"]);
  const { handlesSkills } = await import(new URL("../static/js/views/chat.js", import.meta.url).href);
  assert.equal(handlesSkills({ steps: [], confirm: { tool: "skill_install" } }), true, "while the OK card waits");
  assert.equal(handlesSkills({ steps: [{ tool: "read_file" }] }), false);
  assert.equal(handlesSkills(undefined), false);
});

done();
