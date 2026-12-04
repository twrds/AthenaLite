/**
 * What other apps share to Project Athena, in the phone app (docs/PLAN-mobile.md, stage 6).
 *
 * The app keeps a share on the phone (mobile/src-tauri/src/share.rs) until a choice here:
 *
 * - Start a new chat: the files go to a new chat's box as attachments, with the shared text
 *   as the message. Nothing is sent until the person sends it.
 * - Add to a chat: the same, in one of the recent chats.
 * - Save in the Vault: the files go to a folder picked here, the text as a note.
 *
 * Closing the sheet puts the share aside, and the app removes it. In a browser nothing here runs.
 */

import { api } from "../api.js";
import { bytes, h } from "../dom.js";
import { icon } from "../icons.js";
import * as native from "../native.js";
import * as store from "../store.js";
import { toast } from "../ui.js";
import { openSheet } from "./sheet.js";

let showing = false;
let watching = false;

function row(ic, title, { sub = "", onclick = null, end = null } = {}) {
  return h("button", { class: "p-row", type: "button", onclick },
    h("span", { class: "p-ic" }, icon(ic, { size: 18 })),
    h("span", { class: "p-tx" }, h("span", { class: "p-t", text: title }), sub ? h("span", { class: "p-s", text: sub }) : null),
    end ?? icon("chevron", { size: 16 }));
}

/** "2 photos", "a file and a link", for the sheet's first line. */
export function summary(shared) {
  const files = shared.files ?? [];
  const images = files.filter((f) => String(f.type).startsWith("image/")).length;
  const others = files.length - images;
  const parts = [];
  if (images) parts.push(images === 1 ? "a photo" : `${images} photos`);
  if (others) parts.push(others === 1 ? "a file" : `${others} files`);
  if (shared.text?.trim()) parts.push(/^https?:\/\/\S+$/.test(shared.text.trim()) ? "a link" : "some text");
  if (!parts.length) return "Nothing";
  const last = parts.pop();
  const line = parts.length ? `${parts.join(", ")} and ${last}` : last;
  return line[0].toUpperCase() + line.slice(1);
}

/** A shared file, read from the app (it serves the phone's copy to this page). */
async function readFile(item) {
  const response = await fetch(item.url, { credentials: "same-origin" });
  if (!response.ok) throw new Error(`${item.name} is no longer on this phone. Share it again.`);
  const blob = response.blob ? await response.blob() : new Blob([await response.text()]);
  return new File([blob], item.name, { type: item.type || blob.type || "application/octet-stream" });
}

/** The shared text as a note for the Vault. */
export function noteFor(text, at = new Date()) {
  const pad = (n) => String(n).padStart(2, "0");
  const name = `Shared ${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())} ${pad(at.getHours())}.${pad(at.getMinutes())}.md`;
  return new File([`${text.trim()}\n`], name, { type: "text/markdown" });
}

function preview(shared) {
  const items = (shared.files ?? []).map((f) => String(f.type).startsWith("image/")
    ? h("figure", { class: "p-share-pic" }, h("img", { src: f.url, alt: f.name }))
    : h("div", { class: "p-share-file" }, icon("file", { size: 18 }),
      h("span", { class: "p-tx" }, h("span", { class: "p-t", text: f.name }), h("span", { class: "p-s", text: bytes(f.size ?? 0) }))));
  const text = shared.text?.trim();
  return h("div", { class: "p-share-items" },
    items.length ? h("div", { class: "p-share-files" }, items) : null,
    text ? h("blockquote", { class: "p-share-text", text: text.length > 400 ? `${text.slice(0, 400)}...` : text }) : null);
}

/**
 * The sheet for one share. `go(hash)` opens a page (tests pass their own).
 * Returns the sheet.
 */
