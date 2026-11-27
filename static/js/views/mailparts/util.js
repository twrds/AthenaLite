/** Mail helpers with no DOM state: folders and their roles, times, text. */

import { clockTime } from "../../dom.js";

/** The special boxes, in the order the folder pane lists them. */
export const SPECIAL = [
  { id: "inbox", label: "Inbox", icon: "inbox" },
  { id: "starred", label: "Starred", icon: "star" },
  { id: "sent", label: "Sent", icon: "send" },
  { id: "drafts", label: "Drafts", icon: "file" },
  { id: "archive", label: "Archive", icon: "box" },
  { id: "trash", label: "Trash", icon: "trash" },
];

/** An account's folders as records. Old accounts may hold bare names. */
export function foldersOf(account) {
  const raw = account?.folders ?? [];
  if (!raw.length) return [{ name: "INBOX", label: "Inbox", role: "", depth: 0, selectable: true }];
  return raw.map((entry) => {
    const folder = typeof entry === "string" ? { name: entry, label: entry, role: "", depth: 0, selectable: true } : { ...entry };
    folder.label = folder.label || folder.name;
    if (folder.name.toUpperCase() === "INBOX") folder.label = "Inbox";
    return folder;
  });
}

const lastPart = (folder) => String(folder.label || folder.name).toLowerCase().split("/").pop().trim();
const starts = (folder, ...words) => words.some((w) => lastPart(folder).startsWith(w));

/** The folder that plays `role` on this account, or "" when it has none. */
export function roleFolder(account, role) {
  if (role === "inbox") return "INBOX";
  const folders = foldersOf(account).filter((f) => f.selectable !== false);
  const special = account?.special ?? {};
  const has = (name) => name && folders.some((f) => f.name === name);
  const byRole = (r) => (has(special[r]) ? special[r] : folders.find((f) => f.role === r)?.name ?? "");
  if (role === "sent") return byRole("sent") || folders.find((f) => starts(f, "sent"))?.name || "";
  if (role === "trash") return byRole("trash") || folders.find((f) => starts(f, "trash", "deleted", "bin"))?.name || "";
  if (role === "archive") return byRole("archive") || folders.find((f) => starts(f, "archive"))?.name || byRole("all") || folders.find((f) => starts(f, "all mail"))?.name || "";
  if (role === "drafts") return byRole("drafts") || folders.find((f) => starts(f, "draft"))?.name || "";
  if (role === "flagged") return byRole("flagged") || folders.find((f) => starts(f, "starred", "flagged"))?.name || "";
  return "";
}

/** The folders after the special ones: selectable, not playing a role
 *  the special boxes already show. The server's Drafts folder stays here
 *  under its own name, since the Drafts box lists drafts written here. */
export function otherFolders(account) {
  const taken = new Set(["INBOX", ...["sent", "trash", "archive", "flagged"].map((r) => roleFolder(account, r))].filter(Boolean));
  const drafts = roleFolder(account, "drafts");
  return foldersOf(account)
    .filter((f) => f.selectable !== false && !taken.has(f.name) && f.name.toUpperCase() !== "INBOX")
    .map((f) => (f.name === drafts ? { ...f, label: `${f.label} on server` } : f));
}

/** A folder's path parts from its label ("Reports/Sales"), with a leading
 *  INBOX read as Inbox so IMAP and Outlook nest the same way. */
export function folderPath(folder) {
  const parts = String(folder.label || folder.name).split("/").map((p) => p.trim()).filter(Boolean);
  if (parts.length && parts[0].toUpperCase() === "INBOX") parts[0] = "Inbox";
  return parts.join("/");
}

/** The folders after the special ones as a tree: each subfolder under its
 *  parent, siblings in the server's order. A parent that is not listed itself
 *  (a special folder, or one that holds no mail) is still a node, so nothing
 *  floats loose. `tops` maps the path of a special folder to the special box
 *  that shows it; children of those go to `under[box id]` instead, so they
 *  can sit under that box. Nodes: { key, name, folder, children }, where
 *  `folder` is null for a parent that cannot be opened. */
export function folderTree(account, tops = {}) {
  const listed = foldersOf(account);
  const all = new Map(listed.map((f) => [folderPath(f), f]));
  const pathOf = new Map(listed.map((f) => [f.name, folderPath(f)]));
  const nameOf = (key, folder) => (folder ? String(folder.label).split("/").pop().trim() : "") || key.split("/").pop();
  const nodes = new Map();
  const roots = [];
  const under = {};
  const nodeFor = (key, folder) => {
    if (nodes.has(key)) {
      const known = nodes.get(key);
      if (folder && !known.folder) Object.assign(known, { folder, name: nameOf(key, folder) });
      return known;
    }
    const node = { key, name: nameOf(key, folder), folder, children: [] };
    nodes.set(key, node);
    const cut = key.lastIndexOf("/");
    if (cut < 0) {
      roots.push(node);
    } else {
      const parentKey = key.slice(0, cut);
      if (tops[parentKey]) {
        (under[tops[parentKey]] ??= []).push(node);
      } else {
        const parent = all.get(parentKey);
        nodeFor(parentKey, parent && parent.selectable !== false ? parent : null).children.push(node);
      }
    }
    return node;
  };
  for (const folder of otherFolders(account)) {
    const key = pathOf.get(folder.name) ?? folderPath(folder);
    if (key && !tops[key]) nodeFor(key, folder);
  }
  return { roots, under };
}

