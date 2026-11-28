/**
 * Mail: an ordinary inbox in three panes. Folders on the left (special ones
 * first, then the account's own), the message list in the middle, and the
 * open message on the right. Compose opens as a card over the page.
 *
 * Route: #/mail or #/mail/<message id>.
 *
 * Message bodies never pass through `innerHTML`: HTML mail arrives as a
 * sanitised node tree and is built by mailbody.js, plain mail is a text node.
 * Remote images load only through the server, and only when the reading
 * preference or the Show images button says so.
 */

import { api } from "../api.js";
import { h, mount } from "../dom.js";
import { renderMailHtml, remoteBar } from "../mailbody.js";
import * as store from "../store.js";
import { errorLine, foldLine, toast } from "../ui.js";
import { createComposer } from "./mailparts/compose.js";
import { micon } from "./mailparts/icons.js";
import {
  SPECIAL, ago, folderTree, foldersOf, fullTime, initials, listTime, previewText, roleFolder, senderName, size, specialPaths,
} from "./mailparts/util.js";

export function mailHash(id) {
  return id ? `#/mail/${encodeURIComponent(id)}` : "#/mail";
}

const ACCOUNT_KEY = "athena-lite.mail.account";
const OPEN_KEY = "athena-lite.mail.openFolders";

/** Folders with subfolders start folded; the ones opened are remembered here. */
function readOpen() {
  try {
    return new Set(JSON.parse(localStorage.getItem(OPEN_KEY) || "[]"));
  } catch {
    return new Set();
  }
}

function writeOpen(open) {
  try {
    localStorage.setItem(OPEN_KEY, JSON.stringify([...open]));
  } catch {
    /* only a convenience */
  }
}

function readStored() {
  try {
    return localStorage.getItem(ACCOUNT_KEY) ?? "";
  } catch {
    return "";
  }
}

function writeStored(value) {
  try {
    localStorage.setItem(ACCOUNT_KEY, value);
  } catch {
    /* only a convenience */
  }
}

const emptyBox = (text, ...extra) => h("div", { class: "empty mail-empty" }, h("div", null,
  h("i", { class: "mark", "aria-hidden": "true" }), h("p", { text }), extra.length ? h("p", { class: "mail-empty-act" }, extra) : null));

