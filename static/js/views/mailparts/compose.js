/**
 * The compose window: To, Cc and Bcc as address chips, a subject, a body
 * editor with a small format bar, attachments, Send, Save draft and Discard.
 *
 * The card is built once per message and changes by mutating itself, so a
 * repaint of the page underneath never takes the caret or a half-typed line.
 *
 * The body is a `contenteditable`. Nothing is ever parsed into it: a quoted
 * reply is built with `h()`, a paste goes in as plain text, and the HTML it
 * sends is read out of the editor (the server cleans it again). Pasted or
 * dropped files become attachments.
 */

import { api } from "../../api.js";
import { h, mount } from "../../dom.js";
import { errorLine, toast } from "../../ui.js";
import { micon } from "./icons.js";
import { bareAddress, fullTime, looksLikeAddress, senderName, size, splitAddresses, textOf } from "./util.js";

const AUTOSAVE_MS = 1500;
const MAX_ATTACH_BYTES = 25 * 1024 * 1024;

const reSubject = (s) => (/^re:/i.test(s || "") ? s : `Re: ${s || ""}`.trim());
const fwdSubject = (s) => (/^fwd?:/i.test(s || "") ? s : `Fwd: ${s || ""}`.trim());

/** Lines of text as editor blocks. */
function lineBlocks(text) {
  const lines = String(text ?? "").replace(/\r\n/g, "\n").split("\n");
  return lines.map((line) => (line ? h("div", null, line) : h("div", null, h("br"))));
}

/**
 * The fields a reply, reply all or forward starts with.
 * `me` is the sending account's address.
 */
export function startFields(mode, message, me = "") {
  const mine = bareAddress(me);
  const from = message?.from?.address || "";
  const notMe = (a) => a && bareAddress(a) !== mine;
  if (mode === "reply" || mode === "replyAll") {
    // A reply to your own sent message goes to whoever it went to.
    const fromMe = mine && bareAddress(from) === mine;
    let to = fromMe ? [...(message?.to ?? [])] : [from].filter(Boolean);
    let cc = [];
    if (mode === "replyAll") {
      const seen = new Set(to.map(bareAddress));
      const rest = [...(message?.to ?? []), ...(message?.cc ?? [])].filter((a) => notMe(a) && !seen.has(bareAddress(a)) && seen.add(bareAddress(a)));
      cc = rest;
    }
    to = to.filter(Boolean);
    return { to, cc, subject: reSubject(message?.subject) };
  }
  if (mode === "forward") return { to: [], cc: [], subject: fwdSubject(message?.subject) };
  return { to: [], cc: [], subject: "" };
}

/** The quoted original under a reply or forward, as elements. */
export function quoteBlock(mode, message) {
  if (!message || (mode !== "reply" && mode !== "replyAll" && mode !== "forward")) return null;
  const body = String(message.body ?? "");
  if (mode === "forward") {
    const from = message.from?.name ? `${message.from.name} <${message.from.address}>` : message.from?.address || "";
    return h("div", { "data-mail-quote": "forward" },
      h("div", null, h("br")),
      h("div", null, "---------- Forwarded message ----------"),
      h("div", null, `From: ${from}`),
      h("div", null, `Date: ${fullTime(message.dateAt)}`),
      h("div", null, `Subject: ${message.subject || "(no subject)"}`),
      message.to?.length ? h("div", null, `To: ${message.to.join(", ")}`) : null,
      h("div", null, h("br")),
      lineBlocks(body));
  }
  return h("div", { "data-mail-quote": "reply" },
    h("div", null, h("br")),
    h("div", null, `On ${fullTime(message.dateAt)}, ${senderName(message)} wrote:`),
    h("blockquote", null, lineBlocks(body)));
}

/**
 * @param {object} deps
 * @param {() => object[]} deps.accounts  the mail accounts
 * @param {(name: string, fallback: any) => any} deps.pref
 * @param {(result: object) => void} deps.onSent
 * @param {() => void} deps.onDrafts  drafts changed
 */
