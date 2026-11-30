/**
 * The chat box: the note editor (static/js/editor/) with chat keys, so lists,
 * tables and code blocks look formatted while the message is written. What
 * it sends is the same markdown the model reads and the chat shows.
 *
 * Keys: Enter sends. Shift+Enter is the editor's Enter: the next item in a
 * list (an empty item ends it), a new line in a code block, a new paragraph
 * otherwise. `- `, `1. `, `> ` and three backticks start a list, a quote or a
 * code block as in Notes; Tab and Shift+Tab move a list item in and out. An
 * @ at the start of a word opens the mention palette instead of typing it.
 *
 * Pasting: a table (from Excel, Numbers, Sheets or a web page, or
 * tab-separated text) becomes a table, and code becomes a code block with its
 * language guessed. Code over LONG_CODE_LINES lines, or a table over
 * LONG_TABLE_ROWS rows, becomes an attachment instead (`onLongPaste`), and a
 * pasted file or picture is attached as a file (`onFiles`).
 *
 * The box behaves enough like a textarea for the mention palette: `value`,
 * `selectionStart`, `selectionEnd`, `setSelectionRange()` and `focus()`.
 * Positions are the editor's own; they are only kept and given back.
 */

import { createNoteEditor } from "./editor/note.js";
import { parseMarkdown } from "./editor/markdown.js";
import { schema } from "./editor/schema.js";
import { h } from "./dom.js";
import { Slice, TextSelection, baseKeymap, chainCommands, splitListItem } from "../vendor/prosemirror/prosemirror.js";

export const LONG_CODE_LINES = 150;
export const LONG_TABLE_ROWS = 50;

/* ---------- What a paste is ---------- */