export function renderMail(route) {
  const st = {
    // To and Cc lists opened past their one line, as "<message id>:to" or ":cc".
    openHeads: new Set(),
    loaded: false,
    error: "",
    accounts: [],
    settings: {},
    accountId: readStored(),
    /** {kind: "special", id} or {kind: "folder", accountId, folder} */
    box: { kind: "special", id: "inbox" },
    query: "",
    unreadOnly: false,
    rows: [],
    more: false,
    cutoff: 0,
    listKey: "",
    listLoading: false,
    listError: "",
    /** accountId -> {folder: unread} as the list answers last said */
    unread: {},
    drafts: [],
    outbox: [],
    openId: route.sub || "",
    message: null,
    html: null,
    loadRemote: false,
    replyDraft: null,
    readerError: "",
    attText: {},
    syncing: false,
  };
  const fetchedOnce = new Set();

  const pref = (name, fallback) => store.state.boot?.prefs?.[name] ?? st.settings?.[name] ?? fallback;
  const accountOf = (id) => st.accounts.find((a) => a.id === id) ?? null;
  /** The accounts the page shows: the one picked, or every one switched on. */
  const shown = () => {
    if (st.accountId) {
      const one = accountOf(st.accountId);
      if (one) return [one];
    }
    return st.accounts.filter((a) => a.enabled !== false);
  };

  /* -- the page -- */

  const foldersPane = h("aside", { class: "mail-folders", "aria-label": "Mail folders" });
  const listTitle = h("h2", { class: "mail-ltitle" });
  const listCount = h("span", { class: "mail-lcount" });
  const unreadBtn = h("button", { class: "mail-filter", type: "button", "aria-pressed": "false", text: "Unread", title: "Show only unread mail" });
  const syncBtn = h("button", { class: "icon-btn mail-sync-btn", type: "button", "aria-label": "Sync", title: "Check for new mail" }, micon("refresh"));
  const search = h("input", { class: "input mail-search", type: "search", placeholder: "Search mail", "aria-label": "Search mail", spellcheck: "false" });
  const items = h("div", { class: "mail-items", role: "list", "aria-label": "Messages" });
  const listPane = h("section", { class: "mail-list", "aria-label": "Message list" },
    h("div", { class: "mail-lhead" },
      h("div", { class: "mail-lrow" }, listTitle, listCount, h("span", { class: "sp" }), unreadBtn),
      h("label", { class: "mail-searchbox" }, micon("search", { size: 14 }), search)),
    items);
  const readerPane = h("section", { class: "mail-reader", "aria-label": "Message" });
  const outboxBar = h("div", { class: "mail-outbox", hidden: true, "aria-live": "polite" });
  const grid = h("div", { class: "mail" }, foldersPane, listPane, readerPane);
  const pageBox = h("div", { class: "mail-page" }, outboxBar, grid);

  const composer = createComposer({
    accounts: () => st.accounts,
    pref,
    onSent: () => loadOutbox(),
    onDrafts: () => loadDrafts(),
  });

  const syncedLine = h("span", { class: "mail-synced", "aria-live": "polite" });
  const bar = h("header", { class: "bar" }, h("h1", { id: "mail-title", text: "Mail" }), h("span", { class: "sp" }), syncedLine, syncBtn);
  const el = h("section", { class: "view mail-view", "aria-labelledby": "mail-title" }, bar, pageBox, composer.el);

  /* -- loading -- */

  async function loadAccounts() {
    try {
      const payload = await api.get("/api/mail/accounts");
      st.accounts = payload.accounts ?? [];
      st.settings = payload.settings ?? {};
      st.error = "";
      if (st.accountId && !accountOf(st.accountId)) st.accountId = "";
      if (st.accounts.length === 1) st.accountId = st.accounts[0].id;
      if (st.box.kind === "folder" && !accountOf(st.box.accountId)) st.box = { kind: "special", id: "inbox" };
    } catch (error) {
      st.error = error.message;
    }
    st.loaded = true;
  }

  /** What the list asks the server for: one folder per account shown. */
  function targets() {
    if (st.box.kind === "folder") {
      const account = accountOf(st.box.accountId);
      return account ? [{ account, folder: st.box.folder, filter: null }] : [];
    }
    const id = st.box.id;
    return shown().flatMap((account) => {
      if (id === "starred") {
        const folder = roleFolder(account, "flagged");
        return [{ account, folder: folder || "INBOX", filter: folder ? null : (m) => m.flagged }];
      }
      const folder = roleFolder(account, id);
      return folder ? [{ account, folder, filter: null }] : [];
    });
  }

  const keyOf = () => JSON.stringify([st.accountId, st.box, st.query]);

  async function loadList({ older = false, refresh = false } = {}) {
    if (!st.accounts.length) return;
    if (st.box.kind === "special" && st.box.id === "drafts") {
      await loadDrafts();
      return;
    }
    const key = keyOf();
    const list = targets();
    if (!older && !refresh) {
      st.rows = [];
      st.more = false;
      st.cutoff = 0;
      st.listLoading = true;
      renderList();
    }
    const before = older ? st.cutoff : 0;
    let answers;
    try {
      answers = await Promise.all(list.map(async (t) => {
        const params = new URLSearchParams({ accountId: t.account.id, folder: t.folder, q: st.query });
        if (before) params.set("before", String(before));
        return { t, p: await api.get(`/api/mail/messages?${params}`) };
      }));
    } catch (error) {
      if (keyOf() !== key) return;
      st.listLoading = false;
      st.listError = error.message;
      renderList();
      return;
    }
    if (keyOf() !== key) return;
    st.listLoading = false;
    st.listError = "";
    let fresh = [];
    let cut = 0;
    let anyMore = false;
    for (const { t, p } of answers) {
      if (p.unread && typeof p.unread === "object") st.unread[t.account.id] = { ...p.unread };
      const rows = (p.messages ?? []).filter((m) => !t.filter || t.filter(m));
      fresh.push(...rows);
      if (p.more) {
        anyMore = true;
        const last = (p.messages ?? []).at(-1)?.dateAt ?? 0;
        if (last > cut) cut = last;
      }
    }
    // Several accounts in one list: show only down to the newest point any of
    // them stopped at, so the next page cannot leave a gap in the order.
    if (cut) fresh = fresh.filter((m) => (m.dateAt ? m.dateAt >= cut : !older));
    const seen = new Set();
    fresh = fresh.filter((m) => !seen.has(m.id) && seen.add(m.id));
    if (older) {
      const have = new Set(st.rows.map((m) => m.id));
      st.rows = st.rows.concat(fresh.filter((m) => !have.has(m.id)));
      st.more = anyMore;
      st.cutoff = cut;
    } else if (refresh && st.listKey === key && st.more && st.rows.length > fresh.length) {
      // A refresh keeps the older pages already scrolled to.
      const edge = fresh.reduce((low, m) => (m.dateAt && m.dateAt < low ? m.dateAt : low), Infinity);
      const ids = new Set(fresh.map((m) => m.id));
      st.rows = fresh.concat(st.rows.filter((m) => m.dateAt && m.dateAt < edge && !ids.has(m.id)));
    } else {
      st.rows = fresh;
      st.more = anyMore;
      st.cutoff = cut;
    }
    st.rows.sort((a, b) => (b.dateAt ?? 0) - (a.dateAt ?? 0));
    st.listKey = key;
    renderList();
    renderFolders();
    if (!older && !refresh && !st.rows.length && !st.query) firstFetch(list);
  }

  /** A folder nothing was ever fetched into: fetch it once, on the spot. */
  async function firstFetch(list) {
    const todo = list.filter((t) => t.account.canConnect !== false && t.account.enabled !== false && !fetchedOnce.has(`${t.account.id}\u0000${t.folder}`));
    if (!todo.length) return;
    for (const t of todo) fetchedOnce.add(`${t.account.id}\u0000${t.folder}`);
    await syncTargets(todo, { quiet: true });
  }

  async function loadMore() {
    if (!st.more || st.loadingOlder) return;
    st.loadingOlder = true;
    try {
      await loadList({ older: true });
    } finally {
      st.loadingOlder = false;
    }
  }

  async function loadDrafts() {
    try {
      const payload = await api.get(`/api/mail/drafts?accountId=${encodeURIComponent(st.accountId)}`);
      st.drafts = payload.drafts ?? [];
    } catch (error) {
      if (isDrafts()) st.listError = error.message;
    }
    if (isDrafts()) {
      st.listLoading = false;
      renderList();
    }
    renderFolders();
  }

  let outboxTimer = null;

  async function loadOutbox() {
    clearTimeout(outboxTimer);
    try {
      st.outbox = (await api.get("/api/mail/outbox")).outgoing ?? [];
    } catch {
      st.outbox = [];
    }
    renderOutbox();
    const waiting = st.outbox.some((m) => m.status === "sending" || (m.status === "queued" && (!m.scheduled || (m.sendAt ?? 0) - Date.now() < 60_000)));
    if (waiting && !disposed) outboxTimer = setTimeout(loadOutbox, 1000);
  }

  /* -- actions -- */

  async function syncTargets(list, { quiet = false } = {}) {
    const byAccount = new Map();
    for (const t of list) {
      if (t.account.canConnect === false || t.account.enabled === false) continue;
      if (!byAccount.has(t.account.id)) byAccount.set(t.account.id, { account: t.account, folders: new Set() });
      byAccount.get(t.account.id).folders.add(t.folder);
    }
    if (!byAccount.size) {
      if (!quiet) toast("Nothing to sync. Check the account in Settings, Mail.");
      return;
    }
    st.syncing = true;
    renderSyncState();
    let fresh = 0;
    const problems = [];
    await Promise.all([...byAccount.values()].map(async ({ account, folders }) => {
      for (const folder of folders) {
        try {
          const result = await api.post(`/api/mail/accounts/${encodeURIComponent(account.id)}/sync`, { folder });
          fresh += Number(result.new) || 0;
          if (result.account) Object.assign(account, result.account);
        } catch (error) {
          problems.push(`${account.name}: ${error.message}`);
        }
      }
    }));
    st.syncing = false;
    if (disposed) return;
    for (const problem of problems) toast(problem);
    if (!quiet && !problems.length) toast(fresh ? `${fresh} new message${fresh === 1 ? "" : "s"}.` : "No new mail.");
    await loadAccounts();
    await loadList({ refresh: true });
    renderFolders();
    renderSyncState();
  }

  function syncNow() {
    if (st.syncing) return;
    const list = isDrafts() ? shown().map((account) => ({ account, folder: "INBOX" })) : targets();
    syncTargets(list);
  }

  function bumpUnread(message, delta) {
    const map = (st.unread[message.accountId] ??= {});
    const account = accountOf(message.accountId);
    const now = map[message.folder] ?? account?.unread?.[message.folder] ?? 0;
    map[message.folder] = Math.max(0, now + delta);
  }

  function patchRow(id, fields) {
    const row = st.rows.find((m) => m.id === id);
    if (row) Object.assign(row, fields);
    if (st.message?.id === id) Object.assign(st.message, fields);
  }

  async function setFlags(message, patch) {
    const wasSeen = Boolean(message.seen);
    patchRow(message.id, patch);
    if (patch.seen !== undefined && patch.seen !== wasSeen) bumpUnread(message, patch.seen ? -1 : 1);
    renderList();
    renderFolders();
    if (st.message?.id === message.id) renderReader();
    try {
      const result = await api.patch(`/api/mail/messages/${encodeURIComponent(message.id)}`, patch);
      if (result.message) patchRow(message.id, { seen: result.message.seen, flagged: result.message.flagged });
      if (result.serverError) toast(`Changed here, not on the server: ${result.serverError}`);
    } catch (error) {
      const undo = {};
      if (patch.seen !== undefined) undo.seen = wasSeen;
      if (patch.flagged !== undefined) undo.flagged = !patch.flagged;
      patchRow(message.id, undo);
      if (patch.seen !== undefined && patch.seen !== wasSeen) bumpUnread(message, patch.seen ? 1 : -1);
      toast(error.message);
    }
    renderList();
    renderFolders();
    if (st.message?.id === message.id) renderReader();
  }

  /** Take a message out of the list and open the next one, as mail clients do. */
  function dropRow(message) {
    const index = st.rows.findIndex((m) => m.id === message.id);
    if (index !== -1) st.rows.splice(index, 1);
    if (!message.seen) bumpUnread(message, -1);
    const next = st.rows[index] ?? st.rows[index - 1] ?? null;
    if (st.openId === message.id) {
      st.openId = "";
      st.message = null;
      location.hash = mailHash(next?.id ?? "");
    }
    renderList();
    renderFolders();
    renderReader();
  }

  async function moveTo(message, folder, label) {
    try {
      await api.post(`/api/mail/messages/${encodeURIComponent(message.id)}/move`, { folder });
      toast(`Moved to ${label}.`);
      dropRow(message);
    } catch (error) {
      toast(error.message);
    }
  }

  async function archive(message) {
    const account = accountOf(message.accountId);
    const folder = roleFolder(account, "archive");
    if (!folder) {
      toast("This account has no Archive folder.");
      return;
    }
    try {
      await api.post(`/api/mail/messages/${encodeURIComponent(message.id)}/move`, { folder });
      toast("Archived.");
      dropRow(message);
    } catch (error) {
      toast(error.message);
    }
  }

  async function remove(message) {
    const account = accountOf(message.accountId);
    const inTrash = roleFolder(account, "trash") === message.folder;
    try {
      if (inTrash) {
        if (!window.confirm("Delete this message for good? This cannot be undone.")) return;
        await api.post(`/api/mail/messages/${encodeURIComponent(message.id)}/move`, { permanent: true });
        toast("Deleted.");
      } else {
        await api.del(`/api/mail/messages/${encodeURIComponent(message.id)}`);
        toast("Moved to Trash.");
      }
      dropRow(message);
    } catch (error) {
      toast(error.message);
    }
  }

  async function addFolder(account) {
    const name = window.prompt(`New folder in ${account.name}`, "");
    if (!name?.trim()) return;
    try {
      const result = await api.post("/api/mail/folders", { accountId: account.id, name: name.trim() });
      if (result.folders) account.folders = result.folders;
      toast("Folder created.");
    } catch (error) {
      toast(error.message);
    }
    renderFolders();
  }

  async function deleteFolder(account, folder) {
    const typed = window.prompt(`Type ${folder.label} to delete it and every message in it, on the server. This cannot be undone.`, "");
    if (typed === null) return;
    if (typed.trim() !== folder.label && typed.trim() !== folder.name) {
      toast("The name did not match. Nothing was deleted.");
      return;
    }
    try {
      const result = await api.post("/api/mail/folders/delete", { accountId: account.id, name: folder.name, confirm: folder.name });
      if (result.folders) account.folders = result.folders;
      toast("Folder deleted.");
      if (st.box.kind === "folder" && st.box.accountId === account.id && st.box.folder === folder.name) pickBox({ kind: "special", id: "inbox" });
    } catch (error) {
      toast(error.message);
    }
    renderFolders();
  }

  async function deleteDraft(item) {
    if (!window.confirm("Delete this draft?")) return;
    try {
      if (item.kind === "reply") await api.del(`/api/mail/messages/${encodeURIComponent(item.messageId)}/draft`);
      else await api.del(`/api/mail/new-drafts/${encodeURIComponent(item.id)}`);
      if (st.replyDraft && item.kind === "reply" && item.messageId === st.message?.id) {
        st.replyDraft = null;
        renderReader();
      }
    } catch (error) {
      toast(error.message);
    }
    await loadDrafts();
  }

  async function openDraft(item) {
    if (item.kind !== "reply") {
      composer.open({ mode: "new", saved: item });
      return;
    }
    try {
      const payload = await api.get(`/api/mail/messages/${encodeURIComponent(item.messageId)}`);
      composer.open({ mode: "reply", message: payload.message, saved: { ...item, kind: "reply" } });
    } catch (error) {
      toast(error.message);
    }
  }

  function write(mode, message = null) {
    if (mode === "new") {
      composer.open({ mode, accountId: st.accountId });
      return;
    }
    const saved = mode !== "forward" && st.replyDraft && st.message?.id === message.id ? { ...st.replyDraft, kind: "reply" } : null;
    composer.open({ mode, message, saved });
  }

  async function undoSend(item) {
    try {
      await api.post(`/api/mail/outbox/${encodeURIComponent(item.id)}/cancel`);
    } catch (error) {
      toast(error.message);
      loadOutbox();
      return;
    }
    await api.del(`/api/mail/outbox/${encodeURIComponent(item.id)}`).catch(() => {});
    if (item.attachments?.length) toast("Not sent. Attach the files again before you send.");
    else toast("Not sent.");
    await loadOutbox();
    reopen(item);
  }

  function reopen(item) {
    composer.open({
      mode: item.replyToId ? "reply" : "new",
      accountId: item.accountId,
      fields: { to: item.to ?? [], cc: item.cc ?? [], bcc: item.bcc ?? [], subject: item.subject ?? "", text: item.body ?? "" },
      saved: item.replyToId ? { messageId: item.replyToId } : null,
    });
  }

  async function retry(item) {
    try {
      await api.post("/api/mail/send", {
        accountId: item.accountId, to: item.to ?? [], cc: item.cc ?? [], bcc: item.bcc ?? [],
        subject: item.subject ?? "", body: item.body ?? "", html: item.html ?? "", replyToId: item.replyToId ?? null, delaySeconds: 0,
      });
      await api.del(`/api/mail/outbox/${encodeURIComponent(item.id)}`).catch(() => {});
      toast("Sending again.");
    } catch (error) {
      toast(error.message);
    }
    loadOutbox();
  }

  async function dismiss(item) {
    try {
      await api.del(`/api/mail/outbox/${encodeURIComponent(item.id)}`);
    } catch (error) {
      toast(error.message);
    }
    loadOutbox();
  }

  /* -- choosing what to show -- */

  const isDrafts = () => st.box.kind === "special" && st.box.id === "drafts";
  const sameBox = (a, b) => JSON.stringify(a) === JSON.stringify(b);

  function pickBox(box) {
    if (sameBox(box, st.box)) return;
    st.box = box;
    st.unreadOnly = false;
    st.listError = "";
    if (st.openId) location.hash = mailHash("");
    if (isDrafts()) {
      st.listLoading = !st.drafts.length;
      renderList();
      loadDrafts();
    } else {
      loadList();
    }
    renderFolders();
  }

  function pickAccount(id) {
    if (id === st.accountId) return;
    st.accountId = id;
    writeStored(id);
    if (st.box.kind === "folder" && id && st.box.accountId !== id) st.box = { kind: "special", id: "inbox" };
    if (st.openId) location.hash = mailHash("");
    renderFolders();
    loadList();
    loadDrafts();
  }

  function boxLabel() {
    if (st.box.kind === "folder") {
      const account = accountOf(st.box.accountId);
      return foldersOf(account).find((f) => f.name === st.box.folder)?.label ?? st.box.folder;
    }
    return SPECIAL.find((s) => s.id === st.box.id)?.label ?? "Inbox";
  }

  /* -- rendering: folders -- */

  /** The cached count first, since it moves the moment a message is read.
   *  The server's own figure stands in for folders nothing was fetched from;
   *  a folder on screen with no cached count has nothing unread. */
  const unreadIn = (account, folder) => {
    const cached = st.unread[account.id]?.[folder];
    if (cached !== undefined) return cached;
    if (st.unread[account.id] && !st.listLoading && targets().some((t) => t.account.id === account.id && t.folder === folder)) return 0;
    return account.unread?.[folder] ?? 0;
  };

  /* -- the folder tree -- */

  const openFolders = readOpen();

  const nodeKey = (account, node) => `${account.id}:${node.key}`;

  /** Open when opened before, or when the box on screen is inside it. */
  function isOpen(key, children) {
    if (openFolders.has(key)) return true;
    const inside = (nodes) => nodes.some((n) => (n.folder && st.box.kind === "folder" && st.box.folder === n.folder.name) || inside(n.children));
    return st.box.kind === "folder" && inside(children);
  }

  function toggleOpen(key) {
    if (openFolders.has(key)) openFolders.delete(key);
    else openFolders.add(key);
    writeOpen(openFolders);
    renderFolders();
  }

  /** Unread mail in folded subfolders, shown on the folded row. */
  function hiddenUnread(account, nodes) {
    return nodes.reduce((n, node) => n + (node.folder ? unreadIn(account, node.folder.name) : 0) + hiddenUnread(account, node.children), 0);
  }

  function treeRows(account, nodes, depth) {
    return nodes.map((node) => {
      const key = nodeKey(account, node);
      const open = node.children.length > 0 && isOpen(key, node.children);
      const folder = node.folder;
      const own = folder ? unreadIn(account, folder.name) : 0;
      const row = boxRow({
        box: folder ? { kind: "folder", accountId: account.id, folder: folder.name } : null,
        iconName: "folder",
        label: node.name,
        title: folder && folder.label !== node.name ? folder.label : null,
        count: own + (node.children.length && !open ? hiddenUnread(account, node.children) : 0),
        onDelete: folder ? () => deleteFolder(account, folder) : null,
        depth,
        twisty: node.children.length ? { open, onToggle: () => toggleOpen(key) } : null,
      });
      return open ? [row, treeRows(account, node.children, depth + 1)] : row;
    });
  }

  /** One row of the folder pane. `twisty` folds the row's subfolders:
   *  { open, onToggle }. A row with no `box` only folds. Every row keeps
   *  the twisty's space so icons line up at each depth. */
  function boxRow({ box, iconName, label, count, title, onDelete, depth = 0, twisty = null }) {
    const active = box ? sameBox(box, st.box) : false;
    const fold = twisty ? h("button", {
      class: "mail-twisty", type: "button", "aria-expanded": String(twisty.open),
      "aria-label": `${twisty.open ? "Hide" : "Show"} folders in ${label}`, title: twisty.open ? "Hide subfolders" : "Show subfolders",
      onclick: twisty.onToggle,
    }, micon(twisty.open ? "down" : "chevron", { size: 12 })) : h("span", { class: "mail-twisty", "aria-hidden": "true" });
    return h("div", { class: `mail-box-row${active ? " on" : ""}`, style: depth ? `--depth: ${depth}` : null },
      fold,
      h("button", {
        class: "mail-box", type: "button", "aria-current": active ? "page" : null, title: title || null,
        dataset: box ? { box: box.kind === "special" ? box.id : `${box.accountId}:${box.folder}` } : null,
        onclick: box ? () => pickBox(box) : twisty?.onToggle,
      }, micon(iconName), h("span", { class: "mail-box-name", text: label }), count ? h("span", { class: "n", text: count.toLocaleString("en-US") }) : null),
      onDelete ? h("button", { class: "icon-btn mail-box-del", type: "button", "aria-label": `Delete folder ${label}`, title: `Delete folder ${label}`, onclick: onDelete }, micon("trash", { size: 14 })) : null);
  }

  function accountSwitcher() {
    if (st.accounts.length < 2) {
      const only = st.accounts[0];
      return h("div", { class: "mail-acct-one", title: only?.name || "", text: only?.address || only?.name || "" });
    }
    const current = accountOf(st.accountId);
    const menu = h("div", { class: "menu mail-acct-menu", role: "menu", hidden: true });
    const item = (id, name, address) => h("button", {
      class: "menu-item", type: "button", role: "menuitemradio", "aria-checked": String(id === st.accountId), "aria-selected": String(id === st.accountId),
      onclick: () => { menu.hidden = true; pickAccount(id); },
    }, h("span", { class: "mail-acct-item" }, h("span", { text: name }), address ? h("span", { class: "faint small", text: address }) : null));
    mount(menu, item("", "All accounts", ""), st.accounts.map((a) => item(a.id, a.name || a.address, a.address && a.address !== a.name ? a.address : "")),
      h("div", { class: "menu-group" }, h("a", { class: "menu-item", href: "#/settings/mail", role: "menuitem" }, micon("plus", { size: 14 }), "Add an account")));
    const button = h("button", {
      class: "mail-acct", type: "button", "aria-haspopup": "menu", "aria-label": "Mail account",
      onclick: (event) => { event.stopPropagation(); menu.hidden = !menu.hidden; },
    }, h("span", { class: "mail-acct-text" },
      h("span", { class: "mail-acct-name", text: current ? current.name || current.address : "All accounts" }),
      h("span", { class: "mail-acct-addr", text: current ? current.address || "" : `${st.accounts.length} accounts` })),
    micon("down", { size: 14 }));
    return h("div", { class: "menu-wrap mail-acct-wrap" }, button, menu);
  }

  function syncText() {
    if (st.syncing) return "Syncing...";
    const stamps = shown().map((a) => a.lastSyncAt).filter(Boolean);
    return stamps.length ? `Synced ${ago(Math.max(...stamps))}` : "Not synced yet";
  }

  function syncFoot() {
    const list = shown();
    const problems = list.filter((a) => a.lastError);
    if (!problems.length) return null;
    return h("div", { class: "mail-foot" },
      problems.map((a) => h("span", { class: "mail-foot-error", title: a.lastError, text: list.length > 1 ? `${a.name}: ${a.lastError}` : a.lastError })));
  }

  function renderFolders() {
    if (!st.accounts.length) {
      mount(foldersPane);
      return;
    }
    const list = shown();
    const canWrite = st.accounts.some((a) => a.canSend);
    const specials = SPECIAL.filter((s) => s.id === "inbox" || s.id === "starred" || s.id === "drafts" || list.some((a) => roleFolder(a, s.id)));
    const counts = {
      inbox: list.reduce((n, a) => n + unreadIn(a, "INBOX"), 0),
      drafts: st.drafts.length,
    };
    // One account shown: subfolders of Inbox, Sent and the like sit under
    // those boxes, as in Outlook. Several: under each account's own copy.
    const single = list.length === 1 ? list[0] : null;
    const trees = new Map(list.map((account) => [account.id, folderTree(account, account === single ? specialPaths(account) : {})]));
    const groups = list.map((account) => {
      const { roots } = trees.get(account.id);
      const head = h("div", { class: "mail-group-head" },
        h("h6", { text: list.length > 1 ? account.name || account.address : "Folders" }),
        h("button", { class: "icon-btn", type: "button", "aria-label": `New folder in ${account.name}`, title: "New folder", onclick: () => addFolder(account) }, micon("plus", { size: 14 })));
      return h("div", { class: "mail-group" }, head, treeRows(account, roots, 0));
    });
    mount(foldersPane,
      h("button", {
        class: "btn primary mail-write", type: "button", disabled: !canWrite || null,
        title: canWrite ? "Write a new message" : "No account here can send yet. Add an outgoing server in Settings, Mail.",
        onclick: () => write("new"),
      }, micon("pen"), "Write"),
      accountSwitcher(),
      h("nav", { class: "mail-boxes", "aria-label": "Mailboxes" }, specials.map((s) => {
        const children = single ? trees.get(single.id).under[s.id] ?? [] : [];
        const key = `${single?.id}:${s.id}`;
        const open = children.length > 0 && isOpen(key, children);
        const row = boxRow({
          box: { kind: "special", id: s.id }, iconName: s.icon, label: s.label,
          count: (counts[s.id] ?? 0) + (children.length && !open ? hiddenUnread(single, children) : 0),
          twisty: children.length ? { open, onToggle: () => toggleOpen(key) } : null,
        });
        return open ? [row, treeRows(single, children, 1)] : row;
      })),
      groups,
      syncFoot());
    renderSyncState();
  }

  function renderSyncState() {
    const any = st.accounts.length > 0;
    syncBtn.hidden = !any;
    syncedLine.hidden = !any;
    syncBtn.disabled = st.syncing;
    syncBtn.classList.toggle("busy", st.syncing);
    syncBtn.setAttribute("aria-label", st.syncing ? "Syncing" : "Sync");
    syncedLine.textContent = any ? syncText() : "";
  }

  /* -- rendering: list -- */

  function visibleRows() {
    return st.unreadOnly ? st.rows.filter((m) => !m.seen) : st.rows;
  }

  function messageRow(message) {
    const on = message.id === st.openId;
    const account = st.accounts.length > 1 && !st.accountId ? accountOf(message.accountId) : null;
    return h("div", { class: `mail-item${message.seen ? "" : " unread"}${on ? " on" : ""}`, role: "listitem", dataset: { id: message.id } },
      h("button", {
        class: "mail-open", type: "button", "aria-current": on ? "true" : null,
        title: account ? `${account.name}` : null,
        onclick: () => { location.hash = mailHash(message.id); },
      },
      h("span", { class: "mail-dot", "aria-label": message.seen ? null : "Unread", role: message.seen ? null : "img" }),
      h("span", { class: "mail-from", text: senderName(message) }),
      h("span", { class: "mail-time", text: listTime(message.dateAt) }),
      h("span", { class: "mail-subj" }, h("span", { class: "mail-subj-text", text: message.subject || "(no subject)" }),
        message.attachments?.length ? h("span", { class: "mail-clip", title: message.attachments.map((a) => a.name).join(", ") }, micon("clip", { size: 13, label: "Has attachments" })) : null),
      h("span", { class: "mail-prev", text: previewText(message.snippet) })),
      h("button", {
        class: `mail-star${message.flagged ? " on" : ""}`, type: "button", "aria-pressed": String(Boolean(message.flagged)),
        "aria-label": message.flagged ? "Remove star" : "Star", title: message.flagged ? "Remove star" : "Star",
        onclick: () => setFlags(message, { flagged: !message.flagged }),
      }, micon("star", { size: 14 })));
  }

  function draftRow(item) {
    const to = item.to?.length ? item.to : item.kind === "reply" ? [item.message?.from?.address].filter(Boolean) : [];
    const subject = item.subject || (item.kind === "reply" ? `Re: ${item.message?.subject || ""}` : "") || "(no subject)";
    return h("div", { class: "mail-item draft", role: "listitem", dataset: { id: item.id } },
      h("button", { class: "mail-open", type: "button", onclick: () => openDraft(item) },
        h("span", { class: "mail-dot", "aria-hidden": "true" }),
        h("span", { class: "mail-from", text: to.length ? `To ${to.join(", ")}` : "No recipients" }),
        h("span", { class: "mail-time", text: listTime(item.updatedAt) }),
        h("span", { class: "mail-subj" }, h("span", { class: "mail-subj-text", text: subject })),
        h("span", { class: "mail-prev", text: previewText(item.body) || (item.kind === "reply" ? "Reply" : "New message") })),
      h("button", { class: "mail-star", type: "button", "aria-label": "Delete draft", title: "Delete draft", onclick: () => deleteDraft(item) }, micon("trash", { size: 14 })));
  }

  function emptyText() {
    if (st.query) return "Nothing matches.";
    if (st.unreadOnly) return "No unread mail.";
    if (st.box.kind === "special") {
      if (st.box.id === "starred") return "No starred mail.";
      if (st.box.id === "inbox") return "Your inbox is empty.";
    }
    return "No messages here.";
  }

  function renderList() {
    listTitle.textContent = boxLabel();
    const drafts = isDrafts();
    unreadBtn.hidden = drafts;
    unreadBtn.setAttribute("aria-pressed", String(st.unreadOnly));
    search.disabled = drafts;
    const scroll = items.scrollTop;
    if (drafts) {
      listCount.textContent = st.drafts.length ? String(st.drafts.length) : "";
      if (st.listError) mount(items, h("div", { class: "pad" }, errorLine(st.listError)));
      else if (st.listLoading && !st.drafts.length) mount(items, h("p", { class: "mail-note", text: "Loading..." }));
      else mount(items, st.drafts.length ? st.drafts.map(draftRow) : h("p", { class: "mail-note", text: "No drafts." }));
      items.scrollTop = scroll;
      return;
    }
    const rows = visibleRows();
    const unread = st.box.kind === "folder"
      ? unreadIn(accountOf(st.box.accountId) ?? { id: "" }, st.box.folder)
      : st.box.id === "inbox" ? shown().reduce((n, a) => n + unreadIn(a, "INBOX"), 0) : 0;
    listCount.textContent = unread ? `${unread.toLocaleString("en-US")} unread` : "";
    if (st.listError) {
      mount(items, h("div", { class: "pad" }, errorLine(st.listError), h("button", { class: "btn sm", type: "button", text: "Try again", onclick: () => loadList() })));
    } else if (st.listLoading && !rows.length) {
      mount(items, h("p", { class: "mail-note", text: "Loading..." }));
    } else if (!rows.length && !st.more) {
      const never = !st.query && targets().length && targets().every((t) => !t.account.lastSyncAt);
      mount(items, never
        ? h("div", { class: "mail-note" }, h("p", { text: st.syncing ? "Fetching your mail..." : "Not synced yet." }),
          st.syncing ? null : h("button", { class: "btn sm", type: "button", text: "Sync now", onclick: syncNow }))
        : h("p", { class: "mail-note", text: targets().length ? emptyText() : "This account has no such folder." }));
    } else {
      mount(items, rows.map(messageRow), st.more
        ? h("div", { class: "mail-more" }, h("button", { class: "btn sm ghost", type: "button", text: st.loadingOlder ? "Loading..." : "Load older", onclick: loadMore }))
        : null);
    }
    items.scrollTop = scroll;
  }

  /* -- rendering: reader -- */

  async function openMessage(id) {
    st.openId = id;
    st.message = null;
    st.html = null;
    st.loadRemote = false;
    st.replyDraft = null;
    st.readerError = "";
    st.attText = {};
    renderReader();
    renderList();
    let payload;
    try {
      payload = await api.get(`/api/mail/messages/${encodeURIComponent(id)}`);
    } catch (error) {
      if (st.openId !== id) return;
      st.readerError = error.message;
      renderReader();
      return;
    }
    if (st.openId !== id || disposed) return;
    st.message = payload.message;
    st.html = payload.render === "text" ? null : payload.html ?? null;
    st.render = payload.render || pref("mailRender", "always");
    // Only "always" makes opening the message the consent to load its images.
    st.loadRemote = st.render === "always";
    st.replyDraft = payload.draft ?? null;
    renderReader();
    if (pref("mailMarkRead", true) !== false && st.message && !st.message.seen) setFlags(st.message, { seen: true });
  }

  function closeReader() {
    st.openId = "";
    st.message = null;
    st.html = null;
    st.readerError = "";
    renderReader();
    renderList();
  }

  function moveMenu(message) {
    const account = accountOf(message.accountId);
    const menu = h("div", { class: "menu right", role: "menu", hidden: true });
    const options = foldersOf(account).filter((f) => f.selectable !== false && f.name !== message.folder);
    mount(menu, h("div", { class: "menu-label", text: "Move to" }), options.length
      ? options.map((f) => h("button", { class: "menu-item", type: "button", role: "menuitem", onclick: () => { menu.hidden = true; moveTo(message, f.name, f.label); } },
        micon("folder", { size: 14 }), h("span", { text: f.label })))
      : h("div", { class: "menu-note", text: "No other folders." }));
    const button = h("button", {
      class: "icon-btn", type: "button", "aria-label": "Move to folder", title: "Move to folder", "aria-haspopup": "menu",
      onclick: (event) => { event.stopPropagation(); const open = menu.hidden; closeMenus(); menu.hidden = !open; },
    }, micon("move"));
    return h("div", { class: "menu-wrap" }, button, menu);
  }

  function attachmentList(message) {
    const files = message.attachments ?? [];
    if (!files.length) return null;
    const base = `/api/mail/messages/${encodeURIComponent(message.id)}/attachments`;
    return h("div", { class: "mail-atts", "aria-label": "Attachments" }, files.map((file, index) => {
      const ext = (String(file.name || "").split(".").pop() || "").slice(0, 4).toUpperCase();
      const read = st.attText[index];
      return h("div", { class: "mail-att-wrap" },
        h("div", { class: "mail-att", dataset: { index: String(index) } },
          h("span", { class: "fileicon mail-fileicon", "aria-hidden": "true", text: ext && ext !== String(file.name).toUpperCase() ? ext : "FILE" }),
          h("div", { class: "mail-att-meta" },
            h("div", { class: "mail-att-name", text: file.name || "Attachment" }),
            h("div", { class: "faint small", text: size(file.bytes ?? file.size) || " " })),
          h("div", { class: "mail-att-acts" },
            h("a", { class: "btn sm ghost", href: `${base}/${index}`, download: file.name || "attachment", title: "Download" }, micon("download", { size: 14 }), "Download"),
            h("button", { class: "btn sm ghost", type: "button", text: "Save to Vault", title: "Keep a copy in the Vault, under Mail", onclick: async (event) => {
              const button = event.currentTarget;
              button.disabled = true;
              try {
                const kept = await api.post(`${base}/${index}/keep`, {});
                toast(`Saved to the Vault: ${kept.path || file.name}`);
              } catch (error) {
                toast(error.message);
              } finally {
                button.disabled = false;
              }
            } }),
            h("button", { class: "btn sm ghost", type: "button", "aria-expanded": String(Boolean(read)), text: read ? "Hide text" : "Open text", onclick: async () => {
              if (st.attText[index]) {
                delete st.attText[index];
                renderReader();
                return;
              }
              st.attText[index] = { loading: true };
              renderReader();
              try {
                st.attText[index] = await api.get(`${base}/${index}/text`);
              } catch (error) {
                st.attText[index] = { error: error.message };
              }
              if (st.message?.id === message.id) renderReader();
            } }))),
        read ? h("div", { class: "mail-att-text" },
          read.loading ? h("p", { class: "faint", text: "Reading..." })
            : read.error ? errorLine(read.error)
              : read.text ? h("pre", { class: "md-code plain", text: read.text })
                : h("p", { class: "faint", text: read.note || "No text to show." })) : null);
    }));
  }

  function messageBody(message) {
    if (st.html) {
      const out = [];
      if (st.render === "blocked") {
        const bar = remoteBar(st.html, { loaded: st.loadRemote, onLoad: () => { st.loadRemote = true; renderReader(); } });
        if (bar) out.push(bar);
      }
      out.push(h("div", { class: "mail-body html" }, renderMailHtml(st.html, { messageId: message.id, loadRemote: st.loadRemote })));
      return out;
    }
    return [h("div", { class: "mail-body text", text: message.body ?? "" })];
  }

  function closeMenus() {
    for (const m of el.querySelectorAll(".menu")) m.hidden = true;
  }

  function renderReader() {
    if (!st.openId) {
      mount(readerPane, emptyBox(st.accounts.length ? "Pick a message to read." : ""));
      return;
    }
    if (st.readerError) {
      mount(readerPane, h("div", { class: "mail-rbody" }, errorLine(st.readerError),
        h("p", null, h("a", { class: "btn sm", href: "#/mail", text: "Back to the list" }))));
      return;
    }
    const message = st.message;
    if (!message) {
      mount(readerPane, h("div", { class: "mail-rbody" }, h("p", { class: "faint", text: "Loading..." })));
      return;
    }
    const account = accountOf(message.accountId);
    const canSend = Boolean(account?.canSend);
    const noSend = canSend ? null : "This account cannot send yet. Add an outgoing server in Settings, Mail.";
    const many = (message.to?.length ?? 0) + (message.cc?.length ?? 0) > 1;
    const archiveFolder = roleFolder(account, "archive");
    const from = message.from ?? {};
    const name = from.name || from.address || "Unknown sender";

    // To and Cc keep to one line until opened.
    const heads = (msg, field) => {
      const key = `${msg.id}:${field}`;
      return foldLine({
        names: msg[field], open: st.openHeads.has(key), label: field === "to" ? "in To" : "in Cc",
        onToggle: (next) => { if (next) st.openHeads.add(key); else st.openHeads.delete(key); renderReader(); },
      });
    };

    mount(readerPane,
      h("div", { class: "mail-rtools", role: "toolbar", "aria-label": "Message actions" },
        // Shown only in narrow windows, where the open message takes the list's place.
        h("a", { class: "icon-btn mail-back", href: mailHash(""), title: "Back to the list", "aria-label": "Back to the list" }, micon("back")),
        h("button", { class: "btn sm", type: "button", disabled: !canSend || null, title: noSend, onclick: () => write("reply", message) }, micon("reply", { size: 14 }), "Reply"),
        many ? h("button", { class: "btn sm ghost", type: "button", disabled: !canSend || null, title: noSend, onclick: () => write("replyAll", message) }, micon("replyAll", { size: 14 }), "Reply all") : null,
        h("button", { class: "btn sm ghost", type: "button", disabled: !canSend || null, title: noSend, onclick: () => write("forward", message) }, micon("forward", { size: 14 }), "Forward"),
        h("span", { class: "sp" }),
        h("button", {
          class: `icon-btn mail-tool-star${message.flagged ? " on" : ""}`, type: "button", "aria-pressed": String(Boolean(message.flagged)),
          "aria-label": message.flagged ? "Remove star" : "Star", title: message.flagged ? "Remove star" : "Star",
          onclick: () => setFlags(message, { flagged: !message.flagged }),
        }, micon("star")),
        h("button", {
          class: "icon-btn", type: "button", "aria-label": message.seen ? "Mark unread" : "Mark read", title: message.seen ? "Mark unread" : "Mark read",
          onclick: () => setFlags(message, { seen: !message.seen }),
        }, micon("unread")),
        archiveFolder && archiveFolder !== message.folder
          ? h("button", { class: "icon-btn", type: "button", "aria-label": "Archive", title: "Archive", onclick: () => archive(message) }, micon("box")) : null,
        moveMenu(message),
        h("button", { class: "icon-btn", type: "button", "aria-label": "Delete", title: "Delete", onclick: () => remove(message) }, micon("trash"))),
      h("article", { class: "mail-rbody fade" },
        h("h1", { class: "mail-rsubject", text: message.subject || "(no subject)" }),
        h("div", { class: "mail-who" },
          h("span", { class: "mail-av", "aria-hidden": "true", text: initials(name) }),
          h("div", { class: "mail-who-text" },
            h("div", { class: "mail-who-from" }, h("span", { class: "mail-who-name", text: name }),
              from.name && from.address ? h("span", { class: "faint", text: ` <${from.address}>` }) : null),
            h("dl", { class: "mail-heads" },
              h("dt", { text: "To" }), h("dd", null, message.to?.length ? heads(message, "to") : "No one listed"),
              message.cc?.length ? [h("dt", { text: "Cc" }), h("dd", null, heads(message, "cc"))] : null,
              h("dt", { text: "Date" }), h("dd", { text: fullTime(message.dateAt) }),
              st.accounts.length > 1 ? [h("dt", { text: "Account" }), h("dd", { text: account?.name || "" })] : null))),
        st.replyDraft && (st.replyDraft.body || "").trim()
          ? h("div", { class: "mail-draftnote" }, h("span", { text: "You have a draft reply." }),
            h("button", { class: "btn sm", type: "button", disabled: !canSend || null, text: "Open draft", onclick: () => write("reply", message) }))
          : null,
        messageBody(message),
        attachmentList(message)));
  }

  /* -- rendering: outbox -- */

  function renderOutbox() {
    const live = st.outbox.filter((m) => m.status === "sending" || m.status === "queued");
    const failed = st.outbox.filter((m) => m.status === "failed");
    outboxBar.hidden = !live.length && !failed.length;
    const who = (m) => {
      const all = [...(m.to ?? []), ...(m.cc ?? []), ...(m.bcc ?? [])];
      return all.length ? `${all[0]}${all.length > 1 ? ` and ${all.length - 1} more` : ""}` : "no one";
    };
    mount(outboxBar,
      live.map((m) => {
        const seconds = Math.max(0, Math.round(((m.sendAt ?? 0) - Date.now()) / 1000));
        const when = m.status === "sending" ? "Sending..."
          : m.scheduled ? `Sends ${fullTime(m.sendAt)}`
            : seconds > 60 ? `Sends in ${Math.ceil(seconds / 60)} min` : seconds > 0 ? `Sends in ${seconds} s` : "Sending...";
        return h("div", { class: "mail-out-row", dataset: { id: m.id, status: m.status } },
          micon("send", { size: 14 }),
          h("span", { class: "mail-out-what", text: `${m.subject || "(no subject)"} to ${who(m)}` }),
          h("span", { class: "sp" }),
          h("span", { class: "mail-out-when", text: when }),
          m.status === "queued" ? h("button", { class: "btn sm", type: "button", text: m.scheduled ? "Cancel" : "Undo", onclick: () => undoSend(m) }) : null);
      }),
      failed.map((m) => h("div", { class: "mail-out-row failed", dataset: { id: m.id, status: m.status } },
        h("span", { class: "mail-out-mark", "aria-hidden": "true", text: "!" }),
        h("span", { class: "mail-out-what" }, h("b", { text: `Not sent: ${m.subject || "(no subject)"}` }), h("span", { class: "mail-out-why", text: m.error || "No reason given." })),
        h("span", { class: "sp" }),
        m.attachments?.length ? null : h("button", { class: "btn sm", type: "button", text: "Retry", onclick: () => retry(m) }),
        h("button", { class: "btn sm ghost", type: "button", text: "Edit", onclick: async () => { await dismiss(m); reopen(m); if (m.attachments?.length) toast("Attach the files again before you send."); } }),
        h("button", { class: "icon-btn", type: "button", "aria-label": "Dismiss", title: "Dismiss", onclick: () => dismiss(m) }, micon("close", { size: 14 })))));
  }

  /* -- the page as a whole -- */

  function renderPage() {
    renderSyncState();
    if (st.error && !st.accounts.length) {
      mount(pageBox, emptyBox(st.error, h("button", { class: "btn sm", type: "button", text: "Try again", onclick: start })));
      return;
    }
    if (!st.loaded) {
      mount(pageBox, h("p", { class: "mail-note", text: "Loading..." }));
      return;
    }
    if (!st.accounts.length) {
      mount(pageBox, emptyBox("No mail account yet.", h("a", { class: "btn primary", href: "#/settings/mail", text: "Add an account" })));
      return;
    }
    if (!pageBox.contains(grid)) mount(pageBox, outboxBar, grid);
    renderFolders();
    renderList();
    renderReader();
    renderOutbox();
    renderSyncState();
  }

  /* -- wiring -- */

  unreadBtn.addEventListener("click", () => {
    st.unreadOnly = !st.unreadOnly;
    renderList();
  });
  syncBtn.addEventListener("click", syncNow);

  let searchTimer = null;
  search.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      const q = search.value.trim();
      if (q === st.query) return;
      st.query = q;
      loadList();
    }, 250);
  });
  search.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && search.value) {
      search.value = "";
      clearTimeout(searchTimer);
      st.query = "";
      loadList();
    }
  });

  items.addEventListener("scroll", () => {
    if (st.more && items.scrollTop + items.clientHeight >= items.scrollHeight - 240) loadMore();
  });

  const onDocClick = (event) => {
    if (!event.target.closest?.(".menu-wrap")) closeMenus();
  };
  document.addEventListener("click", onDocClick);

  let liveTimer = null;
  const offLive = store.on("live:mail", () => {
    clearTimeout(liveTimer);
    liveTimer = setTimeout(async () => {
      if (disposed) return;
      const before = st.accounts.length;
      await loadAccounts();
      if (before !== st.accounts.length || !st.accounts.length) {
        renderPage();
        if (!before && st.accounts.length) loadList();
      } else {
        await loadList({ refresh: true });
      }
      loadDrafts();
      loadOutbox();
    }, 300);
  });

  // The "Synced 5 min ago" line moves on by itself.
  const clock = setInterval(renderSyncState, 30_000);

  let disposed = false;

  async function start() {
    st.loaded = false;
    renderPage();
    await loadAccounts();
    if (disposed) return;
    renderPage();
    if (!st.accounts.length) return;
    loadOutbox();
    loadDrafts();
    await loadList();
    if (st.openId && !disposed) openMessage(st.openId);
  }

  renderPage();
  start();

  return {
    el,
    update: (next) => {
      const id = next.sub || "";
      if (id === st.openId && (st.message || !id)) return;
      if (id) openMessage(id);
      else closeReader();
    },
    dispose: () => {
      disposed = true;
      document.removeEventListener("click", onDocClick);
      offLive();
      clearTimeout(liveTimer);
      clearTimeout(searchTimer);
      clearTimeout(outboxTimer);
      clearInterval(clock);
      if (composer.isOpen()) composer.close();
      composer.dispose();
    },
  };
}