/** The special boxes whose folder on this account can hold subfolders,
 *  as { folder path: box id }, for `folderTree`. */
export function specialPaths(account) {
  const out = { Inbox: "inbox" };
  const all = foldersOf(account);
  for (const role of ["sent", "archive", "trash", "flagged"]) {
    const name = roleFolder(account, role);
    const folder = name && all.find((f) => f.name === name);
    if (folder) out[folderPath(folder)] = role === "flagged" ? "starred" : role;
  }
  return out;
}

/** "09:42", "Yesterday", "Tue", "Nov 21", "Nov 21, 2025". */
export function listTime(ms, now = Date.now()) {
  if (!ms) return "";
  const d = new Date(ms);
  const today = new Date(now);
  const startOf = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((startOf(today) - startOf(d)) / 86_400_000);
  if (days <= 0) return clockTime(ms);
  if (days === 1) return "Yesterday";
  if (days < 7) return d.toLocaleDateString("en-US", { weekday: "short" });
  if (d.getFullYear() === today.getFullYear()) return d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  return d.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
}

/** "Mon, Nov 23, 2026, 09:42" for the reader. */
export function fullTime(ms) {
  if (!ms) return "No date";
  const d = new Date(ms);
  return `${d.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", year: "numeric" })}, ${clockTime(ms)}`;
}

/** "just now", "5 min ago", "2 h ago", "3 days ago". */
export function ago(ms, now = Date.now()) {
  const s = Math.max(0, Math.round((now - ms) / 1000));
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86_400) return `${Math.floor(s / 3600)} h ago`;
  const d = Math.floor(s / 86_400);
  return d === 1 ? "yesterday" : `${d} days ago`;
}

/** File size as mail shows it. */
export function size(n) {
  const v = Number(n) || 0;
  if (!v) return "";
  if (v < 1024) return `${v} B`;
  if (v < 1024 * 1024) return `${Math.round(v / 1024)} KB`;
  return `${(v / (1024 * 1024)).toFixed(1)} MB`;
}

/** The sender as a name. */
export function senderName(message) {
  return message?.from?.name || message?.from?.address || "Unknown sender";
}

/** Two letters for the avatar. */
export function initials(name) {
  const words = String(name || "").replace(/[<>"]/g, "").trim().split(/[\s@._-]+/).filter(Boolean);
  if (!words.length) return "?";
  return (words.length === 1 ? words[0].slice(0, 2) : words[0][0] + words[1][0]).toUpperCase();
}

/** The preview line without the links newsletters open with. */
export function previewText(text) {
  return String(text ?? "").replace(/\(\s*https?:\/\/\S*\s*\)?/gi, " ").replace(/https?:\/\/\S+/gi, " ").replace(/\s+/g, " ").trim();
}

/** A looks-like-an-address check for chips. The server checks for real. */
export function looksLikeAddress(value) {
  return /^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$/.test(String(value).replace(/^.*<([^>]+)>\s*$/, "$1").trim());
}

/** Split typed text into addresses on commas, semicolons and new lines. */
export function splitAddresses(text) {
  return String(text || "").split(/[,;\n]/).map((s) => s.trim()).filter(Boolean);
}

/** The bare address of "Name <a@b>" or "a@b", lower-cased. */
export function bareAddress(value) {
  return String(value || "").replace(/^.*<([^>]+)>\s*$/, "$1").trim().toLowerCase();
}

const BLOCKS = new Set(["div", "p", "li", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "tr", "ul", "ol", "table"]);

/** The text of an editor, with a line for each block and <br>. Written out
 *  because jsdom has no innerText and textContent loses the lines. */
export function textOf(root, { skip = null } = {}) {
  let out = "";
  const walk = (node) => {
    for (const child of node.childNodes) {
      if (child.nodeType === 3) {
        out += child.nodeValue;
        continue;
      }
      if (child.nodeType !== 1) continue;
      if (skip && child.matches?.(skip)) continue;
      const tag = child.tagName.toLowerCase();
      if (tag === "br") {
        out += "\n";
        continue;
      }
      const block = BLOCKS.has(tag);
      if (block && out && !out.endsWith("\n")) out += "\n";
      if (tag === "li") out += "- ";
      walk(child);
      if (block && !out.endsWith("\n")) out += "\n";
    }
  };
  walk(root);
  return out.replace(/\u00a0/g, " ").replace(/\n{3,}/g, "\n\n").replace(/^(?:[ \t]*\n)+/, "").replace(/\s+$/, "");
}
