/**
 * Notes: the markdown files in Vault/Notes (src/notes.py, /api/notes).
 *
 * Three columns: folders (All notes, Pinned, the folders, New folder), the
 * list (search, New note, grouped Today, Yesterday, Previous 7 days and
 * Earlier) and the open note (its bar, where it is and when it changed, the
 * title and the rich text editor from editor/note.js). A narrow window shows
 * the list or the note, with a back arrow.
 *
 * Route: #/notes or #/notes/<path inside Notes>.
 *
 * The note saves as you type (debounced) and when you leave it. Live events
 * (`notes`, and `vault` for changes the Vault screen or Obsidian made) refresh
 * the list only. A note that changed elsewhere while it is open is never
 * repainted under the caret: it reloads quietly when it is not in use, else
 * the bar says so and offers Reload.
 */

import { api } from "../api.js";
import { clockTime, dayLabel, fullDateTime, h, mount } from "../dom.js";
import { createNoteEditor, insertWikilink, removeLink, setLink, toggleBold, toggleHeading, toggleItalic, toggleList, toggleTask } from "../editor/note.js";
import { icon } from "../icons.js";
import { marked } from "../rail.js";
import * as store from "../store.js";
import { toast } from "../ui.js";
import { vaultHash } from "./vault.js";
import { wantPhone } from "../phone/shell.js";

export const SAVE_DELAY_MS = 700;
export const RENAME_DELAY_MS = 900;
const SEARCH_DELAY_MS = 200;
const LIVE_DELAY_MS = 250;
//: How long after the last key press a note still counts as in use.
const IN_USE_MS = 30_000;
const NOTES = "Notes";

const enc = (path) => String(path).split("/").map(encodeURIComponent).join("/");

/** `#/notes/<path inside Notes>` for a Vault path like Notes/Site visits/X.md. */
export function notesHash(path) {
  const inside = String(path || "").replace(/^Notes\/?/, "");
  return inside ? `#/notes/${enc(inside)}` : "#/notes";
}

const startOfDay = (ms) => { const d = new Date(ms); return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime(); };

/** Today, Yesterday, Previous 7 days or Earlier. */
export function groupOf(ms, now = Date.now()) {
  const days = Math.round((startOfDay(now) - startOfDay(ms)) / 86_400_000);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  if (days <= 7) return "Previous 7 days";
  return "Earlier";
}

export const GROUPS = ["Today", "Yesterday", "Previous 7 days", "Earlier"];

/** Notes in their groups, in order, empty groups left out. */
export function groupNotes(notes, now = Date.now()) {
  const out = new Map(GROUPS.map((g) => [g, []]));
  for (const note of notes) out.get(groupOf(note.updatedAt, now)).push(note);
  return [...out].filter(([, items]) => items.length);
}

/** On a phone (docs/PLAN-mobile.md, stage 3): the pinned notes first, then the rest by when they changed. */
export function phoneGroups(notes, now = Date.now()) {
  const pinned = notes.filter((n) => n.pinned);
  return [...(pinned.length ? [["Pinned", pinned]] : []), ...groupNotes(notes.filter((n) => !n.pinned), now)];
}

/** The time a list item shows: the clock today and yesterday, the weekday this week, else the date. */
export function shortTime(ms, now = Date.now()) {
  const group = groupOf(ms, now);
  if (group === "Today" || group === "Yesterday") return clockTime(ms);
  if (group === "Previous 7 days") return new Date(ms).toLocaleDateString("en-US", { weekday: "short" });
  const sameYear = new Date(ms).getFullYear() === new Date(now).getFullYear();
  return new Date(ms).toLocaleDateString("en-US", sameYear ? { month: "short", day: "numeric" } : { month: "short", day: "numeric", year: "numeric" });
}

/** A picture's `src` in a note, as a Vault path (relative to the note's folder), or null. */
export function resolveVaultPath(noteFolder, src) {
  const raw = String(src || "").trim().split("#")[0];
  if (!raw || /^(?:[a-z][a-z0-9+.-]*:|\/\/)/i.test(raw)) return null;
  let decoded = raw;
  try { decoded = decodeURIComponent(raw); } catch { decoded = raw; }
  const parts = (decoded.startsWith("/") ? decoded.slice(1) : `${noteFolder ? `${noteFolder}/` : ""}${decoded}`).split("/");
  const out = [];
  for (const part of parts) {
    if (!part || part === ".") continue;
    if (part === "..") {
      if (!out.length) return null;
      out.pop();
    } else {
      out.push(part);
    }
  }
  return out.join("/");
}

const parentOf = (path) => path.split("/").slice(0, -1).join("/");

