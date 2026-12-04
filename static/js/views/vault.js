/**
 * Vault: the Obsidian folder. A tree with search on the left, the open file in
 * the middle (notes rendered, with [[links]] that open their note, and a plain
 * editor), and on the right the notes linked to it and the index status.
 *
 * Route: #/vault or #/vault/<path inside the vault>.
 */

import { api } from "../api.js";
import { h, mount } from "../dom.js";
import { icon } from "../icons.js";
import { renderMarkdown } from "../markdown.js";
import * as store from "../store.js";
import { errorLine, toast } from "../ui.js";
import { wantPhone } from "../phone/shell.js";
import { addSheet } from "../phone/vaultsheet.js";

export function vaultHash(path) {
  return `#/vault/${String(path || "").split("/").map(encodeURIComponent).join("/")}`;
}

const GRAPH_STATES = {
  off: "Knowledge graph off",
  idle: "Knowledge graph ready to update",
  waiting: "Knowledge graph updates soon",
  running: "Building the knowledge graph...",
  ready: "Knowledge graph ready",
  error: "Knowledge graph failed",
  unavailable: "Knowledge graph not installed",
};

/** Turn [[links]] in rendered text into links that open their note. */
export function wikify(root, onOpen) {
  const pattern = /(!?)\[\[([^\]|#\n]+)(#[^\]|\n]*)?(?:\|([^\]\n]+))?\]\]/g;
  const walker = document.createTreeWalker(root, 4 /* NodeFilter.SHOW_TEXT */);
  const texts = [];
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (node.parentElement?.closest("code, pre, a, .md-code")) continue;
    if (node.nodeValue.includes("[[")) texts.push(node);
  }
  for (const node of texts) {
    const value = node.nodeValue;
    const frag = document.createDocumentFragment();
    let last = 0;
    for (const match of value.matchAll(pattern)) {
      frag.append(value.slice(last, match.index));
      const target = match[2].trim();
      const label = (match[4] || match[2] + (match[3] && match[3] !== "#" ? ` ${match[3]}` : "")).trim();
      frag.append(h("a", { class: "wl", href: "#", dataset: { target }, title: target, onclick: (event) => { event.preventDefault(); onOpen(target); } }, label));
      last = match.index + match[0].length;
    }
    frag.append(value.slice(last));
    node.replaceWith(frag);
  }
  return root;
}

function noteTitle(file) {
  return file.title || file.name.replace(/\.md$/i, "");
}

/** Most notes start with "# Their title". The page shows the title already. */
export function withoutTitleHeading(body, title) {
  const lines = String(body).split("\n");
  const first = lines.findIndex((line) => line.trim() !== "");
  if (first >= 0 && lines[first].trim().replace(/^#\s+/, "").trim().toLowerCase() === String(title).trim().toLowerCase() && /^#\s/.test(lines[first].trim())) {
    return lines.slice(first + 1).join("\n");
  }
  return body;
}

function fileIcon(entry) {
  if (entry.kind === "dir") return "folder";
  return "file";
}

function displayName(entry) {
  // Notes show without ".md", as in Obsidian. The API gives "md" without the dot.
  return entry.kind === "file" && /^\.?md$/i.test(entry.ext ?? "") ? entry.name.replace(/\.md$/i, "") : entry.name;
}

export function renderVault(route) {
  const st = {
    path: route.sub || "",
    children: new Map(),
    expanded: new Set([""]),
    file: null,
    editing: false,
    query: "",
    results: null,
    error: "",
    status: null,
  };

  const treeBox = h("div", { class: "tree-list", role: "tree", "aria-label": "Vault files" });
  const search = h("input", { class: "input", type: "search", placeholder: "Search the Vault", "aria-label": "Search the Vault", spellcheck: "false" });
  const addBtn = h("button", { class: "icon-btn", type: "button", title: "New note or folder", "aria-label": "New note or folder", "aria-haspopup": "menu" }, icon("plus"));
  const addMenu = h("div", { class: "menu right", hidden: true, role: "menu" });
  const notePane = h("div", { class: "note-pane" });
  const aside = h("aside", { class: "vault-aside", "aria-label": "Links" });
  const statusLine = h("div", { class: "vault-status" });

  const el = h("section", { class: "view vault-view", "aria-label": "Vault" },
    h("div", { class: "vault" },
      h("div", { class: "tree" },
        h("div", { class: "tree-head" }, search, h("div", { class: "menu-wrap" }, addBtn, addMenu)),
        // The screen's title on a phone (static/css/phone.css shows it there only).
        h("h1", { class: "p-only p-big", text: "Vault" }),
        treeBox,
        statusLine),
      notePane,
      aside));

  /* -- tree -- */

  async function loadFolder(path) {
    try {
      const data = await api.get(`/api/vault/tree?path=${encodeURIComponent(path)}`);
      st.children.set(path, data.entries);
      if (path === "") st.vaultName = data.name;
    } catch (error) {
      st.error = error.message;
    }
  }

  async function expandTo(path) {
    const parts = path.split("/").slice(0, -1);
    let acc = "";
    for (const part of parts) {
      acc = acc ? `${acc}/${part}` : part;
      st.expanded.add(acc);
      if (!st.children.has(acc)) await loadFolder(acc);
    }
  }

  function treeRows(path, depth) {
    const entries = st.children.get(path) ?? [];
    return entries.flatMap((entry) => {
      const open = entry.kind === "dir" && st.expanded.has(entry.path);
      const row = h("button", {
        class: `tn${entry.path === st.path ? " on" : ""}`, type: "button", role: "treeitem",
        "aria-expanded": entry.kind === "dir" ? String(open) : null, "aria-selected": String(entry.path === st.path),
        style: { paddingLeft: `${8 + depth * 16}px` }, title: entry.path,
        onclick: () => (entry.kind === "dir" ? toggle(entry.path) : openFile(entry.path)),
      }, entry.kind === "dir" ? h("span", { class: `chev${open ? " open" : ""}` }, icon("chevron", { size: 12 })) : h("span", { class: "chev" }),
      icon(fileIcon(entry), { size: 14 }), h("span", { class: "tn-name", text: displayName(entry) }));
      return open ? [row, ...treeRows(entry.path, depth + 1)] : [row];
    });
  }

  function renderTree() {
    if (st.results) {
      mount(treeBox, st.results.length
        ? st.results.map((r) => h("button", { class: `result${r.path === st.path ? " on" : ""}`, type: "button", onclick: () => openFile(r.path) },
          h("span", { class: "result-title", text: r.title || r.path }),
          h("span", { class: "result-path", text: r.path }),
          r.snippet ? h("span", { class: "result-snippet", text: r.snippet }) : null))
        : h("p", { class: "sub pad", text: "Nothing found." }));
      return;
    }
    if (st.error && !st.children.size) {
      mount(treeBox, h("div", { class: "pad" }, errorLine(st.error)));
      return;
    }
    const rows = treeRows("", 0);
    mount(treeBox, rows.length ? rows : h("p", { class: "sub pad", text: "This Vault is empty. Press + to make a note." }));
  }

  async function toggle(path) {
    if (st.expanded.has(path)) {
      st.expanded.delete(path);
      if (st.lastFolder === path) st.lastFolder = path.split("/").slice(0, -1).join("/");
    } else {
      st.expanded.add(path);
      st.lastFolder = path;
      if (!st.children.has(path)) await loadFolder(path);
    }
    renderTree();
  }

  /* -- file -- */

  function openFile(path) {
    location.hash = vaultHash(path);
  }

  async function openLink(target) {
    try {
      const { path } = await api.get(`/api/vault/resolve?target=${encodeURIComponent(target)}&source=${encodeURIComponent(st.path)}`);
      if (path) openFile(path);
      else toast(`No note called ${target} yet.`);
    } catch (error) {
      toast(error.message);
    }
  }

  async function loadFile() {
    st.editing = store.state.vaultEditNext === st.path && Boolean(st.path);
    store.state.vaultEditNext = null;
    if (!st.path) {
      st.file = null;
      renderNote();
      renderAside();
      return;
    }
    try {
      st.file = await api.get(`/api/vault/file?path=${encodeURIComponent(st.path)}`);
      st.error = "";
    } catch (error) {
      st.file = { error: error.message, path: st.path };
    }
    renderNote();
    loadAside();
  }

  function props(frontmatter) {
    const entries = Object.entries(frontmatter ?? {}).filter(([k]) => k !== "id");
    if (!entries.length) return null;
    return h("div", { class: "props" }, entries.flatMap(([key, value]) => [
      h("span", { class: "prop-key", text: key }),
      h("span", { class: "prop-value" }, Array.isArray(value) ? value.map((v) => h("span", { class: "tag", text: String(v) })) : String(value ?? "")),
    ]));
  }

  function noteBody(file) {
    const wrap = h("div", { class: "note-body" });
    if (file.kind === "markdown") {
      wrap.append(wikify(renderMarkdown(withoutTitleHeading(file.body ?? file.text ?? "", noteTitle(file))), openLink));
    } else if (file.kind === "office") {
      wrap.append(renderMarkdown(file.text ?? ""));
    } else if (file.kind === "text") {
      wrap.append(h("pre", { class: "md-code plain", text: file.text ?? "" }));
    } else if (file.kind === "image") {
      wrap.append(h("img", { class: "note-image", src: `/api/vault/raw?path=${encodeURIComponent(file.path)}`, alt: file.name }));
    } else if (file.kind === "pdf") {
      wrap.append(h("iframe", { class: "pdf-frame", src: `/api/vault/raw?path=${encodeURIComponent(file.path)}`, title: file.name }));
    } else {
      wrap.append(h("p", { class: "sub", text: "This file cannot be shown here." }));
    }
    return wrap;
  }

  function editor(file) {
    const area = h("textarea", { class: "note-editor", "aria-label": "Note text", spellcheck: "true" });
    area.value = file.text ?? "";
    const save = async () => {
      try {
        const result = await api.put(`/api/vault/file`, { path: file.path, text: area.value, expectedMtime: file.mtime });
        file.mtime = result.mtime;
        toast("Saved.");
        await loadFile();
      } catch (error) {
        toast(error.kind === "conflict" ? "This note changed somewhere else. Copy your text, then reopen the note." : error.message);
      }
    };
    area.addEventListener("keydown", (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "s") {
        event.preventDefault();
        save();
      }
    });
    setTimeout(() => area.focus(), 0);
    return h("div", { class: "note-edit" }, area,
      h("div", { class: "actions" },
        h("button", { class: "btn ghost", type: "button", text: "Cancel", onclick: () => { st.editing = false; renderNote(); } }),
        h("button", { class: "btn primary", type: "button", text: "Save", onclick: save })));
  }

  function noteMenu(file) {
    const menu = h("div", { class: "menu right", hidden: true, role: "menu" });
    const button = h("button", { class: "icon-btn", type: "button", "aria-label": "More", title: "More", "aria-haspopup": "menu", onclick: (event) => {
      event.stopPropagation();
      menu.hidden = !menu.hidden;
    } }, icon("more"));
    mount(menu,
      h("button", { class: "menu-item", type: "button", role: "menuitem", text: "Rename", onclick: async () => {
        menu.hidden = true;
        const name = window.prompt("New name", file.name);
        if (!name?.trim() || name === file.name) return;
        try {
          const result = await api.post("/api/vault/rename", { path: file.path, name: name.trim() });
          st.children.clear();
          await loadFolder("");
          await expandTo(result.path);
          toast(result.updated?.length ? `Renamed. Links updated in ${result.updated.length} note${result.updated.length === 1 ? "" : "s"}.` : "Renamed.");
          openFile(result.path);
        } catch (error) {
          toast(error.message);
        }
      } }),
      h("button", { class: "menu-item", type: "button", role: "menuitem", text: "Move to trash", onclick: async () => {
        menu.hidden = true;
        if (!window.confirm(`Move ${file.name} to the Vault's trash?`)) return;
        try {
          await api.post("/api/vault/trash", { path: file.path });
          st.children.clear();
          await loadFolder("");
          toast("Moved to the trash.");
          location.hash = "#/vault";
        } catch (error) {
          toast(error.message);
        }
      } }));
    return h("div", { class: "menu-wrap" }, button, menu);
  }

  function askAbout(file) {
    store.state.pendingAttachments = [{ path: file.absolute ?? file.path, name: file.name, display: `Vault/${file.path}`, rel: file.path }];
    location.hash = "#/chat";
  }

  function renderNote() {
    const file = st.file;
    // The phone layout shows the files or the open file, one at a time (static/css/phone.css).
    el.querySelector(".vault")?.classList.toggle("has-file", Boolean(file));
    if (!file) {
      mount(notePane, h("div", { class: "empty" }, h("div", null,
        h("i", { class: "mark", "aria-hidden": "true" }),
        h("p", { text: st.vaultName ? `Pick a file in ${st.vaultName}.` : "Pick a file." }))));
      return;
    }
    if (file.error) {
      mount(notePane, h("div", { class: "note" }, errorLine(file.error)));
      return;
    }
    const crumbs = file.path.split("/").slice(0, -1).join(" / ");
    const editable = file.kind === "markdown" || file.kind === "text";
    mount(notePane, h("article", { class: "note" }, h("div", { class: "col fade" },
      h("div", { class: "note-tools" },
        h("a", { class: "btn sm ghost vault-back", href: "#/vault", "aria-label": "Back to the files" }, icon("back", { size: 14 }), "Files"),
        h("span", { class: "crumbs", text: crumbs }),
        h("span", { class: "sp" }),
        file.obsidianUri ? h("a", { class: "btn sm ghost", href: file.obsidianUri, title: "Open in Obsidian" }, icon("out", { size: 14 }), "Open in Obsidian") : null,
        h("button", { class: "btn sm", type: "button", onclick: () => askAbout(file) }, icon("chat", { size: 14 }), "Ask about this"),
        editable && !st.editing ? h("button", { class: "btn sm", type: "button", text: "Edit", onclick: () => { st.editing = true; renderNote(); } }) : null,
        noteMenu(file)),
      h("h1", { class: "note-title", text: noteTitle(file) }),
      file.kind === "markdown" && !st.editing ? props(file.frontmatter) : null,
      st.editing ? editor(file) : noteBody(file))));
  }

  /* -- aside: links and graph -- */

  let asideData = null;

  async function loadAside() {
    if (!st.path) {
      asideData = null;
      renderAside();
      return;
    }
    try {
      const [links, graph] = await Promise.all([
        api.get(`/api/vault/links?path=${encodeURIComponent(st.path)}`),
        api.get(`/api/vault/graph?path=${encodeURIComponent(st.path)}`),
      ]);
      asideData = { links, graph };
    } catch {
      asideData = null;
    }
    renderAside();
  }

  function graphSvg(graph) {
    const nodes = graph?.nodes ?? [];
    if (nodes.length < 2) return null;
    const center = nodes.find((n) => n.id === st.path) ?? nodes[0];
    const others = nodes.filter((n) => n !== center).slice(0, 12);
    const W = 248;
    const H = 200;
    const cx = W / 2;
    const cy = H / 2;
    const r = 70;
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.setAttribute("class", "graph");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", `${others.length} linked notes`);
    const pos = new Map([[center.id, [cx, cy]]]);
    others.forEach((n, i) => {
      const a = (i / others.length) * Math.PI * 2 - Math.PI / 2;
      pos.set(n.id, [cx + Math.cos(a) * r, cy + Math.sin(a) * r * 0.8]);
    });
    for (const edge of graph.edges ?? []) {
      const a = pos.get(edge.source);
      const b = pos.get(edge.target);
      if (!a || !b) continue;
      const line = document.createElementNS(ns, "line");
      line.setAttribute("x1", a[0]); line.setAttribute("y1", a[1]); line.setAttribute("x2", b[0]); line.setAttribute("y2", b[1]);
      svg.append(line);
    }
    for (const n of [center, ...others]) {
      const [x, y] = pos.get(n.id);
      const g = document.createElementNS(ns, "g");
      g.setAttribute("class", `gnode${n === center ? " me" : ""}`);
      g.setAttribute("tabindex", "0");
      g.addEventListener("click", () => openFile(n.id));
      const c = document.createElementNS(ns, "circle");
      c.setAttribute("cx", x); c.setAttribute("cy", y); c.setAttribute("r", n === center ? 7 : 5);
      const t = document.createElementNS(ns, "text");
      t.setAttribute("x", x); t.setAttribute("y", y + (y < cy ? -11 : 17)); t.setAttribute("text-anchor", "middle");
      const label = (n.title || n.id.split("/").pop().replace(/\.md$/i, ""));
      t.textContent = label.length > 18 ? `${label.slice(0, 17)}...` : label;
      const title = document.createElementNS(ns, "title");
      title.textContent = n.id;
      g.append(title, c, t);
      svg.append(g);
    }
    return svg;
  }

  function linkList(items, empty) {
    if (!items?.length) return h("p", { class: "sub", text: empty });
    return items.map((item) => item.path
      ? h("a", { class: "blink", href: vaultHash(item.path), title: item.path, text: item.title || item.path.split("/").pop().replace(/\.md$/i, "") })
      : h("span", { class: "blink missing", title: "No note with this name yet", text: item.target }));
  }

  function renderAside() {
    if (!st.path || !asideData) {
      mount(aside, h("h3", { text: "Links" }), h("p", { class: "sub", text: st.path ? "Loading..." : "Open a note to see its links." }));
      return;
    }
    const { links, graph } = asideData;
    // Graphify names a note twice (its page "X.md" and its heading "X"); show
    // the other things it found, once each, without this note itself.
    const here = st.file && !st.file.error ? noteTitle(st.file).toLowerCase() : "";
    const seen = new Set();
    const related = (graph?.graphify?.nodes ?? []).filter((n) => {
      const label = String(n.label ?? "").replace(/\.md$/i, "").trim();
      const key = label.toLowerCase();
      if (!label || key === here || seen.has(key)) return false;
      seen.add(key);
      n.label = label;
      return true;
    });
    mount(aside,
      h("h3", { text: "Graph" }),
      graphSvg(graph?.links) ?? h("p", { class: "sub", text: "No links yet." }),
      h("h3", { text: "Linked here" }), linkList(links.backlinks, "Nothing links here yet."),
      h("h3", { text: "Links" }), linkList(links.outlinks, "No links in this note."),
      related.length ? [h("h3", { text: "In the knowledge graph" }), related.slice(0, 12).map((n) => h("span", { class: "blink plain", title: n.id, text: n.label }))] : null);
  }

  /* -- status -- */

  async function loadStatus() {
    try {
      st.status = await api.get("/api/vault/status");
    } catch {
      st.status = null;
    }
    renderStatus();
  }

  function renderStatus() {
    const s = st.status;
    if (!s) {
      mount(statusLine);
      return;
    }
    const files = s.index?.files ?? 0;
    const graph = s.graph ?? {};
    const graphText = GRAPH_STATES[graph.state] ?? "";
    const extra = graph.state === "ready" && graph.nodes ? ` · ${graph.nodes.toLocaleString("en-US")} nodes` : "";
    mount(statusLine,
      h("span", { class: "dot", "aria-hidden": "true" }),
      h("span", { text: `${files.toLocaleString("en-US")} file${files === 1 ? "" : "s"} indexed` }),
      graphText ? h("span", { class: "faint", title: graph.error || "", text: `${graphText}${extra}` }) : null);
  }

  /* -- wiring -- */

  let searchTimer = null;
  search.addEventListener("input", () => {
    clearTimeout(searchTimer);
    const q = search.value.trim();
    if (!q) {
      st.results = null;
      renderTree();
      return;
    }
    searchTimer = setTimeout(async () => {
      try {
        st.results = (await api.get(`/api/vault/search?q=${encodeURIComponent(q)}`)).results;
      } catch (error) {
        st.results = [];
        toast(error.message);
      }
      renderTree();
    }, 250);
  });
  search.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      search.value = "";
      st.results = null;
      renderTree();
    }
  });

  // On a phone the folder last opened in the list counts too: + adds to the folder you are in.
  const currentFolder = () => (st.file && !st.file.error ? st.file.path.split("/").slice(0, -1).join("/") : wantPhone() ? st.lastFolder ?? "" : "");
  // Files from this device or a phone go into the open file's folder, or the Vault's top.
  const uploadInput = h("input", { type: "file", multiple: true, hidden: true });
  uploadInput.addEventListener("change", async () => {
    const files = [...(uploadInput.files ?? [])];
    uploadInput.value = "";
    uploadInput.removeAttribute("accept");
    uploadInput.removeAttribute("capture");
    if (!files.length) return;
    const folder = currentFolder();
    let saved = 0;
    for (const file of files) {
      try {
        await api.upload(`/api/vault/upload?folder=${encodeURIComponent(folder)}`, file);
        saved += 1;
      } catch (error) {
        toast(`${file.name}: ${error.message}`);
      }
    }
    if (saved) {
      await loadFolder(folder);
      st.expanded.add(folder);
      renderTree();
      toast(saved === 1 ? `Saved in ${folder || "the Vault"}.` : `${saved} files saved in ${folder || "the Vault"}.`);
    }
  });
  addMenu.after(uploadInput);
  async function newNoteHere() {
    const title = window.prompt("Note name", "Untitled");
    if (!title?.trim()) return;
    try {
      const { path } = await api.post("/api/vault/note", { folder: currentFolder(), title: title.trim() });
      const folder = path.split("/").slice(0, -1).join("/");
      await loadFolder(folder);
      store.state.vaultEditNext = path;
      openFile(path);
    } catch (error) {
      toast(error.message);
    }
  }

  async function newFolderHere() {
    const name = window.prompt("Folder name", "");
    if (!name?.trim()) return;
    try {
      await api.post("/api/vault/folder", { parent: currentFolder(), name: name.trim() });
      await loadFolder(currentFolder());
      st.expanded.add(currentFolder());
      renderTree();
    } catch (error) {
      toast(error.message);
    }
  }

  /** On a phone: a picture from the camera, photos, or any file. */
  function pickUpload(kind) {
    if (kind === "files") uploadInput.removeAttribute("accept");
    else uploadInput.accept = "image/*";
    if (kind === "camera") uploadInput.setAttribute("capture", "environment");
    else uploadInput.removeAttribute("capture");
    uploadInput.click();
  }

  addBtn.addEventListener("click", (event) => {
    event.stopPropagation();
    if (wantPhone()) {
      addSheet({ folder: currentFolder(), pick: pickUpload, newFolder: newFolderHere, newNote: newNoteHere });
      return;
    }
    if (!addMenu.hidden) {
      addMenu.hidden = true;
      return;
    }
    mount(addMenu,
      h("button", { class: "menu-item", type: "button", role: "menuitem", text: "New note", onclick: () => {
        addMenu.hidden = true;
        newNoteHere();
      } }),
      h("button", { class: "menu-item", type: "button", role: "menuitem", text: "Upload files", onclick: () => {
        addMenu.hidden = true;
        uploadInput.click();
      } }),
      h("button", { class: "menu-item", type: "button", role: "menuitem", text: "New folder", onclick: () => {
        addMenu.hidden = true;
        newFolderHere();
      } }));
    addMenu.hidden = false;
  });
  const onDocClick = (event) => {
    if (!event.target.closest?.(".menu-wrap")) for (const m of el.querySelectorAll(".menu")) m.hidden = true;
  };
  document.addEventListener("click", onDocClick);

  let liveTimer = null;
  const offVault = store.on("live:vault", () => {
    clearTimeout(liveTimer);
    liveTimer = setTimeout(async () => {
      for (const path of [...st.children.keys()]) await loadFolder(path);
      renderTree();
      loadStatus();
      if (st.path && !st.editing) {
        const before = st.file?.mtime;
        try {
          const fresh = await api.get(`/api/vault/file?path=${encodeURIComponent(st.path)}`);
          if (fresh.mtime !== before) {
            st.file = fresh;
            renderNote();
            loadAside();
          }
        } catch {
          /* the file may be gone; the tree shows it */
        }
      }
    }, 400);
  });
  const offGraph = store.on("live:graph", (status) => {
    if (st.status) st.status.graph = status;
    renderStatus();
  });

  (async () => {
    await loadFolder("");
    if (st.path) await expandTo(st.path);
    renderTree();
    await loadFile();
    loadStatus();
  })();
  renderNote();
  renderAside();

  return {
    el,
    /** Another file in the Vault: keep the tree as it is. */
    update: async (next) => {
      st.path = next.sub || "";
      if (st.path) await expandTo(st.path);
      renderTree();
      await loadFile();
    },
    dispose: () => {
      document.removeEventListener("click", onDocClick);
      offVault();
      offGraph();
      clearTimeout(liveTimer);
      clearTimeout(searchTimer);
    },
  };
}