export function shareSheet(shared, { go = navigate, onDone = null } = {}) {
  let handled = false;
  let sheet = null;
  const status = h("p", { class: "p-share-status", role: "status" });
  const body = h("div", { class: "p-share" });

  const finish = () => {
    if (!handled) {
      handled = true;
      native.finishShare(shared.id);
    }
  };

  async function work(label, fn) {
    for (const b of body.querySelectorAll("button")) b.disabled = true;
    status.textContent = label;
    try {
      await fn();
      finish();
      sheet.close();
    } catch (error) {
      status.textContent = "";
      for (const b of body.querySelectorAll("button")) b.disabled = false;
      toast(error?.message ?? "That did not work. Try again.");
    }
  }

  async function toChat(chatId) {
    const files = shared.files ?? [];
    await work(files.length ? `Adding ${files.length === 1 ? "the file" : `${files.length} files`}...` : "Opening the chat...", async () => {
      const attachments = [];
      for (const item of files) {
        const { attachment } = await api.upload("/api/chat/upload", await readFile(item));
        attachments.push(attachment);
      }
      store.state.pendingShare = { chat: chatId, attachments, text: shared.text?.trim() ?? "" };
      go(chatId ? `#/chat/${encodeURIComponent(chatId)}` : "#/chat");
    });
  }

  async function toVault(folder, name) {
    await work("Saving...", async () => {
      const query = `/api/vault/upload?folder=${encodeURIComponent(folder)}`;
      for (const item of shared.files ?? []) await api.upload(query, await readFile(item));
      if (shared.text?.trim()) await api.upload(query, noteFor(shared.text));
      toast(folder ? `Saved in ${name}.` : "Saved in the Vault.");
    });
  }

  function back() {
    return h("button", { class: "p-row p-back", type: "button", onclick: main }, icon("back", { size: 18 }), h("span", { class: "p-t", text: "Back" }));
  }

  function main() {
    body.replaceChildren(
      h("p", { class: "p-share-what", text: summary(shared) }),
      preview(shared),
      h("div", { class: "p-grp" },
        row("compose", "Start a new chat", { onclick: () => toChat(null) }),
        row("chat", "Add to a chat", { sub: "One of your recent chats", onclick: pickChat }),
        row("folder", "Save in the Vault", { sub: "Pick a folder", onclick: pickFolder })),
      status);
  }

  function pickChat() {
    const chats = [...(store.state.chats ?? [])].filter((c) => !c.app)
      .sort((a, b) => (b.updatedAt ?? 0) - (a.updatedAt ?? 0)).slice(0, 20);
    body.replaceChildren(
      back(),
      chats.length
        ? h("div", { class: "p-grp" }, chats.map((c) => row("chat", c.title || "New chat", { onclick: () => toChat(c.id), end: null })))
        : h("p", { class: "p-s", text: "No chats yet. Start a new chat instead." }),
      status);
  }

  async function pickFolder() {
    let folders = [];
    try {
      folders = ((await api.get("/api/vault/tree")).entries ?? []).filter((e) => e.kind === "dir" && !e.name.startsWith("."));
    } catch (error) {
      toast(error.message);
      return;
    }
    body.replaceChildren(
      back(),
      h("div", { class: "p-grp" },
        row("folder", "Vault", { sub: "The top of the Vault", onclick: () => toVault("", "the Vault"), end: null }),
        folders.map((f) => row("folder", f.name, { onclick: () => toVault(f.path, f.name), end: null }))),
      status);
  }

  main();
  sheet = openSheet({
    title: "Share to Project Athena", body, tall: false, label: "Share to Project Athena",
    onClose: () => {
      finish();
      showing = false;
      onDone?.();
    },
  });
  return sheet;
}

function navigate(hash) {
  if (location.hash === hash) window.dispatchEvent(new HashChangeEvent("hashchange"));
  else location.hash = hash;
}

/** Look for a share and show it, one at a time. */
export async function check() {
  if (showing || !native.inApp()) return null;
  showing = true;
  const shared = await native.pendingShare();
  if (!shared || (!shared.files?.length && !shared.text?.trim())) {
    showing = false;
    return null;
  }
  return shareSheet(shared);
}

/** In the app: look now, when the app says something was shared, and when the app comes back. */
export function watch() {
  if (watching || !native.inApp()) return;
  watching = true;
  check();
  window.addEventListener("athena:share", () => check());
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) check();
  });
}
