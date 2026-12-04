/**
 * Markdown for model answers.
 *
 * Model output is untrusted, so no string from a model ever reaches
 * innerHTML: every piece of text becomes a text node, and a `<script>` tag
 * or an `onerror=` attribute in an answer shows as the characters it is.
 *
 * - Links: only http(s) and mailto become links, and they open in a new
 *   tab with no opener and no referrer. Anything else stays text.
 * - Images are never loaded (the page's CSP blocks them anyway). Image
 *   syntax becomes a link to the image, so nothing is fetched by reading.
 * - ```ui blocks hold JSON for a card (static/js/chatui/). The registry
 *   checks and rebuilds the JSON; a bad block shows a small plain fallback.
 * - `==text==` marks a data point: blue by default, or
 *   `==green:text==`, red, blue, amber or violet.
 *
 * The renderer never throws: if something goes wrong the text is shown
 * as plain paragraphs.
 */

import { h } from "./dom.js";
import { isCardFence, namedSource } from "./chatui/registry.js";
import { placeholder, renderMarkdownTable, renderUiBlock } from "./chatui/render.js";
import { renderWidgetBlock } from "./chatui/answerframe.js";

/* ---------- Inline ---------- */

export const HIGHLIGHTS = ["green", "red", "blue", "amber", "violet"];