export function renderNotes(route) {
  const st = {
    vault: true,
    loaded: false,
    error: "",
    notes: [],
    folders: [],
    total: 0,
    pinned: 0,
    filter: "all", // all | pinned | a folder path inside Notes
    query: "",
    results: null,
    open: null, // the open note: {path, title, folder, pinned, updatedAt, mtime, ...}
    openError: "",
    status: "saved", // saved | pending | saving | failed | conflict
    statusError: "",
    stale: false,
    gone: false,
    menu: null, // null | "more" | "move" | "delete" | "link"
    folderMenu: null, // a folder path whose menu is open
    folderEdit: null, // "new" or a folder path being renamed
    lastTyped: 0,
    inflight: false,
  };
  let editor = null;
  let saveTimer = 0;
  let renameTimer = 0;
  let searchTimer = 0;
  let liveTimer = 0;
  let asked = 0;
  let chain = Promise.resolve();
  let disposed = false;
  let pendingBody = null;
  let pendingTitle = null;

  const folderNav = h("nav", { class: "nt-folders", "aria-label": "Note folders" });
  const searchInput = h("input", { class: "nt-search-input", type: "search", placeholder: "Search notes", "aria-label": "Search notes", spellcheck: "false", autocomplete: "off" });
  const newBtn = h("button", { class: "icon-btn nt-new", type: "button", title: "New note", "aria-label": "New note", onclick: () => newNote() }, icon("pen"));
  const items = h("div", { class: "nt-items", role: "list", "aria-label": "Notes" });
  const list = h("div", { class: "nt-list" },
    h("div", { class: "nt-list-head" }, h("label", { class: "nt-search" }, icon("search", { size: 14 }), searchInput), newBtn),
    // The screen's title on a phone (static/css/phone.css shows it there only).
    h("h1", { class: "p-only p-big", text: "Notes" }),
    items);
  const pane = h("div", { class: "nt-pane" });
  const grid = h("div", { class: "notes" }, folderNav, list, pane);
  const el = h("section", { class: "view notes-view", "aria-label": "Notes" }, grid);

  // Parts of the open note, made once per note.
  const bar = h("div", { class: "nt-bar", role: "toolbar", "aria-label": "Note" });
  const notice = h("div", { class: "nt-notice", role: "status" });
  const where = h("div", { class: "nt-where" });
  const titleInput = h("textarea", { class: "nt-title", rows: "1", "aria-label": "Title", placeholder: "Title", spellcheck: "true" });
  const editorHost = h("div", { class: "nt-body" });
  const doc = h("div", { class: "nt-doc" }, h("div", { class: "nt-doc-in" }, where, titleInput, editorHost));

  /* ---------- Loading ---------- */

  async function loadList() {
    try {
      const data = await api.get("/api/notes");
      st.vault = data.vault !== false;
      st.notes = data.notes ?? [];
      st.folders = data.folders ?? [];
      st.total = data.total ?? st.notes.length;
      st.pinned = data.pinned ?? st.notes.filter((n) => n.pinned).length;
      st.error = "";
    } catch (error) {
      st.error = error.message;
    }
    st.loaded = true;
    if (st.filter !== "all" && st.filter !== "pinned" && !st.folders.some((f) => f.path === st.filter)) st.filter = "all";
  }

  async function refresh() {
    await loadList();
    if (disposed) return;
    if (st.query) await runSearch(st.query, { paint: false });
    checkOpenAgainstList();
    paintFolders();
    paintList();
    if (!st.vault) paintPane();
  }

  /** After a refresh: did the open note change or go somewhere else? */
  function checkOpenAgainstList() {
    const open = st.open;
    if (!open || st.inflight || pendingBody !== null || pendingTitle !== null) return;
    const now = st.notes.find((n) => n.path === open.path);
    if (!now) {
      if (!st.gone) {
        st.gone = true;
        paintNotice();
      }
      return;
    }
    if (st.gone) {
      st.gone = false;
      paintNotice();
    }
    if (Math.abs((now.mtime ?? 0) - (open.mtime ?? 0)) < 1e-3) {
      // Only its place in the list may have moved: keep the facts the bar shows.
      Object.assign(open, { pinned: now.pinned, folder: now.folder });
      paintWhere();
      return;
    }
    if (inUse()) {
      st.stale = true;
      paintNotice();
    } else {
      openNote(open.path, { quiet: true });
    }
  }

  const inUse = () => Boolean(editor?.hasFocus()) || document.activeElement === titleInput || Date.now() - st.lastTyped < IN_USE_MS;

  /* ---------- The folder rail ---------- */

  function folderLink({ key, label, count, iconName, path = null }) {
    const on = st.filter === key;
    const editing = path !== null && st.folderEdit === path;
    if (editing) return folderInput(path);
    const row = h("div", { class: `nt-folder-row${st.folderMenu === path && path !== null ? " open" : ""}` },
      h("button", {
        class: "nt-folder", type: "button", "aria-current": on ? "page" : null, title: label,
        onclick: () => { st.filter = key; st.folderMenu = null; paintFolders(); paintList(); },
      }, icon(iconName, { size: 14 }), h("span", { class: "nt-folder-name", text: label }), h("span", { class: "n", text: String(count) })),
      path !== null ? h("button", {
        class: "nt-folder-more", type: "button", title: "Folder actions", "aria-label": `Actions for ${label}`, "aria-haspopup": "menu",
        "aria-expanded": String(st.folderMenu === path), onclick: (event) => { event.stopPropagation(); st.folderMenu = st.folderMenu === path ? null : path; paintFolders(); },
      }, icon("more", { size: 14 })) : null,
      path !== null && st.folderMenu === path ? folderMenu(path, label, count) : null);
    return row;
  }

  function folderMenu(path, label, count) {
    return h("div", { class: "menu nt-folder-menu", role: "menu", "aria-label": `Actions for ${label}`, onclick: (event) => event.stopPropagation() },
      h("button", { class: "menu-item", type: "button", role: "menuitem", onclick: () => { st.folderEdit = path; st.folderMenu = null; paintFolders(); } },
        icon("pen", { size: 14 }), "Rename"),
      h("button", {
        class: "menu-item danger", type: "button", role: "menuitem", disabled: count ? true : null,
        title: count ? "Move or delete its notes first" : null, onclick: () => deleteFolder(path),
      }, icon("trash", { size: 14 }), count ? "Delete (move its notes first)" : "Delete folder"));
  }

  function folderInput(path) {
    const isNew = path === "new";
    const current = isNew ? "" : path.split("/").pop();
    const input = h("input", { class: "input nt-folder-input", type: "text", value: current, placeholder: "Folder name", "aria-label": isNew ? "New folder name" : "Folder name", spellcheck: "false" });
    let done = false;
    const finish = async (keep) => {
      if (done) return;
      done = true;
      const name = input.value.trim();
      st.folderEdit = null;
      if (!keep || !name || name === current) {
        paintFolders();
        return;
      }
      try {
        if (isNew) {
          const { folder } = await api.post("/api/notes/folders", { name });
          st.filter = folder.path;
        } else {
          const { folder } = await api.post("/api/notes/folders/rename", { folder: path, name });
          if (st.filter === path) st.filter = folder.path;
          if (st.open && st.open.folder && (st.open.folder === path || st.open.folder.startsWith(`${path}/`))) {
            st.open.folder = folder.path + st.open.folder.slice(path.length);
            st.open.path = `${NOTES}/${st.open.folder}/${st.open.path.split("/").pop()}`;
            history.replaceState(null, "", notesHash(st.open.path));
          }
        }
      } catch (error) {
        toast(error.message);
      }
      await refresh();
    };
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") { event.preventDefault(); finish(true); }
      if (event.key === "Escape") { event.preventDefault(); finish(false); }
    });
    input.addEventListener("blur", () => finish(true));
    setTimeout(() => { input.focus(); input.select(); }, 0);
    return h("div", { class: "nt-folder-edit" }, icon("folder", { size: 14 }), input);
  }

  async function deleteFolder(path) {
    st.folderMenu = null;
    try {
      await api.post("/api/notes/folders/delete", { folder: path });
      if (st.filter === path) st.filter = "all";
    } catch (error) {
      toast(error.message);
    }
    await refresh();
  }

  function paintFolders() {
    if (!st.vault) {
      mount(folderNav);
      return;
    }
    mount(folderNav,
      folderLink({ key: "all", label: "All notes", count: st.total, iconName: "file" }),
      folderLink({ key: "pinned", label: "Pinned", count: st.pinned, iconName: "star" }),
      h("h6", { text: "Folders" }),
      st.folders.map((f) => folderLink({ key: f.path, label: f.path.includes("/") ? f.path.split("/").join(" / ") : f.name, count: f.count, iconName: "folder", path: f.path })),
      st.folderEdit === "new" ? folderInput("new")
        : h("button", { class: "nt-folder add", type: "button", onclick: () => { st.folderEdit = "new"; paintFolders(); } }, icon("plus", { size: 14 }), "New folder"));
  }

  /* ---------- The list ---------- */

  function shown(notes) {
    if (st.filter === "all") return notes;
    if (st.filter === "pinned") return notes.filter((n) => n.pinned);
    return notes.filter((n) => n.folder === st.filter || n.folder.startsWith(`${st.filter}/`));
  }

  function item(note, { snippet = null, hits = [] } = {}) {
    const on = st.open?.path === note.path;
    return h("a", {
      class: `nt-item${on ? " on" : ""}`, href: notesHash(note.path), role: "listitem", "aria-current": on ? "page" : null,
      title: fullDateTime(note.updatedAt),
    },
    h("span", { class: "nt-item-top" }, h("span", { class: "nt-item-title", text: note.title || "Untitled" }),
      note.pinned ? icon("star", { size: 12, label: "Pinned" }) : null),
    h("span", { class: "nt-item-line" }, h("span", { class: "t", text: shortTime(note.updatedAt) }),
      h("span", { class: "p" }, snippet !== null ? marked(snippet, hits) : (note.line || "No text yet"))));
  }

  function paintList() {
    newBtn.disabled = !st.vault;
    searchInput.disabled = !st.vault;
    if (!st.vault) {
      mount(items);
      return;
    }
    if (st.error) {
      mount(items, h("p", { class: "nt-list-empty", role: "alert", text: st.error }));
      return;
    }
    if (st.results !== null) {
      const results = shown(st.results);
      mount(items,
        h("div", { class: "nt-group", text: results.length ? (results.length === 1 ? "1 note" : `${results.length} notes`) : "No notes found" }),
        results.map((r) => item(r, { snippet: r.snippet ?? "", hits: r.hits ?? [] })));
      return;
    }
    const notes = shown(st.notes);
    if (!st.loaded) {
      mount(items);
      return;
    }
    if (!notes.length) {
      const words = st.filter === "pinned" ? "No pinned notes. Pin one with the star in its bar."
        : st.filter === "all" ? "No notes yet. Start one with the pen button." : "No notes in this folder yet.";
      mount(items, h("p", { class: "nt-list-empty", text: words }));
      return;
    }
    mount(items, (wantPhone() && st.filter === "all" ? phoneGroups(notes) : groupNotes(notes)).map(([group, inGroup]) => [h("div", { class: "nt-group", text: group }), inGroup.map((n) => item(n))]));
  }

  async function runSearch(q, { paint = true } = {}) {
    const mine = ++asked;
    try {
      const { results } = await api.get(`/api/notes/search?q=${encodeURIComponent(q)}`);
      if (mine !== asked) return;
      st.results = results ?? [];
    } catch (error) {
      if (mine !== asked) return;
      st.results = [];
      toast(error.message);
    }
    if (paint) paintList();
  }

  searchInput.addEventListener("input", () => {
    clearTimeout(searchTimer);
    st.query = searchInput.value.trim();
    if (!st.query) {
      asked += 1;
      st.results = null;
      paintList();
      return;
    }
    searchTimer = setTimeout(() => runSearch(st.query), SEARCH_DELAY_MS);
  });
  searchInput.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && searchInput.value) {
      event.preventDefault();
      searchInput.value = "";
      st.query = "";
      st.results = null;
      asked += 1;
      paintList();
    }
  });

  /* ---------- Saving ---------- */

  function queue(task) {
    chain = chain.then(task, task);
    return chain;
  }

  function setStatus(status, error = "") {
    st.status = status;
    st.statusError = error;
    paintSaved();
  }

  function scheduleSave(markdown) {
    pendingBody = markdown;
    st.lastTyped = Date.now();
    setStatus("pending");
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => flushBody(), SAVE_DELAY_MS);
  }

  /** Save what was typed. The text is taken now, so leaving the note right
   *  after still saves it, to the note it was typed in. */
  function flushBody({ force = false } = {}) {
    clearTimeout(saveTimer);
    const note = st.open;
    if (pendingBody === null || !note) return chain;
    const body = pendingBody;
    pendingBody = null;
    return queue(async () => {
      const here = () => st.open === note;
      st.inflight = true;
      if (here()) setStatus("saving");
      try {
        const { note: saved } = await api.put("/api/notes/note", { path: note.path, body, expectedMtime: force ? null : note.mtime });
        Object.assign(note, { mtime: saved.mtime, updatedAt: saved.updatedAt, line: saved.line });
        updateListItem(note);
        if (!here()) return;
        st.stale = false;
        if (pendingBody === null) setStatus("saved");
        paintWhere();
        paintNotice();
      } catch (error) {
        if (!here()) {
          toast(`${note.title || "A note"} was not saved: ${error.message}`);
          return;
        }
        if (pendingBody === null) pendingBody = body;
        if (error.kind === "conflict") {
          st.stale = true;
          setStatus("conflict", error.message);
          paintNotice();
        } else {
          setStatus("failed", error.message);
        }
      } finally {
        st.inflight = false;
      }
    });
  }

  function scheduleRename() {
    pendingTitle = titleInput.value;
    st.lastTyped = Date.now();
    clearTimeout(renameTimer);
    renameTimer = setTimeout(() => flushTitle(), RENAME_DELAY_MS);
  }

  function flushTitle() {
    clearTimeout(renameTimer);
    const note = st.open;
    if (pendingTitle === null || !note) return chain;
    const title = pendingTitle.replace(/\s+/g, " ").trim();
    pendingTitle = null;
    if (!title || title === note.title) return chain;
    return queue(async () => {
      st.inflight = true;
      try {
        const { note: renamed } = await api.post("/api/notes/rename", { path: note.path, title });
        Object.assign(note, { path: renamed.path, title: renamed.title, mtime: renamed.mtime, updatedAt: renamed.updatedAt });
        if (st.open === note) {
          history.replaceState(null, "", notesHash(note.path));
          if (document.activeElement !== titleInput) titleInput.value = note.title;
        }
        await loadList();
        paintList();
      } catch (error) {
        toast(error.message);
      } finally {
        st.inflight = false;
      }
    });
  }

  function flushAll() {
    flushTitle();
    return flushBody();
  }

  function updateListItem(note) {
    const found = st.notes.find((n) => n.path === note.path);
    if (found) Object.assign(found, { title: note.title, mtime: note.mtime, updatedAt: note.updatedAt, line: note.line, pinned: note.pinned });
    st.notes.sort((a, b) => b.updatedAt - a.updatedAt);
    paintList();
  }

  /* ---------- The open note ---------- */

  async function openNote(path, { quiet = false, focusTitle = false } = {}) {
    if (!quiet && st.open && st.open.path !== path) await flushAll();
    let data;
    try {
      ({ note: data } = await api.get(`/api/notes/note?path=${encodeURIComponent(path)}`));
    } catch (error) {
      if (quiet) return;
      st.open = null;
      st.openError = error.message;
      paintPane();
      paintList();
      return;
    }
    if (disposed) return;
    st.open = data;
    st.openError = "";
    st.stale = false;
    st.gone = false;
    st.menu = null;
    st.lastTyped = 0;
    pendingBody = null;
    pendingTitle = null;
    setStatus("saved");
    paintPane();
    paintList();
    if (focusTitle) {
      titleInput.focus();
      titleInput.select();
    }
  }

  function closeNote() {
    flushAll();
    editor?.destroy();
    editor = null;
    st.open = null;
    st.openError = "";
    st.menu = null;
    paintPane();
    paintList();
  }

  function sizeTitle() {
    titleInput.style.height = "auto";
    if (titleInput.scrollHeight) titleInput.style.height = `${titleInput.scrollHeight}px`;
  }

  function paintPane() {
    grid.classList.toggle("has-open", Boolean(st.open));
    editor?.destroy();
    editor = null;
    if (!st.vault) {
      grid.classList.add("no-vault");
      mount(pane, h("div", { class: "empty" }, h("div", null,
        h("i", { class: "mark", "aria-hidden": "true" }),
        h("p", { text: "Notes are kept in your Vault, in its Notes folder." }),
        h("p", null, h("a", { class: "btn sm", href: "#/settings/general", style: { marginTop: "12px" }, text: "Choose a Vault" })))));
      return;
    }
    grid.classList.remove("no-vault");
    if (!st.open) {
      mount(pane, h("div", { class: "empty" }, h("div", null,
        h("p", { text: st.openError || "Pick a note, or start a new one." }),
        h("p", null, h("button", { class: "btn sm", type: "button", style: { marginTop: "12px" }, onclick: () => newNote() }, icon("pen", { size: 14 }), "New note")))));
      return;
    }
    const note = st.open;
    titleInput.value = note.title || "";
    mount(editorHost);
    editor = createNoteEditor({
      host: editorHost,
      markdown: note.body || "",
      label: "Note text",
      placeholder: "Start writing",
      onChange: (markdown) => scheduleSave(markdown),
      onState: () => paintTools(),
      onOpenLink: (name) => openLink(name),
      onOpenHref: (href) => openHref(href),
      resolveSrc: (src) => {
        const rel = resolveVaultPath(parentOf(note.path), src);
        return rel ? `/api/vault/raw?path=${encodeURIComponent(rel)}` : null;
      },
    });
    // For the page tests, which type through the editor's own transactions.
    editorHost.noteEditor = editor;
    mount(pane, bar, notice, doc);
    paintBar();
    paintNotice();
    paintWhere();
    requestAnimationFrame(sizeTitle);
  }

  function paintWhere() {
    const note = st.open;
    if (!note) return;
    const folder = note.folder ? note.folder.split("/").join(" / ") : NOTES;
    mount(where, `${folder} · ${dayLabel(note.updatedAt)} ${clockTime(note.updatedAt)}`);
    where.title = `Made ${fullDateTime(note.created ?? note.updatedAt)}`;
  }

  function paintNotice() {
    if (!st.open) return;
    if (st.gone) {
      notice.hidden = false;
      mount(notice, h("span", { text: "This note was moved or deleted outside Notes." }),
        h("button", { class: "btn sm ghost", type: "button", text: "Close it", onclick: () => { location.hash = "#/notes"; } }));
      return;
    }
    if (!st.stale) {
      notice.hidden = true;
      mount(notice);
      return;
    }
    notice.hidden = false;
    mount(notice, h("span", { text: "This note changed in another app or a chat." }),
      h("button", { class: "btn sm", type: "button", text: "Reload", onclick: () => openNote(st.open.path, { quiet: true }) }),
      st.status === "conflict" ? h("button", { class: "btn sm ghost", type: "button", text: "Keep mine", onclick: () => flushBody({ force: true }) }) : null);
  }

  const SAVED_WORDS = { saved: "Saved", pending: "Edited", saving: "Saving...", failed: "Not saved", conflict: "Not saved" };

  const savedLabel = h("span", { class: "nt-saved", "aria-live": "polite" });
  function paintSaved() {
    savedLabel.textContent = SAVED_WORDS[st.status] ?? "Saved";
    savedLabel.title = st.statusError || "";
    savedLabel.classList.toggle("bad", st.status === "failed" || st.status === "conflict");
  }

  const tools = {};
  function tool(key, label, content, command, { title = label } = {}) {
    const button = h("button", {
      class: "nt-tool", type: "button", "aria-label": label, title, "aria-pressed": "false",
      // Keep the caret where it is in the text.
      onmousedown: (event) => event.preventDefault(),
      onclick: () => { if (editor) editor.run(command); },
    }, content);
    tools[key] = { button, command };
    return button;
  }

  function linkTool() {
    const button = h("button", {
      class: "nt-tool", type: "button", "aria-label": "Link", title: "Link to a web page or a note", "aria-pressed": "false", "aria-haspopup": "dialog",
      onmousedown: (event) => event.preventDefault(),
      onclick: (event) => {
        event.stopPropagation();
        if (!editor) return;
        if (editor.active().link) {
          editor.run(removeLink);
          return;
        }
        st.menu = st.menu === "link" ? null : "link";
        paintBar();
      },
    }, icon("link", { size: 15 }));
    tools.link = { button, command: null };
    return h("div", { class: "menu-wrap" }, button, st.menu === "link" ? linkForm() : null);
  }

  function linkForm() {
    const input = h("input", { class: "input", type: "text", placeholder: "https://... or a note's name", "aria-label": "Web address or note name", spellcheck: "false" });
    const add = () => {
      const value = input.value.trim();
      st.menu = null;
      paintBar();
      if (!value || !editor) return;
      const web = /^(https?:\/\/|mailto:)/i.test(value) ? value : /^www\./i.test(value) ? `https://${value}` : null;
      editor.run(web ? setLink(web) : insertWikilink(value));
    };
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") { event.preventDefault(); add(); }
      if (event.key === "Escape") { event.preventDefault(); st.menu = null; paintBar(); editor?.view.focus(); }
    });
    setTimeout(() => input.focus(), 0);
    return h("div", { class: "menu nt-link-menu", role: "dialog", "aria-label": "Add a link", onclick: (event) => event.stopPropagation() },
      h("p", { class: "menu-note", text: "A web address, or the name of a note for a [[link]]." }),
      h("div", { class: "inline nt-link-row" }, input, h("button", { class: "btn sm primary", type: "button", text: "Add", onclick: add })));
  }

  function paintTools() {
    if (!editor) return;
    const on = editor.active();
    const pressed = { heading: on.heading, bold: on.bold, italic: on.italic, list: on.list, task: on.task, link: on.link };
    for (const [key, { button, command }] of Object.entries(tools)) {
      button.setAttribute("aria-pressed", String(Boolean(pressed[key])));
      button.disabled = command ? !editor.can(command) : on.inCode;
    }
    if (tools.link) tools.link.button.title = on.link ? "Remove the link" : "Link to a web page or a note";
  }

  function paintBar() {
    const note = st.open;
    if (!note) return;
    for (const key of Object.keys(tools)) delete tools[key];
    mount(bar,
      h("button", { class: "nt-tool nt-back", type: "button", "aria-label": "Back to the list", title: "Back to the list", onclick: () => { location.hash = "#/notes"; } },
        icon("back", { size: 15 })),
      h("button", {
        class: `nt-tool nt-pin${note.pinned ? " on" : ""}`, type: "button", "aria-pressed": String(Boolean(note.pinned)),
        "aria-label": note.pinned ? "Unpin this note" : "Pin this note", title: note.pinned ? "Unpin" : "Pin", onclick: () => togglePin(),
      }, icon("star", { size: 15 })),
      h("span", { class: "sp" }),
      tool("heading", "Heading", "H", toggleHeading),
      tool("bold", "Bold", h("b", { text: "B" }), toggleBold, { title: "Bold (Cmd or Ctrl B)" }),
      tool("italic", "Italic", h("span", { class: "it", text: "I" }), toggleItalic, { title: "Italic (Cmd or Ctrl I)" }),
      h("span", { class: "nt-sep", "aria-hidden": "true" }),
      tool("list", "List", icon("dash", { size: 15 }), toggleList),
      tool("task", "Checklist", icon("check", { size: 15 }), toggleTask),
      linkTool(),
      h("span", { class: "sp" }),
      savedLabel,
      h("div", { class: "menu-wrap" },
        h("button", {
          class: "nt-tool", type: "button", "aria-label": "Move or delete this note", title: "More", "aria-haspopup": "menu",
          "aria-expanded": String(st.menu === "more" || st.menu === "move" || st.menu === "delete"),
          onclick: (event) => { event.stopPropagation(); st.menu = st.menu ? null : "more"; paintBar(); },
        }, icon("more", { size: 15 })),
        moreMenu()));
    paintSaved();
    paintTools();
  }

  function moreMenu() {
    const note = st.open;
    if (st.menu === "delete") {
      return h("div", { class: "menu right nt-menu", role: "dialog", "aria-label": "Delete this note", onclick: (event) => event.stopPropagation() },
        h("p", { class: "menu-note", text: `Move ${note.title || "this note"} to the Vault's trash? You can get it back from there.` }),
        h("div", { class: "inline nt-confirm" },
          h("button", { class: "btn sm primary", type: "button", text: "Delete", onclick: () => trashNote() }),
          h("button", { class: "btn sm ghost", type: "button", text: "Cancel", onclick: () => { st.menu = null; paintBar(); } })));
    }
    if (st.menu === "move") {
      const choices = [{ path: "", name: NOTES }, ...st.folders.map((f) => ({ path: f.path, name: f.path.split("/").join(" / ") }))];
      return h("div", { class: "menu right nt-menu", role: "menu", "aria-label": "Move to a folder", onclick: (event) => event.stopPropagation() },
        h("div", { class: "menu-label", text: "Move to" }),
        choices.map((c) => h("button", {
          class: "menu-item", type: "button", role: "menuitemradio", "aria-checked": String(c.path === note.folder), disabled: c.path === note.folder ? true : null,
          onclick: () => moveNote(c.path),
        }, icon(c.path ? "folder" : "file", { size: 14 }), h("span", { text: c.name }))));
    }
    if (st.menu !== "more") return null;
    return h("div", { class: "menu right nt-menu", role: "menu", "aria-label": "Note actions", onclick: (event) => event.stopPropagation() },
      h("button", { class: "menu-item", type: "button", role: "menuitem", onclick: () => { st.menu = "move"; paintBar(); } }, icon("folder", { size: 14 }), "Move to a folder"),
      h("a", { class: "menu-item", role: "menuitem", href: vaultHash(note.path) }, icon("file", { size: 14 }), "Show in the Vault"),
      h("button", { class: "menu-item danger", type: "button", role: "menuitem", onclick: () => { st.menu = "delete"; paintBar(); } }, icon("trash", { size: 14 }), "Delete note"));
  }

  /* ---------- Actions ---------- */

  async function newNote() {
    if (!st.vault) return;
    await flushAll();
    const folder = st.filter !== "all" && st.filter !== "pinned" ? st.filter : "";
    try {
      const { note } = await api.post("/api/notes", { title: "Untitled", folder });
      st.notes.unshift(note);
      history.pushState(null, "", notesHash(note.path));
      await openNote(note.path, { quiet: true, focusTitle: true });
      refresh();
    } catch (error) {
      toast(error.message);
    }
  }

  async function togglePin() {
    const note = st.open;
    if (!note) return;
    await flushBody();
    try {
      const { note: saved } = await api.post("/api/notes/pin", { path: note.path, pinned: !note.pinned });
      Object.assign(note, { pinned: saved.pinned, mtime: saved.mtime, updatedAt: saved.updatedAt });
      paintBar();
      paintWhere();
      await loadList();
      paintFolders();
      paintList();
    } catch (error) {
      toast(error.message);
    }
  }

  async function moveNote(folder) {
    const note = st.open;
    st.menu = null;
    if (!note) return;
    await flushAll();
    try {
      const { note: moved } = await api.post("/api/notes/move", { path: note.path, folder });
      Object.assign(note, { path: moved.path, folder: moved.folder, mtime: moved.mtime, updatedAt: moved.updatedAt });
      history.replaceState(null, "", notesHash(note.path));
      toast(`Moved to ${folder ? folder.split("/").join(" / ") : NOTES}`);
    } catch (error) {
      toast(error.message);
    }
    paintBar();
    paintWhere();
    await refresh();
  }

  async function trashNote() {
    const note = st.open;
    st.menu = null;
    if (!note) return;
    clearTimeout(saveTimer);
    clearTimeout(renameTimer);
    pendingBody = null;
    pendingTitle = null;
    await chain;
    try {
      await api.post("/api/notes/trash", { path: note.path });
      st.open = null;
      editor?.destroy();
      editor = null;
      toast("Moved to the Vault's trash");
      location.hash = "#/notes";
    } catch (error) {
      toast(error.message);
      paintBar();
    }
    await refresh();
    paintPane();
  }

  async function openLink(name) {
    try {
      const hit = await api.get(`/api/notes/resolve?target=${encodeURIComponent(name)}&source=${encodeURIComponent(st.open?.path ?? "")}`);
      if (!hit?.path) {
        toast(`There is no note called ${name} yet.`);
        return;
      }
      await flushAll();
      location.hash = hit.note ? notesHash(hit.path) : vaultHash(hit.path);
    } catch (error) {
      toast(error.message);
    }
  }

  function openHref(href) {
    if (/^(https?:|mailto:)/i.test(href)) {
      window.open(href, "_blank", "noopener,noreferrer");
      return;
    }
    let target = href;
    try { target = decodeURIComponent(href); } catch { target = href; }
    openLink(target.replace(/\.md$/i, ""));
  }

  /* ---------- Title ---------- */

  titleInput.addEventListener("input", () => {
    if (titleInput.value.includes("\n")) titleInput.value = titleInput.value.replace(/\n/g, " ");
    sizeTitle();
    scheduleRename();
  });
  titleInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      flushTitle();
      editor?.focus("start");
    }
  });
  titleInput.addEventListener("blur", () => flushTitle());

  /* ---------- Wiring ---------- */

  const onDoc = (event) => {
    if (!el.contains(event.target)) return;
    let changed = false;
    if (st.menu && !event.target.closest?.(".nt-bar .menu-wrap")) { st.menu = null; changed = true; }
    if (changed) paintBar();
    if (st.folderMenu !== null && !event.target.closest?.(".nt-folder-row")) { st.folderMenu = null; paintFolders(); }
  };
  document.addEventListener("click", onDoc);
  el.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (st.menu) {
      st.menu = null;
      paintBar();
    } else if (st.folderMenu !== null) {
      st.folderMenu = null;
      paintFolders();
    }
  });

  const onLive = () => {
    clearTimeout(liveTimer);
    liveTimer = setTimeout(() => refresh(), LIVE_DELAY_MS);
  };
  const offNotes = store.on("live:notes", onLive);
  // The Vault screen, a chat's write_file and Obsidian change files too.
  const offVault = store.on("live:vault", (event) => {
    const changed = String(event?.changed ?? "");
    if (event?.scan || changed === NOTES || changed.startsWith(`${NOTES}/`)) onLive();
  });
  const onHide = () => { flushAll(); };
  window.addEventListener("pagehide", onHide);

  async function start() {
    paintFolders();
    paintList();
    paintPane();
    await loadList();
    if (disposed) return;
    paintFolders();
    paintList();
    if (route.sub && st.vault) await openNote(`${NOTES}/${route.sub}`);
    else paintPane();
  }
  start();

  return {
    el,
    update(next) {
      const path = next.sub ? `${NOTES}/${next.sub}` : null;
      if (path === (st.open?.path ?? null)) return;
      if (path) openNote(path);
      else closeNote();
    },
    dispose() {
      disposed = true;
      flushAll();
      editor?.destroy();
      clearTimeout(searchTimer);
      clearTimeout(liveTimer);
      offNotes();
      offVault();
      document.removeEventListener("click", onDoc);
      window.removeEventListener("pagehide", onHide);
    },
  };
}
