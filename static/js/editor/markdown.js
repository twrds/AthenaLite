/**
 * Markdown in and out for the note editor.
 *
 * A note on disk is the same markdown Obsidian reads, so opening a note and
 * saving it again must not rewrite it. Three things make that hold:
 *
 * - The tokenizer reads a newline inside a paragraph as a line break
 *   (`breaks`), the way Obsidian shows it, and the serializer writes it back
 *   as a plain newline. A person's lines stay their lines.
 * - Nodes and marks keep the markdown they came from (see editor/schema.js).
 * - Text is written with as little escaping as possible: a `*` between
 *   spaces, a backslash in a Windows path and `[[links]]` stay as typed. Each
 *   save checks that the light version reads back as the same note; when it
 *   does not, the fully escaped version is written instead.
 */

import { MarkdownParser, MarkdownSerializer, defaultMarkdownSerializer, markdownit } from "../../vendor/prosemirror/prosemirror.js";
import { schema } from "./schema.js";

/* ─────────────────────────────── In ─────────────────────────────── */

//: A checklist marker at the start of a list item's first paragraph.
const TASK = /^\[( |x|X)\](?:[ \t]+|$)/;

/** markdown-it does not know checklists: `- [ ] ` becomes `checked` on the item. */
function checklists(state) {
  const tokens = state.tokens;
  for (let i = 0; i < tokens.length; i += 1) {
    if (tokens[i].type !== "list_item_open") continue;
    const paragraph = tokens[i + 1];
    const inline = tokens[i + 2];
    if (paragraph?.type !== "paragraph_open" || inline?.type !== "inline") continue;
    const match = TASK.exec(inline.content);
    if (!match) continue;
    tokens[i].attrSet("checked", match[1] === " " ? "false" : "true");
    inline.content = inline.content.slice(match[0].length);
    const first = inline.children?.find((c) => c.type === "text");
    if (first) first.content = first.content.replace(TASK, "");
  }
}

function tokenizer() {
  const md = markdownit("default", { html: false, linkify: false, typographer: false, breaks: true });
  md.core.ruler.push("note_checklists", checklists);
  return md;
}

//: A list is tight when its first item's paragraph is hidden (prosemirror-markdown's own rule).
function listIsTight(tokens, i) {
  for (let j = i + 1; j < tokens.length; j += 1) {
    if (tokens[j].type !== "list_item_open") return Boolean(tokens[j].hidden);
  }
  return false;
}

const cellAlign = (tok) => /text-align:\s*(left|center|right)/.exec(tok.attrGet("style") || "")?.[1] ?? null;

export const parser = new MarkdownParser(schema, tokenizer(), {
  blockquote: { block: "blockquote" },
  paragraph: { block: "paragraph" },
  list_item: { block: "list_item", getAttrs: (tok) => ({ checked: tok.attrGet("checked") === null ? null : tok.attrGet("checked") === "true" }) },
  bullet_list: { block: "bullet_list", getAttrs: (tok, tokens, i) => ({ tight: listIsTight(tokens, i), bullet: tok.markup || "-" }) },
  ordered_list: {
    block: "ordered_list",
    getAttrs: (tok, tokens, i) => ({ order: Number(tok.attrGet("start")) || 1, tight: listIsTight(tokens, i), delim: tok.markup === ")" ? ")" : "." }),
  },
  heading: { block: "heading", getAttrs: (tok) => ({ level: Number(tok.tag.slice(1)) }) },
  code_block: { block: "code_block", noCloseToken: true },
  fence: { block: "code_block", getAttrs: (tok) => ({ params: tok.info || "", fence: tok.markup || "```" }), noCloseToken: true },
  hr: { node: "horizontal_rule", getAttrs: (tok) => ({ markup: tok.markup || "---" }) },
  hardbreak: { node: "hard_break" },
  softbreak: { node: "hard_break" },
  table: { block: "table" },
  thead: { ignore: true },
  tbody: { ignore: true },
  tr: { block: "table_row" },
  th: { block: "table_header", getAttrs: (tok) => ({ align: cellAlign(tok) }) },
  td: { block: "table_cell", getAttrs: (tok) => ({ align: cellAlign(tok) }) },
  image: {
    node: "image",
    getAttrs: (tok) => ({ src: tok.attrGet("src"), title: tok.attrGet("title") || null, alt: (tok.children ?? []).map((c) => c.content).join("") || tok.content || "" }),
  },
  em: { mark: "em", getAttrs: (tok) => ({ markup: tok.markup || "*" }) },
  strong: { mark: "strong", getAttrs: (tok) => ({ markup: tok.markup || "**" }) },
  s: { mark: "strikethrough" },
  link: { mark: "link", getAttrs: (tok) => ({ href: tok.attrGet("href"), title: tok.attrGet("title") || null }) },
  code_inline: { mark: "code", noCloseToken: true },
});