const CODE_HINTS = [
  [/^\s*(import|from)\s+\w+/m, "python"],
  [/^\s*def\s+\w+\(.*\):/m, "python"],
  [/^\s*(const|let|var|function|export|import)\s/m, "js"],
  [/=>|console\.log|document\./, "js"],
  [/^\s*(#include|int\s+main\s*\()/m, "c"],
  [/^\s*(fn\s+\w+|let\s+mut|impl\s|use\s+\w+::)/m, "rust"],
  [/^\s*(package\s+main|func\s+\w+\()/m, "go"],
  [/^\s*(public|private)\s+(static\s+)?(class|void|int|String)\b/m, "java"],
  [/^\s*(SELECT|INSERT|UPDATE|DELETE|CREATE TABLE)\b/im, "sql"],
  [/^\s*<\/?[a-z][^>]*>/m, "html"],
  [/^\s*[.#][\w-]+\s*\{[^}]*\}/m, "css"],
  [/^\s*\{\s*"[^"]+"\s*:/m, "json"],
  [/^\s*(\$ |sudo |cd |ls |git |npm |pip |curl |brew )/m, "bash"],
];
const EXTENSIONS = { python: "py", js: "js", c: "c", rust: "rs", go: "go", java: "java", sql: "sql", html: "html", css: "css", json: "json", bash: "sh" };

/** Does this pasted text read as code rather than prose? */
export function looksLikeCode(text) {
  const value = String(text || "");
  const lines = value.split("\n");
  if (lines.length < 2 || /^\s*```/.test(value)) return false;
  let score = 0;
  if (lines.filter((l) => /^(\s{2,}|\t)/.test(l)).length >= Math.max(2, lines.length / 3)) score += 2;
  if ((value.match(/[{}();=<>[\]]/g) || []).length / Math.max(1, value.length) > 0.02) score += 2;
  if (lines.filter((l) => /[;{}:]\s*$/.test(l)).length >= 2) score += 2;
  if (CODE_HINTS.some(([re]) => re.test(value))) score += 2;
  // Prose has long lines of words and few symbols.
  if (lines.filter((l) => l.trim().split(/\s+/).length > 12 && !/[{};=<>]/.test(l)).length > lines.length / 2) score -= 3;
  return score >= 4;
}

export function guessLanguage(text) {
  return (CODE_HINTS.find(([re]) => re.test(text)) ?? [null, ""])[1];
}

/** Rows of cells from a pasted HTML table, or from tab-separated text. Null when it is not a table. */
export function tableRows(html, text) {
  if (html && /<table/i.test(html)) {
    const doc = new DOMParser().parseFromString(html, "text/html");
    const rows = [...doc.querySelectorAll("tr")]
      .map((tr) => [...tr.querySelectorAll("th, td")].map((cell) => cell.textContent.replace(/\s+/g, " ").trim()))
      .filter((row) => row.length);
    return rows.length >= 2 ? rows : null;
  }
  const lines = String(text || "").replace(/\n+$/, "").split(/\r?\n/);
  if (lines.length < 2 || !lines.every((l) => l.includes("\t"))) return null;
  const rows = lines.map((l) => l.split("\t").map((c) => c.trim()));
  return rows.every((r) => r.length === rows[0].length) ? rows : null;
}

export function markdownTable(rows) {
  const width = Math.max(...rows.map((r) => r.length));
  const cell = (c) => String(c ?? "").replace(/\|/g, "\\|");
  const line = (r) => `| ${Array.from({ length: width }, (_, i) => cell(r[i])).join(" | ")} |`;
  return [line(rows[0]), `| ${Array(width).fill("---").join(" | ")} |`, ...rows.slice(1).map(line)].join("\n");
}

function csv(rows) {
  return rows.map((r) => r.map((c) => (/[",\n]/.test(c) ? `"${c.replace(/"/g, '""')}"` : c)).join(",")).join("\n") + "\n";
}

/**
 * What a paste becomes: {kind: "long", name, text, note}, {kind: "markdown",
 * markdown}, or null for the editor's own paste.
 */
export function pasted(html, text) {
  const rows = tableRows(html, text);
  if (rows) {
    if (rows.length - 1 > LONG_TABLE_ROWS) return { kind: "long", name: "Pasted table.csv", text: csv(rows), note: `${rows.length - 1} rows` };
    return { kind: "markdown", markdown: markdownTable(rows) };
  }
  if (looksLikeCode(text)) {
    const body = text.replace(/\s+$/, "");
    const lines = body.split("\n").length;
    const lang = guessLanguage(body);
    if (lines > LONG_CODE_LINES) return { kind: "long", name: `Pasted code.${EXTENSIONS[lang] || "txt"}`, text: `${body}\n`, note: `${lines} lines` };
    return { kind: "markdown", markdown: `\`\`\`${lang}\n${body}\n\`\`\`` };
  }
  return null;
}

/* ---------- The box ---------- */

export function composerBox({
  label = "Message", placeholder = "", rows = 1, onEnter = () => {}, onChange = () => {}, onAt = () => {},
  onFiles = () => {}, onLongPaste = () => {},
} = {}) {
  const host = h("div", { class: `composer-box${rows > 1 ? " tall" : ""}` });
  const editor = createNoteEditor({ host, label, placeholder, onChange: () => onChange() });
  const { view } = editor;
  const newLine = chainCommands(splitListItem(schema.nodes.list_item, { checked: null }), baseKeymap.Enter);
  const inCode = () => view.state.selection.$from.parent.type === schema.nodes.code_block;

  /** The text of the current paragraph before the caret: an @ opens the palette only at the start of a word. */
  function atWordStart() {
    const { $from } = view.state.selection;
    const before = $from.parent.textBetween(0, $from.parentOffset, "\n", " ");
    return !inCode() && (!before || /\s$/.test(before));
  }

  host.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (event.key === "Enter" && !event.altKey && !event.metaKey && !event.ctrlKey) {
      event.preventDefault();
      event.stopImmediatePropagation();
      if (event.shiftKey) newLine(view.state, view.dispatch);
      else onEnter();
      return;
    }
    if (event.key === "@" && !event.ctrlKey && !event.metaKey && atWordStart()) {
      event.preventDefault();
      event.stopImmediatePropagation();
      onAt();
    }
  }, true);

  view.setProps({
    // An @ that arrives without its own key press (an on-screen keyboard, dictation).
    handleTextInput(_view, _from, _to, text) {
      if (text !== "@" || !atWordStart()) return false;
      onAt();
      return true;
    },
    // A dropped file is attached by the chat (it listens on the whole composer), not put in the text.
    handleDrop(_view, event) {
      return Boolean(event.dataTransfer?.files?.length);
    },
    handlePaste(_view, event) {
      const data = event.clipboardData;
      const files = [...(data?.files ?? [])];
      if (files.length) {
        onFiles(files);
        return true;
      }
      if (inCode()) return false;
      const what = pasted(data?.getData("text/html") || "", data?.getData("text/plain") || "");
      if (!what) return false;
      if (what.kind === "long") {
        onLongPaste(what);
        return true;
      }
      const doc = parseMarkdown(what.markdown);
      view.dispatch(view.state.tr.replaceSelection(new Slice(doc.content, 0, 0)).scrollIntoView());
      return true;
    },
  });

  const box = {
    el: host,
    get value() {
      return editor.getMarkdown().replace(/\s+$/, "");
    },
    set value(markdown) {
      const doc = parseMarkdown(String(markdown ?? ""));
      const tr = view.state.tr.replaceWith(0, view.state.doc.content.size, doc.content);
      view.dispatch(tr.setSelection(TextSelection.atEnd(tr.doc)));
    },
    isEmpty() {
      const doc = view.state.doc;
      return doc.childCount === 1 && doc.firstChild.type === schema.nodes.paragraph && !doc.firstChild.textContent.trim();
    },
    focus() {
      view.focus();
    },
    get selectionStart() {
      return view.state.selection.from;
    },
    get selectionEnd() {
      return view.state.selection.to;
    },
    setSelectionRange(from, to = from) {
      const size = view.state.doc.content.size;
      try {
        view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, Math.min(from, size), Math.min(to, size))));
      } catch {
        view.dispatch(view.state.tr.setSelection(TextSelection.atEnd(view.state.doc)));
      }
    },
    atWordStart,
    view,
    destroy: () => editor.destroy(),
  };
  // For tests, as the Notes body keeps its editor.
  host.composerBox = box;
  return box;
}