export function createComposer({ accounts, pref, onSent, onDrafts }) {
  const host = h("div", { class: "mail-compose-host" });
  let draft = null;
  let card = null;
  let editor = null;
  let savedRange = null;
  let saveTimer = null;
  let saving = null;
  let busy = false;

  const sendable = () => accounts().filter((a) => a.canSend);
  const accountOf = (id) => accounts().find((a) => a.id === id) ?? null;

  /* -- selection helpers for the format bar -- */

  function remember() {
    const sel = window.getSelection?.();
    if (!sel || !sel.rangeCount || !editor) return;
    const range = sel.getRangeAt(0);
    if (editor.contains(range.commonAncestorContainer)) savedRange = range.cloneRange();
  }

  function restore() {
    if (!editor) return;
    editor.focus();
    const sel = window.getSelection?.();
    if (!sel || !savedRange) return;
    sel.removeAllRanges();
    sel.addRange(savedRange);
  }

  function exec(command, value = null) {
    restore();
    try {
      document.execCommand(command, false, value);
    } catch {
      /* a browser may refuse; the text is still there */
    }
    remember();
    changed();
  }

  function insertNodes(...nodes) {
    restore();
    const sel = window.getSelection?.();
    const frag = document.createDocumentFragment();
    for (const n of nodes) frag.append(n);
    const last = frag.lastChild;
    if (sel && sel.rangeCount && editor.contains(sel.anchorNode)) {
      const range = sel.getRangeAt(0);
      range.deleteContents();
      range.insertNode(frag);
      if (last) {
        const after = document.createRange();
        after.setStartAfter(last);
        after.collapse(true);
        sel.removeAllRanges();
        sel.addRange(after);
      }
    } else {
      editor.prepend(frag);
    }
    remember();
    changed();
  }

  function caretElement() {
    const sel = window.getSelection?.();
    const node = sel && sel.rangeCount ? sel.getRangeAt(0).commonAncestorContainer : savedRange?.commonAncestorContainer;
    if (!node) return null;
    const el = node.nodeType === 1 ? node : node.parentElement;
    return el && editor?.contains(el) ? el : null;
  }

  /** Quote as a real toggle: there is no execCommand that removes one. */
  function toggleQuote() {
    restore();
    const inside = caretElement()?.closest("blockquote");
    if (!inside || !editor.contains(inside)) {
      exec("formatBlock", "blockquote");
      return;
    }
    const parent = inside.parentNode;
    while (inside.firstChild) parent.insertBefore(inside.firstChild, inside);
    parent.removeChild(inside);
    remember();
    changed();
  }

  function insertLink() {
    remember();
    const sel = window.getSelection?.();
    const chosen = sel && !sel.isCollapsed && editor.contains(sel.anchorNode) ? String(sel) : "";
    const typed = window.prompt("Link address", "https://");
    if (!typed || !typed.replace(/^\s*https?:\/\/\s*$/i, "").trim()) return;
    const href = /^[a-z]+:/i.test(typed.trim()) ? typed.trim() : `https://${typed.trim()}`;
    if (!/^(https?:|mailto:)/i.test(href)) {
      toast("Links can start with http, https or mailto.");
      return;
    }
    if (chosen) exec("createLink", href);
    else insertNodes(h("a", { href }, typed.trim()));
  }

  /* -- fields -- */

  function addressField(label, key) {
    const chips = h("span", { class: "mail-chips" });
    const input = h("input", { class: "mail-addr-input", type: "text", "aria-label": label, autocomplete: "off", spellcheck: "false" });
    const redraw = () => {
      mount(chips, draft[key].map((address) => h("span", {
        class: `chip mail-addr${looksLikeAddress(address) ? "" : " bad"}`,
        title: looksLikeAddress(address) ? address : "This does not look like an email address",
      }, h("span", { text: address }),
      h("button", { type: "button", "aria-label": `Remove ${address}`, onclick: () => {
        draft[key] = draft[key].filter((a) => a !== address);
        redraw();
        changed();
      } }, micon("close", { size: 12 })))));
    };
    const commit = () => {
      const parts = splitAddresses(input.value);
      if (!parts.length) return;
      for (const part of parts) if (!draft[key].includes(part)) draft[key].push(part);
      input.value = "";
      redraw();
      changed();
    };
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === "," || event.key === ";") {
        event.preventDefault();
        commit();
      } else if (event.key === "Backspace" && !input.value && draft[key].length) {
        draft[key].pop();
        redraw();
        changed();
      }
    });
    input.addEventListener("blur", commit);
    input.addEventListener("paste", () => setTimeout(commit, 0));
    redraw();
    const row = h("div", { class: "mail-crow", dataset: { field: key } },
      h("span", { class: "mail-clabel", text: label }),
      h("div", { class: "mail-cfield", onclick: (e) => { if (e.target === e.currentTarget || e.target === chips) input.focus(); } }, chips, input));
    row.commit = commit;
    return row;
  }

  function fromField() {
    const list = sendable();
    if (list.length < 2) return null;
    const select = h("select", { class: "mail-cfrom", "aria-label": "From" },
      list.map((a) => h("option", { value: a.id, selected: a.id === draft.accountId ? true : null, text: a.address ? `${a.name} <${a.address}>` : a.name })));
    select.value = draft.accountId;
    select.addEventListener("change", () => {
      draft.accountId = select.value;
      changed();
    });
    return h("div", { class: "mail-crow" }, h("span", { class: "mail-clabel", text: "From" }), select);
  }

  function formatBar() {
    const tool = (iconOrText, label, run, extra = "") => h("button", {
      class: `mail-tool${extra}`, type: "button", title: label, "aria-label": label,
      onmousedown: (event) => { event.preventDefault(); run(); },
      // Keyboard users press, they do not mousedown.
      onclick: (event) => { if (event.detail === 0) run(); },
    }, typeof iconOrText === "string" && iconOrText.length <= 2 ? h("span", { class: "mail-tool-t", text: iconOrText }) : micon(iconOrText, { size: 15 }));
    return h("div", { class: "mail-format", role: "toolbar", "aria-label": "Formatting" },
      tool("B", "Bold", () => exec("bold"), " t-b"),
      tool("I", "Italic", () => exec("italic"), " t-i"),
      tool("U", "Underline", () => exec("underline"), " t-u"),
      tool("S", "Strikethrough", () => exec("strikeThrough"), " t-s"),
      h("span", { class: "mail-tool-sep", "aria-hidden": "true" }),
      tool("list", "Bulleted list", () => exec("insertUnorderedList")),
      tool("numbered", "Numbered list", () => exec("insertOrderedList")),
      tool("quote", "Quote", toggleQuote),
      tool("link", "Link", insertLink),
      h("span", { class: "sp" }),
      tool("eraser", "Clear formatting", () => exec("removeFormat")));
  }

  /* -- attachments -- */

  async function attach(files) {
    if (!draft) return;
    const mine = draft;
    for (const file of files) {
      const pending = { id: `up-${Math.random().toString(36).slice(2)}`, name: file.name || "file", size: file.size || 0, uploading: true };
      mine.attachments.push(pending);
      paintFiles();
      try {
        const { upload } = await api.upload("/api/mail/uploads", file);
        Object.assign(pending, upload, { uploading: false });
      } catch (error) {
        mine.attachments = mine.attachments.filter((a) => a !== pending);
        toast(error.message);
      }
      if (draft === mine) paintFiles();
    }
  }

  function paintFiles() {
    const box = card?.querySelector(".mail-cfiles");
    if (!box || !draft) return;
    const total = draft.attachments.reduce((n, a) => n + (a.size || 0), 0);
    mount(box,
      draft.attachments.map((file) => h("span", { class: `chip mail-cfile${file.uploading ? " busy" : ""}` },
        micon("clip", { size: 12 }),
        h("span", { class: "mail-cfile-name", text: file.name }),
        h("span", { class: "faint", text: file.uploading ? "Uploading..." : size(file.size) }),
        file.uploading ? null : h("button", { type: "button", "aria-label": `Remove ${file.name}`, onclick: async () => {
          draft.attachments = draft.attachments.filter((a) => a !== file);
          paintFiles();
          api.del(`/api/mail/uploads/${encodeURIComponent(file.id)}`).catch(() => {});
        } }, micon("close", { size: 12 })))),
      total > MAX_ATTACH_BYTES ? h("span", { class: "mail-cquota", text: `${size(total)} attached. Most servers take up to ${size(MAX_ATTACH_BYTES)}.` }) : null);
    box.hidden = !draft.attachments.length;
  }

  /* -- state -- */

  function bodyText() {
    return editor ? textOf(editor) : "";
  }

  /** What a reply draft keeps: your words, not the quote under them. */
  function ownText() {
    return editor ? textOf(editor, { skip: "[data-mail-quote]" }) : "";
  }

  function commitFields() {
    for (const row of card?.querySelectorAll(".mail-crow") ?? []) row.commit?.();
  }

  const isReply = () => draft && (draft.mode === "reply" || draft.mode === "replyAll") && draft.replyToId;

  function written() {
    if (!draft) return false;
    return Boolean(draft.subject.trim() && draft.subject !== draft.startSubject) || Boolean(ownText().trim()) || draft.attachments.length > 0
      || draft.to.length + draft.cc.length + draft.bcc.length > draft.startCount;
  }

  function setStatus(text) {
    const line = card?.querySelector(".mail-cstatus");
    if (line) line.textContent = text;
  }

  function changed() {
    if (!draft) return;
    draft.dirty = true;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => saveDraft({ quiet: true }), AUTOSAVE_MS);
  }

  /** Save as a draft: a reply under its message, anything else as a new email. */
  async function saveDraft({ quiet = false } = {}) {
    clearTimeout(saveTimer);
    const mine = draft;
    if (!mine) return;
    commitFields();
    if (quiet && !written()) return;
    if (saving) await saving.catch(() => {});
    if (draft !== mine) return;
    let request;
    if (isReply()) {
      request = api.put(`/api/mail/messages/${encodeURIComponent(mine.replyToId)}/draft`, { body: ownText(), to: mine.to, cc: mine.cc, subject: mine.subject });
    } else {
      const body = { accountId: mine.accountId, to: mine.to, cc: mine.cc, subject: mine.subject, body: bodyText() };
      request = mine.newDraftId ? api.put(`/api/mail/new-drafts/${encodeURIComponent(mine.newDraftId)}`, body) : api.post("/api/mail/new-drafts", body);
    }
    saving = request;
    try {
      const result = await request;
      if (!isReply() && result?.draft?.id) mine.newDraftId = result.draft.id;
      if (isReply()) mine.replyDraftSaved = true;
      mine.dirty = false;
      if (draft === mine) setStatus("Draft saved");
      if (!quiet) toast("Draft saved.");
      onDrafts?.();
    } catch (error) {
      if (!quiet) toast(error.message);
      else if (draft === mine) setStatus("Not saved");
    } finally {
      saving = null;
    }
  }

  async function forgetDraft(d) {
    try {
      if (d.newDraftId) await api.del(`/api/mail/new-drafts/${encodeURIComponent(d.newDraftId)}`);
      else if (d.replyDraftSaved && d.replyToId) await api.del(`/api/mail/messages/${encodeURIComponent(d.replyToId)}/draft`);
    } catch {
      /* a draft that is already gone is the outcome asked for */
    }
    onDrafts?.();
  }

  function showError(message) {
    const slot = card?.querySelector(".mail-cerror");
    if (slot) mount(slot, message ? errorLine(message) : null);
  }

  async function send() {
    if (!draft || busy) return;
    commitFields();
    const d = draft;
    const everyone = [...d.to, ...d.cc, ...d.bcc];
    if (!everyone.length) {
      showError("Add at least one recipient.");
      return;
    }
    const bad = everyone.find((a) => !looksLikeAddress(a));
    if (bad) {
      showError(`${bad} does not look like an email address.`);
      return;
    }
    if (d.attachments.some((a) => a.uploading)) {
      showError("Wait for the files to finish uploading.");
      return;
    }
    if (pref("mailSendMode", "undo") === "confirm" && !window.confirm(`Send this message to ${everyone.join(", ")}?`)) return;
    clearTimeout(saveTimer);
    if (saving) await saving.catch(() => {});
    busy = true;
    showError("");
    paintSend();
    try {
      const result = await api.post("/api/mail/send", {
        accountId: d.accountId,
        to: d.to, cc: d.cc, bcc: d.bcc,
        subject: d.subject,
        body: bodyText(),
        // Read out of the editor, never written into one. The server cleans it.
        html: editor ? editor.innerHTML : "",
        attachmentIds: d.attachments.map((a) => a.id),
        replyToId: d.replyToId || null,
        newDraftId: d.newDraftId || null,
      });
      if (isReply() && d.replyDraftSaved) api.del(`/api/mail/messages/${encodeURIComponent(d.replyToId)}/draft`).catch(() => {});
      busy = false;
      teardown();
      const delay = Number(result?.delaySeconds) || 0;
      toast(delay ? `Sending in ${delay >= 60 ? `${Math.round(delay / 60)} min` : `${delay} s`}. You can still undo.` : "Sending.");
      onSent?.(result);
      onDrafts?.();
    } catch (error) {
      busy = false;
      paintSend();
      showError(error.message);
    }
  }

  function paintSend() {
    const button = card?.querySelector(".mail-csend");
    if (!button) return;
    button.disabled = busy;
    button.textContent = busy ? "Sending..." : "Send";
  }

  async function discard() {
    if (!draft) return;
    commitFields();
    if (written() && !window.confirm("Discard this message?")) return;
    const d = draft;
    clearTimeout(saveTimer);
    if (saving) await saving.catch(() => {});
    for (const file of d.attachments) if (!file.uploading) api.del(`/api/mail/uploads/${encodeURIComponent(file.id)}`).catch(() => {});
    teardown();
    if (d.newDraftId || d.replyDraftSaved) await forgetDraft(d);
  }

  function teardown() {
    clearTimeout(saveTimer);
    draft = null;
    card = null;
    editor = null;
    savedRange = null;
    mount(host);
  }

  /** Close without asking: saves what was written as a draft first. */
  async function close() {
    if (!draft) return;
    commitFields();
    if (written() && draft.dirty) await saveDraft({ quiet: true });
    teardown();
  }

  function applyShape() {
    if (!card || !draft) return;
    card.classList.toggle("min", draft.minimised);
    card.classList.toggle("big", draft.expanded);
    const [minBtn, bigBtn] = card.querySelectorAll(".mail-chead .icon-btn");
    minBtn?.setAttribute("aria-label", draft.minimised ? "Open" : "Minimize");
    minBtn?.setAttribute("title", draft.minimised ? "Open" : "Minimize");
    bigBtn?.setAttribute("aria-label", draft.expanded ? "Smaller" : "Larger");
    bigBtn?.setAttribute("title", draft.expanded ? "Smaller" : "Larger");
    if (bigBtn) mount(bigBtn, micon(draft.expanded ? "shrink" : "grow", { size: 14 }));
    const title = card.querySelector(".mail-ctitle");
    if (title) title.textContent = draft.subject.trim() || draft.title;
  }

  function build() {
    const d = draft;
    const subject = h("input", { class: "mail-csubject", type: "text", "aria-label": "Subject", placeholder: "Subject" });
    subject.value = d.subject;
    subject.addEventListener("input", () => {
      d.subject = subject.value;
      applyShape();
      changed();
    });

    editor = h("div", {
      class: "mail-editor", contenteditable: "true", role: "textbox", "aria-multiline": "true", "aria-label": "Message", spellcheck: "true",
    });
    editor.append(...lineBlocks(d.startText));
    const quote = quoteBlock(d.mode, d.message);
    if (quote) editor.append(quote);
    for (const type of ["keyup", "mouseup"]) editor.addEventListener(type, remember);
    editor.addEventListener("blur", remember);
    editor.addEventListener("input", changed);
    editor.addEventListener("paste", (event) => {
      const data = event.clipboardData;
      if (!data) return;
      const files = [...(data.files ?? [])];
      if (files.length) {
        event.preventDefault();
        attach(files);
        return;
      }
      // Plain text only: the clipboard's markup is whatever page it came from.
      const text = data.getData("text/plain");
      event.preventDefault();
      if (!text) return;
      let done = false;
      try {
        done = document.execCommand("insertText", false, text);
      } catch {
        done = false;
      }
      if (!done) insertNodes(document.createTextNode(text));
      changed();
    });

    const picker = h("input", { type: "file", multiple: true, class: "sr-only", tabindex: "-1", "aria-hidden": "true" });
    picker.addEventListener("change", () => {
      attach([...(picker.files ?? [])]);
      picker.value = "";
    });

    const toRow = addressField("To", "to");
    const ccRow = addressField("Cc", "cc");
    const bccRow = addressField("Bcc", "bcc");
    ccRow.hidden = !d.showCc;
    bccRow.hidden = !d.showCc;
    const ccToggle = d.showCc ? null : h("button", { class: "mail-cmore", type: "button", text: "Cc Bcc", onclick: (event) => {
      d.showCc = true;
      ccRow.hidden = false;
      bccRow.hidden = false;
      event.currentTarget.remove();
      ccRow.querySelector("input").focus();
    } });
    if (ccToggle) toRow.append(ccToggle);

    card = h("section", { class: "mail-compose", role: "dialog", "aria-label": d.title },
      h("header", { class: "mail-chead", onclick: (event) => {
        if (event.target.closest("button")) return;
        d.minimised = !d.minimised;
        applyShape();
      } },
      h("span", { class: "mail-ctitle", text: d.subject.trim() || d.title }),
      h("span", { class: "sp" }),
      h("button", { class: "icon-btn", type: "button", "aria-label": "Minimize", title: "Minimize", onclick: () => { d.minimised = !d.minimised; applyShape(); } }, micon("minus", { size: 14 })),
      h("button", { class: "icon-btn", type: "button", "aria-label": "Larger", title: "Larger", onclick: () => { d.expanded = !d.expanded; d.minimised = false; applyShape(); } }, micon("grow", { size: 14 })),
      h("button", { class: "icon-btn", type: "button", "aria-label": "Close", title: "Close and keep the draft", onclick: close }, micon("close", { size: 14 }))),
      h("div", { class: "mail-cinner" },
        fromField(), toRow, ccRow, bccRow,
        h("div", { class: "mail-crow" }, subject),
        formatBar(),
        editor,
        h("div", { class: "mail-cfiles", hidden: true }),
        h("div", { class: "mail-cerror" }),
        h("footer", { class: "mail-cfoot" },
          h("button", { class: "btn primary mail-csend", type: "button", text: "Send", onclick: send }),
          h("button", { class: "btn ghost", type: "button", text: "Save draft", onclick: () => saveDraft() }),
          h("button", { class: "icon-btn", type: "button", "aria-label": "Attach files", title: "Attach files", onclick: () => picker.click() }, micon("clip")),
          picker,
          h("span", { class: "sp" }),
          h("span", { class: "mail-cstatus faint", "aria-live": "polite" }),
          h("button", { class: "icon-btn", type: "button", "aria-label": "Discard", title: "Discard", onclick: discard }, micon("trash")))));
    card.addEventListener("dragover", (event) => { if (event.dataTransfer?.types?.includes?.("Files")) { event.preventDefault(); card.classList.add("drop"); } });
    card.addEventListener("dragleave", () => card.classList.remove("drop"));
    card.addEventListener("drop", (event) => {
      card.classList.remove("drop");
      const files = [...(event.dataTransfer?.files ?? [])];
      if (!files.length) return;
      event.preventDefault();
      attach(files);
    });
    card.addEventListener("keydown", (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
        event.preventDefault();
        send();
      } else if (event.key === "Escape") {
        event.preventDefault();
        close();
      }
    });
    mount(host, card);
    applyShape();
    paintFiles();
    setTimeout(() => {
      if (!card) return;
      if (d.to.length) {
        editor.focus();
        const sel = window.getSelection?.();
        if (sel) {
          const range = document.createRange();
          range.setStart(editor, 0);
          range.collapse(true);
          sel.removeAllRanges();
          sel.addRange(range);
          savedRange = range.cloneRange();
        }
      } else {
        toRow.querySelector("input").focus();
      }
    }, 0);
  }

  /**
   * Open the window.
   * mode: "new" | "reply" | "replyAll" | "forward"
   * message: the full message for a reply or forward
   * saved: a draft to carry on (a new-email draft, or a reply draft)
   * fields: {to, cc, bcc, subject, text} to start from (an unsent message)
   */
  async function open({ mode = "new", accountId = "", message = null, saved = null, fields = null } = {}) {
    if (draft) {
      if (!window.confirm("Close the message you are writing? It is kept as a draft.")) return false;
      await close();
    }
    const list = sendable();
    const account = accountOf(accountId || message?.accountId || saved?.accountId) ?? null;
    const sender = account?.canSend ? account : list[0];
    if (!sender) {
      toast("No account here can send. Add an outgoing server in Settings, Mail.");
      return false;
    }
    const start = startFields(mode, message, sender.address);
    const isReplyDraft = saved && saved.kind === "reply";
    const to = [...(fields?.to ?? (saved?.to?.length ? saved.to : start.to))];
    const cc = [...(fields?.cc ?? (saved?.cc?.length ? saved.cc : start.cc))];
    const bcc = [...(fields?.bcc ?? [])];
    const subject = fields?.subject ?? (saved?.subject || start.subject);
    draft = {
      mode,
      title: mode === "forward" ? "Forward" : mode === "new" ? "New message" : "Reply",
      accountId: sender.id,
      message,
      to, cc, bcc,
      subject,
      startSubject: subject,
      startCount: to.length + cc.length + bcc.length,
      startText: fields?.text ?? saved?.body ?? "",
      attachments: [],
      replyToId: mode === "reply" || mode === "replyAll" ? message?.id ?? saved?.messageId ?? null : null,
      newDraftId: saved && !isReplyDraft ? saved.id : null,
      replyDraftSaved: Boolean(isReplyDraft),
      showCc: cc.length + bcc.length > 0,
      minimised: false,
      expanded: false,
      dirty: false,
    };
    build();
    return true;
  }

  return {
    el: host,
    open,
    close,
    isOpen: () => Boolean(draft),
    /** For the page: which message a reply being written belongs to. */
    replyingTo: () => (draft?.replyToId ?? null),
    dispose: () => clearTimeout(saveTimer),
  };
}
