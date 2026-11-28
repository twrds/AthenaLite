/**
 * Skills: Settings, Skills (install from a GitHub link, a folder or a zip;
 * list, view, on and off, remove) and the "Learn this skill" card that chat
 * shows under a message with a GitHub skill link. Nothing is installed until
 * the person has seen what it holds and pressed Install.
 */

import { api } from "../api.js";
import { bytes, h, mount } from "../dom.js";
import { icon } from "../icons.js";
import { renderMarkdown } from "../markdown.js";
import * as store from "../store.js";
import { errorLine, switchEl, toast } from "../ui.js";

const GITHUB_LINK = /\bhttps?:\/\/(?:www\.)?(?:github\.com|raw\.githubusercontent\.com)\/[^\s<>()"'`]+/gi;

/** GitHub links in a text that point at a skill, the same rule as src/skills.py `looks_like_skill_link`. */
export function skillLinks(text) {
  const found = [];
  for (const match of String(text || "").matchAll(GITHUB_LINK)) {
    const link = match[0].replace(/[.,;:!?]+$/, "");
    let parts;
    try {
      parts = new URL(link).pathname.split("/").filter(Boolean);
    } catch {
      continue;
    }
    if (parts.length < 2) continue;
    const raw = /raw\.githubusercontent\.com/i.test(link);
    const rest = raw ? parts.slice(3) : parts[2] === "tree" || parts[2] === "blob" ? parts.slice(4) : parts.length === 2 ? [] : null;
    if (rest === null) continue;
    const words = `${parts[1]}/${rest.join("/")}`.toLowerCase();
    if ((words.includes("skill") || /skill\.md$/i.test(link)) && !found.includes(link)) found.push(link);
  }
  return found;
}

function originWords(skill) {
  const day = skill.installedAt ? new Date(skill.installedAt).toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "";
  const from = skill.source === "github" ? "From github.com" : skill.source === "zip" ? "From a zip file" : skill.source === "folder" ? "From a folder" : "Added by hand";
  return [from, day ? `added ${day}` : "", `${skill.files} file${skill.files === 1 ? "" : "s"}`].filter(Boolean).join(" · ");
}

/** What a staged skill holds, with Install (or Replace) and Cancel. */
function previewBlock(staged, { onInstalled, onCancel }) {
  const st = { busy: false, error: "", files: false };
  const wrap = h("div", { class: "skill-preview", role: "group", "aria-label": `Skill ${staged.skill.name}` });
  const s = staged.skill;
  const render = () => mount(wrap,
    h("div", { class: "skill-preview-head" }, icon("spark"), h("span", { class: "t", text: s.title || s.name }), h("span", { class: "mono faint", text: s.name })),
    h("p", { class: "skill-preview-desc", text: s.description }),
    h("div", { class: "faint small skill-preview-meta" },
      `${s.files.length} file${s.files.length === 1 ? "" : "s"}, ${bytes(s.total)} · `,
      h("button", { class: "more", type: "button", "aria-expanded": String(st.files), text: st.files ? "Hide files" : "Show files", onclick: () => { st.files = !st.files; render(); } })),
    st.files ? h("ul", { class: "skill-files" }, s.files.map((f) => h("li", null, h("span", { class: "mono", text: f.path }), h("span", { class: "faint", text: bytes(f.size) })))) : null,
    s.hasScripts ? h("p", { class: "skill-note", text: "It has scripts. They run only in the Python sandbox, never in a shell." }) : null,
    s.skipped?.length ? h("p", { class: "skill-note", text: `Left out: ${s.skipped.slice(0, 5).join(", ")}${s.skipped.length > 5 ? " and more" : ""}.` }) : null,
    s.exists ? h("p", { class: "skill-note", text: `A skill called ${s.name} is already here. Replace swaps it for this one.` }) : null,
    st.error ? errorLine(st.error) : null,
    h("div", { class: "actions" },
      h("button", { class: "btn ghost sm", type: "button", text: "Cancel", onclick: () => onCancel?.() }),
      h("button", { class: "btn primary sm", type: "button", disabled: st.busy || null, text: st.busy ? "Installing..." : s.exists ? "Replace" : "Install",
        onclick: async () => {
          st.busy = true;
          st.error = "";
          render();
          try {
            const { skill } = await api.post("/api/skills/install", { token: staged.token, replace: Boolean(s.exists) });
            onInstalled?.(skill);
          } catch (error) {
            st.busy = false;
            st.error = error.message;
            render();
          }
        } })));
  render();
  return wrap;
}

/** Several skills in one repository: pick one. */
function choicesBlock(found, onPick) {
  return h("div", { class: "skill-preview" },
    h("p", { class: "skill-preview-desc", text: "This link holds several skills. Pick one." }),
    h("div", { class: "skill-choices" }, found.choices.map((c) => h("button", { class: "btn sm", type: "button", title: c.path, text: c.name, onclick: () => onPick(c.link) }))),
    found.more ? h("p", { class: "faint small", text: `And ${found.more} more.` }) : null);
}

/**
 * The card under a chat message with a GitHub skill link. Kept as one node per
 * link, so the chat can repaint around it without losing what it shows.
 */
const learnCards = new Map();

export function learnCard(link) {
  if (learnCards.has(link)) return learnCards.get(link);
  const st = { phase: "offer", error: "", staged: null, found: null, installed: null, link };
  const body = h("div", { class: "aicard learn-card" });
  const look = async (target = st.link) => {
    st.link = target;
    st.phase = "looking";
    st.error = "";
    render();
    try {
      const found = await api.post("/api/skills/preview", { link: target });
      if (found.choices) {
        st.found = found;
        st.phase = "choices";
      } else {
        st.staged = found;
        st.phase = "preview";
      }
    } catch (error) {
      st.error = error.message;
      st.phase = "offer";
    }
    render();
  };
  const render = () => mount(body,
    h("div", { class: "aicard-head" }, icon("spark", { size: 14 }), h("span", { class: "aicard-title", text: st.phase === "done" ? "Skill learned" : "A skill on GitHub" })),
    h("div", { class: "aicard-body" },
      st.phase === "done"
        ? h("p", { class: "learn-line", text: `Learned ${st.installed.name}. It is on, in Settings, Skills.` })
        : st.phase === "preview" ? previewBlock(st.staged, {
          onInstalled: (skill) => { st.installed = skill; st.phase = "done"; render(); toast(`Learned ${skill.name}.`); store.emit("skills-changed", skill); },
          onCancel: () => { st.phase = "offer"; render(); },
        })
          : st.phase === "choices" ? choicesBlock(st.found, (target) => look(target))
            : [
              h("p", { class: "learn-line" }, h("span", { class: "mono learn-link", title: link, text: link.replace(/^https?:\/\//, "") })),
              st.error ? errorLine(st.error) : null,
              h("div", { class: "learn-acts" },
                h("button", { class: "btn sm", type: "button", disabled: st.phase === "looking" || null, text: st.phase === "looking" ? "Reading it..." : "Learn this skill", onclick: () => look() }),
                h("span", { class: "faint small", text: "You see what it holds before anything is installed." })),
            ]));
  render();
  learnCards.set(link, body);
  return body;
}

/* ---------- Settings, Skills ---------- */

function addCard({ onInstalled }) {
  const st = { busy: false, error: "", staged: null, found: null, folder: false };
  const link = h("input", { class: "input", placeholder: "github.com/owner/repo/tree/main/skills/...", "aria-label": "GitHub link to a skill", spellcheck: "false", autocomplete: "off" });
  const folder = h("input", { class: "input", placeholder: "~/Downloads/my-skill", "aria-label": "Folder with a skill", spellcheck: "false", autocomplete: "off" });
  const zip = h("input", { type: "file", accept: ".zip,application/zip", hidden: true, "aria-label": "Zip file with a skill" });
  const body = h("div");

  const done = (skill) => {
    toast(`Installed ${skill.name}.`);
    link.value = "";
    folder.value = "";
    Object.assign(st, { busy: false, error: "", staged: null, found: null, folder: false });
    render();
    onInstalled?.();
  };

  const preview = async (request) => {
    st.busy = true;
    st.error = "";
    st.staged = null;
    st.found = null;
    render();
    try {
      const found = await request();
      if (found.choices) st.found = found;
      else st.staged = found;
    } catch (error) {
      st.error = error.message;
    }
    st.busy = false;
    render();
  };

  zip.addEventListener("change", () => {
    const file = zip.files?.[0];
    zip.value = "";
    if (file) preview(() => api.upload("/api/skills/preview-zip", file));
  });

  // The link box stays put, so a repaint never takes the focus away.
  const learnBtn = h("button", { class: "btn primary", type: "submit", text: "Learn" });
  const linkForm = h("form", { class: "inline skill-link-form", onsubmit: (event) => {
    event.preventDefault();
    if (!link.value.trim()) {
      st.error = "Paste a GitHub link to a skill first.";
      render();
      return;
    }
    preview(() => api.post("/api/skills/preview", { link: link.value.trim() }));
  } }, link, learnBtn);
  const lookBtn = h("button", { class: "btn", type: "submit", text: "Look" });
  const folderForm = h("form", { class: "inline", hidden: true, onsubmit: (event) => {
    event.preventDefault();
    preview(() => api.post("/api/skills/preview", { folder: folder.value.trim() }));
  } }, folder, lookBtn);
  const folderBtn = h("button", { class: "more cal-local", type: "button", text: "a folder", onclick: () => { st.folder = !st.folder; render(); if (st.folder) folder.focus(); } });
  const rest = h("div");
  mount(body, h("div", { class: "cal-add-t", text: "Add a skill" }), linkForm,
    h("p", { class: "faint cal-add-local" }, "Or install from ", folderBtn,
      " or ", h("button", { class: "more cal-local", type: "button", text: "a zip file", onclick: () => zip.click() }), "."),
    folderForm, zip, rest);

  const render = () => {
    learnBtn.disabled = st.busy;
    learnBtn.textContent = st.busy ? "Reading..." : "Learn";
    lookBtn.disabled = st.busy;
    folderBtn.setAttribute("aria-expanded", String(st.folder));
    folderForm.hidden = !st.folder;
    mount(rest,
      st.error ? errorLine(st.error) : null,
      st.found ? choicesBlock(st.found, (target) => { link.value = target; preview(() => api.post("/api/skills/preview", { link: target })); }) : null,
      st.staged ? previewBlock(st.staged, { onInstalled: done, onCancel: () => { st.staged = null; render(); } }) : null);
  };
  render();
  return h("div", { class: "pad skill-add", "aria-label": "Install a skill", role: "group" }, body);
}

export function skillsSection() {
  const body = h("div");
  let list = null;
  let error = "";
  const viewing = new Map();

  const load = async () => {
    try {
      list = (await api.get("/api/skills")).skills ?? [];
      error = "";
    } catch (e) {
      list = list ?? [];
      error = e.message;
    }
    render();
  };

  const view = async (skill) => {
    if (viewing.has(skill.name)) {
      viewing.delete(skill.name);
      render();
      return;
    }
    viewing.set(skill.name, null);
    render();
    try {
      viewing.set(skill.name, await api.get(`/api/skills/${encodeURIComponent(skill.name)}`));
    } catch (e) {
      viewing.set(skill.name, { error: e.message });
    }
    render();
  };

  const remove = async (skill) => {
    if (!window.confirm(`Remove ${skill.name}? Its folder is deleted. You can install it again.`)) return;
    try {
      await api.del(`/api/skills/${encodeURIComponent(skill.name)}`);
      viewing.delete(skill.name);
      toast("Removed.");
      await load();
    } catch (e) {
      toast(e.message);
    }
  };

  const shown = (data) => {
    if (data === null) return h("p", { class: "faint small", text: "Loading..." });
    if (data.error) return errorLine(data.error);
    const text = data.text.replace(/^---[\s\S]*?\n---\s*\n/, "");
    return [
      h("div", { class: "skill-md" }, renderMarkdown(text)),
      h("div", { class: "faint small skill-files-t", text: "Files" }),
      h("ul", { class: "skill-files" }, data.files.map((f) => h("li", null, h("span", { class: "mono", text: f.path }), h("span", { class: "faint", text: bytes(f.size) })))),
    ];
  };

  const row = (skill) => h("div", { class: `skill-row${viewing.has(skill.name) ? " open" : ""}` },
    h("div", { class: "srow" },
      icon("spark"),
      h("div", { class: "txt" },
        h("div", { class: "t", text: skill.title || skill.name }),
        h("div", { class: "s", title: skill.origin || null, text: `${skill.name} · ${originWords(skill)}` })),
      h("span", { class: "sp" }),
      h("button", { class: "btn sm ghost", type: "button", "aria-expanded": String(viewing.has(skill.name)), "aria-label": `${viewing.has(skill.name) ? "Hide" : "View"} ${skill.name}`,
        text: viewing.has(skill.name) ? "Hide" : "View", onclick: () => view(skill) }),
      h("button", { class: "btn sm ghost", type: "button", text: "Remove", "aria-label": `Remove ${skill.name}`, onclick: () => remove(skill) }),
      switchEl({ on: skill.enabled, label: `Use ${skill.name}`, onChange: async (on) => {
        await api.patch(`/api/skills/${encodeURIComponent(skill.name)}`, { enabled: on });
        await load();
      } })),
    h("p", { class: "skill-desc", text: skill.description }),
    viewing.has(skill.name) ? h("div", { class: "skill-view" }, shown(viewing.get(skill.name))) : null);

  // Made once, so a live update never clears a preview that is open.
  const adder = h("div", { class: "group" }, h("div", { class: "card" }, addCard({ onInstalled: () => load() })));
  const render = () => mount(body,
    h("p", { class: "lede", text: "Instructions for kinds of tasks. Paste a GitHub link here or in chat." }),
    // What you have first, the add box below, as in Calendar and Connections.
    h("div", { class: "group" }, h("h3", { text: "Installed" }), h("div", { class: "card" },
      list === null ? h("p", { class: "pad faint", style: { margin: 0 }, text: "Loading..." })
        : list.length === 0 ? h("p", { class: "pad faint empty-line", text: "No skills yet. Add one below." })
          : list.map(row))),
    error ? errorLine(error) : null,
    adder);

  render();
  load();
  let timer = 0;
  const offLive = store.on("live:skills", () => {
    clearTimeout(timer);
    timer = setTimeout(load, 200);
  });
  return {
    el: h("section", null, h("h1", { class: "title", style: { fontSize: "26px" }, text: "Skills" }), body),
    dispose: () => { offLive(); clearTimeout(timer); },
  };
}