/** Markdown to a note document. markdown-it reads anything, so this does not throw. */
export function parseMarkdown(markdown) {
  return parser.parse(String(markdown ?? ""));
}

/* ─────────────────────────────── Out ─────────────────────────────── */

const WIKILINK = /!?\[\[[^\]\n]+\]\]/g;

/** What must be escaped at the start of a line so it stays text. */
function escapeLineStart(text) {
  return text
    .replace(/^([-+*])(?=\s|$)/, "\\$1")
    .replace(/^>/, "\\>")
    .replace(/^(#{1,6})(?=\s|$)/, "\\$1")
    .replace(/^(\d+)([.)])(?=\s|$)/, "$1\\$2")
    .replace(/^(`{3,}|~{3,})/, "\\$1");
}

/** The light escaping: brackets only where they could become a link or a
 *  checkbox, and nothing else inside a line. */
function lightEscape(text, lineStart) {
  let out = text;
  if (/\]\(|\]\[|\]:|^\s*\[[ xX]\]/.test(out)) out = out.replace(/[[\]]/g, "\\$&");
  return lineStart ? escapeLineStart(out) : out;
}

/** A text node, with `[[links]]` always written as typed. */
function textWriter(light) {
  return (state, node) => {
    if (state.inAutolink) {
      state.text(node.text, false);
      return;
    }
    const text = node.text;
    let last = 0;
    for (const match of text.matchAll(WIKILINK)) {
      if (match.index > last) writeEscaped(state, text.slice(last, match.index), light);
      state.text(match[0], false);
      last = match.index + match[0].length;
    }
    if (last < text.length) writeEscaped(state, text.slice(last), light);
  };
}

//: The start of a line is the start of the block, or just after a line break
//: (where the serializer's own check does not look).
function writeEscaped(state, text, light) {
  const lineStart = state.atBlockStart || state.atBlank();
  state.text(light ? lightEscape(text, lineStart) : state.esc(text, lineStart), false);
  state.atBlockStart = false;
}

function listMarker(node, index, marker) {
  const { checked } = node.child(index).attrs;
  if (checked === null) return marker;
  return `${marker}${checked ? "[x] " : "[ ] "}`;
}

function escapeCell(text) {
  return text.replace(/\|/g, "\\|").replace(/\n+/g, " ").trim();
}

function makeSerializer(light) {
  const marks = {
    ...defaultMarkdownSerializer.marks,
    em: { open: (_s, mark) => mark.attrs.markup || "*", close: (_s, mark) => mark.attrs.markup || "*", mixable: true, expelEnclosingWhitespace: true },
    strong: { open: (_s, mark) => mark.attrs.markup || "**", close: (_s, mark) => mark.attrs.markup || "**", mixable: true, expelEnclosingWhitespace: true },
    strikethrough: { open: "~~", close: "~~", mixable: true, expelEnclosingWhitespace: true },
  };
  let cells = null;
  const nodes = {
    ...defaultMarkdownSerializer.nodes,
    text: textWriter(light),
    code_block(state, node) {
      const longest = (node.textContent.match(/`{3,}|~{3,}/g) ?? []).sort().pop();
      let fence = node.attrs.fence || "```";
      if (longest && longest[0] === fence[0] && longest.length >= fence.length) fence = fence[0].repeat(longest.length + 1);
      state.write(`${fence}${node.attrs.params || ""}\n`);
      state.text(node.textContent, false);
      state.ensureNewLine();
      state.write(fence);
      state.closeBlock(node);
    },
    bullet_list(state, node) {
      let bullet = node.attrs.bullet || "-";
      if (state.closed?.type === node.type) {
        // Two lists in a row stay two lists when their markers differ.
        if ((state.closed.attrs.bullet || "-") === bullet) bullet = bullet === "-" ? "*" : "-";
        state.flushClose(2);
      }
      const marker = `${bullet} `;
      state.renderList(node, "  ", (i) => listMarker(node, i, marker));
    },
    ordered_list(state, node) {
      const start = node.attrs.order ?? 1;
      const width = String(start + node.childCount - 1).length;
      let delim = node.attrs.delim === ")" ? ")" : ".";
      if (state.closed?.type === node.type) {
        if ((state.closed.attrs.delim === ")" ? ")" : ".") === delim) delim = delim === "." ? ")" : ".";
        state.flushClose(2);
      }
      state.renderList(node, " ".repeat(width + 2), (i) => {
        const number = String(start + i);
        return listMarker(node, i, `${" ".repeat(width - number.length)}${number}${delim} `);
      });
    },
    //: A line break is a newline: the tokenizer reads one back as a break.
    hard_break(state, node, parent, index) {
      for (let i = index + 1; i < parent.childCount; i += 1) {
        if (parent.child(i).type !== node.type) {
          state.write("\n");
          return;
        }
      }
    },
    image(state, node) {
      const src = String(node.attrs.src || "");
      const target = /\s/.test(src) ? `<${src}>` : src.replace(/[()]/g, "\\$&");
      const title = node.attrs.title ? ` "${String(node.attrs.title).replace(/"/g, '\\"')}"` : "";
      state.write(`![${state.esc(node.attrs.alt || "")}](${target}${title})`);
    },
    table(state, node) {
      cells ??= new MarkdownSerializer({ ...nodes, paragraph: (s, n) => s.renderInline(n), hard_break: (s) => s.write(" ") }, marks);
      const rows = [];
      node.forEach((row) => {
        const line = [];
        row.forEach((cell) => line.push(escapeCell(cells.serialize(schema.nodes.paragraph.create(null, cell.content)))));
        rows.push(line);
      });
      const width = Math.max(1, ...rows.map((r) => r.length));
      const aligns = [];
      node.firstChild?.forEach((cell) => aligns.push(cell.attrs.align));
      const rule = Array.from({ length: width }, (_, i) => ({ left: ":---", center: ":---:", right: "---:" })[aligns[i]] ?? "---");
      const line = (cellsOf) => `| ${Array.from({ length: width }, (_, i) => cellsOf[i] ?? "").join(" | ")} |`;
      state.write([line(rows[0] ?? []), `| ${rule.join(" | ")} |`, ...rows.slice(1).map(line)].join("\n"));
      state.closeBlock(node);
    },
    table_row() {},
    table_cell() {},
    table_header() {},
  };
  return new MarkdownSerializer(nodes, marks);
}

const light = makeSerializer(true);
const strict = makeSerializer(false);

/** The same note, whitespace at line ends and runs of blank lines aside. */
function canonical(doc) {
  return strict.serialize(doc).split("\n").map((l) => l.trimEnd()).join("\n").replace(/\n{3,}/g, "\n\n").trim();
}

/** A note document to the markdown that is saved (with a final newline when it has text). */
export function serializeMarkdown(doc) {
  let text = light.serialize(doc);
  if (canonical(parseMarkdown(text)) !== canonical(doc)) text = strict.serialize(doc);
  text = text.replace(/^\n+/, "").replace(/\s+$/, "");
  return text ? `${text}\n` : "";
}