const INLINE = [
  { name: "escape", re: /\\([\\`*_{}[\]()#+\-.!|=~<>])/ },
  { name: "code", re: /(`{1,2})(?!`)([^\n]*?[^`\n])\1(?!`)/ },
  { name: "image", re: /!\[([^\]\n]*)\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"\n]*")?\s*\)/ },
  { name: "link", re: /\[([^\]\n]+)\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"\n]*")?\s*\)/ },
  { name: "autolink", re: /<?\b(https?:\/\/[^\s<>"]+)/ },
  { name: "mark", re: /==(?:(green|red|blue|amber|violet):)?(?=\S)([^\n]*?\S)==/ },
  { name: "bold", re: /\*\*(?=\S)([^\n]*?\S)\*\*/ },
  { name: "bold", re: /(?<![\w_])__(?=\S)([^\n]*?\S)__(?![\w_])/ },
  { name: "strike", re: /~~(?=\S)([^\n]*?\S)~~/ },
  { name: "em", re: /(?<![*\w])\*(?=[^\s*])([^*\n]*?[^\s*])\*(?![*\w])/ },
  { name: "em", re: /(?<![_\w])_(?=[^\s_])([^_\n]*?[^\s_])_(?![_\w])/ },
];

/** An http(s) or mailto URL, or null. Everything else is refused. */
export function safeHref(url) {
  const value = String(url ?? "").trim();
  if (!value || /[\s\u0000-\u001f]/.test(value)) return null;
  if (/^mailto:[^/\s]+$/i.test(value)) return value;
  if (!/^https?:\/\//i.test(value)) return null;
  try {
    const parsed = new URL(value);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? value : null;
  } catch {
    return null;
  }
}

/** Text with each newline as a <br>. */
function textWithBreaks(value) {
  const parts = String(value).split("\n");
  const nodes = [];
  parts.forEach((part, i) => {
    if (i) nodes.push(h("br"));
    if (part) nodes.push(document.createTextNode(part));
  });
  return nodes;
}

function link(href, children) {
  return h("a", { href, target: "_blank", rel: "noopener noreferrer", title: href }, ...children);
}

/** Trailing punctuation is the sentence's, not the URL's. */
function trimUrl(url) {
  let out = url.replace(/[.,;:!?'"*_~]+$/, "");
  while (out.endsWith(")") && (out.match(/\(/g) ?? []).length < (out.match(/\)/g) ?? []).length) out = out.slice(0, -1);
  if (out.endsWith(">")) out = out.slice(0, -1);
  return out;
}

/**
 * Inline Markdown to nodes.
 * @param {string} value
 * @param {{links?: boolean}} [options]  links: false inside a link's label
 */
export function renderInline(value, options = {}) {
  const nodes = [];
  let rest = String(value ?? "");
  const links = options.links !== false;
  while (rest) {
    let best = null;
    for (const rule of INLINE) {
      if (!links && (rule.name === "link" || rule.name === "autolink")) continue;
      const match = rule.re.exec(rest);
      if (match && (best === null || match.index < best.match.index)) best = { rule, match };
    }
    if (!best) {
      nodes.push(...textWithBreaks(rest));
      break;
    }
    const { rule, match } = best;
    if (match.index > 0) nodes.push(...textWithBreaks(rest.slice(0, match.index)));
    let used = match[0].length;

    switch (rule.name) {
      case "escape":
        nodes.push(document.createTextNode(match[1]));
        break;
      case "code":
        nodes.push(h("code", { text: match[2].length > 2 && match[1].length === 2 ? match[2].trim() : match[2] }));
        break;
      case "image": {
        // Never an <img>: reading an answer must not fetch anything.
        const href = safeHref(match[2]);
        const alt = match[1].trim();
        if (href) {
          let host = "";
          try {
            host = new URL(href).host;
          } catch {
            host = "";
          }
          nodes.push(link(href, [`Image: ${alt || host || "link"}`]));
          nodes.at(-1).classList.add("md-image");
        } else {
          nodes.push(document.createTextNode(alt ? `Image: ${alt}` : match[0]));
        }
        break;
      }
      case "link": {
        const href = safeHref(match[2]);
        nodes.push(href ? link(href, renderInline(match[1], { ...options, links: false })) : document.createTextNode(match[0]));
        break;
      }
      case "autolink": {
        const url = trimUrl(match[1]);
        const lead = match[0].startsWith("<") ? 1 : 0;
        used = lead + url.length + (lead && match[0].charAt(lead + url.length) === ">" ? 1 : 0);
        const href = safeHref(url);
        nodes.push(href ? link(href, [url]) : document.createTextNode(match[0].slice(0, used)));
        break;
      }
      case "mark": {
        const tone = match[1] || "blue";
        nodes.push(h("mark", { class: `hl hl-${tone}` }, ...renderInline(match[2], options)));
        break;
      }
      case "bold":
        nodes.push(h("strong", null, ...renderInline(match[1], options)));
        break;
      case "em":
        nodes.push(h("em", null, ...renderInline(match[1], options)));
        break;
      case "strike":
        nodes.push(h("del", null, ...renderInline(match[1], options)));
        break;
    }
    rest = rest.slice(match.index + used);
  }
  return nodes;
}

/* ---------- Code blocks ---------- */

function codeBlock(language, code) {
  const copy = h("button", { type: "button", class: "md-code-copy", "aria-label": "Copy code", text: "Copy" });
  let timer = null;
  copy.addEventListener("click", async () => {
    const say = (words) => {
      copy.textContent = words;
      clearTimeout(timer);
      timer = setTimeout(() => (copy.textContent = "Copy"), 1500);
    };
    try {
      await navigator.clipboard.writeText(code);
      say("Copied");
    } catch {
      say("Copy failed");
    }
  });
  return h(
    "div",
    { class: "md-code" },
    h("div", { class: "md-code-head" }, h("span", { class: "md-code-lang", text: language || "code" }), copy),
    h("pre", null, h("code", { text: code, dataset: language ? { lang: language } : null })),
  );
}

/* ---------- Lists ---------- */

const LIST_ITEM = /^(\s*)(?:([-*+])|(\d{1,9})[.)])\s+(.*)$/;

function listItem(line) {
  const match = LIST_ITEM.exec(line);
  if (!match) return null;
  return {
    indent: match[1].replace(/\t/g, "    ").length,
    ordered: match[3] !== undefined,
    number: match[3] !== undefined ? parseInt(match[3], 10) : null,
    text: match[4],
  };
}

/** `- [ ] milk` and `- [x] bread` draw a box, read-only. */
function taskItem(content, children) {
  const match = /^\[( |x|X)\]\s+/.exec(content);
  if (!match) return h("li", null, ...renderInline(content), ...children);
  const done = match[1] !== " ";
  const box = h("input", { type: "checkbox", class: "md-task-box", disabled: true, "aria-label": done ? "Done" : "Not done" });
  box.checked = done;
  return h("li", { class: `md-task${done ? " is-done" : ""}` }, box, h("span", null, ...renderInline(content.slice(match[0].length))), ...children);
}

/**
 * The list starting at `lines[index]`, nested by indentation. Numbers keep
 * their real start, and a blank line between items does not split the list.
 */
function parseList(lines, index) {
  const head = listItem(lines[index]);
  const base = head.indent;
  const ordered = head.ordered;
  const items = [];
  let current = null;
  const push = () => {
    if (current) items.push(current);
    current = null;
  };

  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) {
      let peek = index + 1;
      while (peek < lines.length && !lines[peek].trim()) peek += 1;
      const upcoming = peek < lines.length ? listItem(lines[peek]) : null;
      if (upcoming && upcoming.indent >= base && (upcoming.indent > base || upcoming.ordered === ordered)) {
        index = peek;
        continue;
      }
      break;
    }
    const item = listItem(line);
    if (item) {
      if (item.indent > base && current) {
        const nested = parseList(lines, index);
        current.children.push(nested.node);
        index = nested.next;
        continue;
      }
      if (item.indent < base) break;
      if (item.ordered !== ordered) break;
      push();
      current = { content: [item.text], children: [] };
      index += 1;
      continue;
    }
    // Indented prose under an item stays with it.
    if (current && /^\s{2,}\S/.test(line)) {
      current.content.push(line.trim());
      index += 1;
      continue;
    }
    break;
  }
  push();

  const start = ordered && head.number !== null && head.number !== 1 ? head.number : null;
  const node = h(
    ordered ? "ol" : "ul",
    start !== null ? { start: String(start) } : null,
    ...items.map((entry) => taskItem(entry.content.join("\n"), entry.children)),
  );
  if (items.some((entry) => /^\[( |x|X)\]\s/.test(entry.content[0]))) node.classList.add("md-tasks");
  return { node, next: index };
}

/* ---------- Tables ---------- */

function splitRow(line) {
  let row = line.trim();
  if (row.startsWith("|")) row = row.slice(1);
  if (row.endsWith("|") && !row.endsWith("\\|")) row = row.slice(0, -1);
  const cells = [];
  let currentCell = "";
  for (let i = 0; i < row.length; i++) {
    const ch = row[i];
    if (ch === "\\" && row[i + 1] === "|") {
      currentCell += "|";
      i += 1;
    } else if (ch === "|") {
      cells.push(currentCell.trim());
      currentCell = "";
    } else {
      currentCell += ch;
    }
  }
  cells.push(currentCell.trim());
  return cells;
}

/** The `| --- | :---: | ---: |` line under a table's header, read as alignments. */
function dividerAligns(line) {
  if (!line || !line.includes("-") || line.length > 4000) return null;
  const cells = splitRow(line);
  if (!cells.length || !cells.every((c) => /^:?-+:?$/.test(c))) return null;
  if (cells.length === 1 && !line.includes("|")) return null;
  return cells.map((c) => (c.startsWith(":") && c.endsWith(":") ? "center" : c.endsWith(":") ? "right" : c.startsWith(":") ? "left" : ""));
}

/* ---------- Blocks ---------- */

const FENCE = /^(\s{0,3})(`{3,}|~{3,})\s*([\w+#.-]*)[^`]*$/;
const HEADING = /^\s{0,3}(#{1,6})\s+(.*?)(?:\s+#+)?\s*$/;
const RULE = /^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/;
const QUOTE = /^\s{0,3}>\s?/;

/**
 * @param {string[]} lines
 * @param {{streaming: boolean, components: boolean}} options
 * @returns {Node[]}
 */
function renderBlocks(lines, options) {
  const out = [];
  let index = 0;
  let paragraph = [];
  const flush = () => {
    if (!paragraph.length) return;
    out.push(h("p", null, ...renderInline(paragraph.join("\n"))));
    paragraph = [];
  };

  while (index < lines.length) {
    const line = lines[index];

    const fence = FENCE.exec(line);
    if (fence) {
      flush();
      const indent = fence[1].length;
      const marker = fence[2];
      const language = fence[3] ?? "";
      const body = [];
      index += 1;
      const closes = (l) => {
        const m = /^\s{0,3}(`{3,}|~{3,})\s*$/.exec(l);
        return m && m[1][0] === marker[0] && m[1].length >= marker.length;
      };
      while (index < lines.length && !closes(lines[index])) {
        body.push(indent ? lines[index].replace(new RegExp(`^ {0,${indent}}`), "") : lines[index]);
        index += 1;
      }
      const closed = index < lines.length;
      index += 1;
      const source = body.join("\n");
      if (options.components && /^(widget|diagram)$/i.test(language)) {
        out.push(renderWidgetBlock(source, { closed, streaming: options.streaming }));
        continue;
      }
      if (options.components && isCardFence(language)) {
        const isUi = /^ui$/i.test(language);
        const named = isUi ? null : namedSource(language, source);
        if (isUi || named !== null) {
          out.push(renderUiBlock(named ?? source, { closed, streaming: options.streaming, inline: (t) => renderInline(t), markdown: nested }));
          continue;
        }
        // A card's name with nothing in it yet: it may still become a card.
        if (!closed && options.streaming && !source.trim()) {
          out.push(placeholder(""));
          continue;
        }
      }
      out.push(codeBlock(language, source));
      continue;
    }

    const heading = HEADING.exec(line);
    if (heading) {
      flush();
      out.push(h(`h${heading[1].length}`, null, ...renderInline(heading[2])));
      index += 1;
      continue;
    }

    if (line.includes("|") && index + 1 < lines.length) {
      const aligns = dividerAligns(lines[index + 1]);
      if (aligns) {
        flush();
        const headers = splitRow(line);
        index += 2;
        const rows = [];
        while (index < lines.length && lines[index].includes("|") && lines[index].trim()) {
          rows.push(splitRow(lines[index]));
          index += 1;
        }
        const width = headers.length;
        out.push(renderMarkdownTable(headers, Array.from({ length: width }, (_, i) => aligns[i] ?? ""), rows.map((r) => r.slice(0, width)), (t) => renderInline(t)));
        continue;
      }
    }

    if (RULE.test(line)) {
      flush();
      out.push(h("hr"));
      index += 1;
      continue;
    }

    if (QUOTE.test(line)) {
      flush();
      const body = [];
      while (index < lines.length && QUOTE.test(lines[index])) {
        body.push(lines[index].replace(QUOTE, ""));
        index += 1;
      }
      out.push(h("blockquote", null, ...renderBlocks(body, { ...options, components: false })));
      continue;
    }

    if (listItem(line)) {
      flush();
      const parsed = parseList(lines, index);
      out.push(parsed.node);
      index = parsed.next;
      continue;
    }

    if (!line.trim()) {
      flush();
      index += 1;
      continue;
    }

    paragraph.push(line.trim());
    index += 1;
  }
  flush();
  return out;
}

/** Markdown inside a card (a tab): no cards inside it, one level only. */
function nested(value) {
  return h("div", { class: "md" }, ...renderBlocks(String(value ?? "").replace(/\r\n?/g, "\n").split("\n"), { streaming: false, components: false }));
}

/**
 * @param {string} text  the answer, as the model wrote it
 * @param {{streaming?: boolean}} [opts]  streaming: the answer is still arriving
 * @returns {HTMLElement} a div.md
 */
export function renderMarkdown(text, { streaming = false, cards = true } = {}) {
  const source = String(text ?? "").replace(/\r\n?/g, "\n");
  const root = h("div", { class: streaming ? "md is-streaming" : "md" });
  try {
    // `cards: false` (the person's own messages): a ```ui block shows as code, not as a card.
    root.append(...renderBlocks(source.split("\n"), { streaming: Boolean(streaming), components: Boolean(cards) }));
  } catch {
    root.replaceChildren(...source.split(/\n{2,}/).filter((p) => p.trim()).map((p) => h("p", null, ...textWithBreaks(p))));
  }
  return root;
}
