/**
 * What a note may hold: the markdown-shaped things, nothing more. Headings,
 * paragraphs, quotes, code, lists with optional checkboxes, rules, tables,
 * pictures and line breaks; bold, italic, strikethrough, inline code and links.
 *
 * Several nodes and marks keep the markdown they came from (`bullet` "-" or
 * "*", `markup` "_" or "*", the fence of a code block), so a note opened and
 * saved again keeps the way it was written. `[[wikilinks]]` are plain text
 * here and drawn by editor/wikilinks.js, so the file keeps them as typed.
 */

import { Schema, tableNodes } from "../../vendor/prosemirror/prosemirror.js";

const ALIGN = /text-align:\s*(left|center|right)/;

export const schema = new Schema({
  nodes: {
    doc: { content: "block+" },

    paragraph: {
      group: "block",
      content: "inline*",
      parseDOM: [{ tag: "p" }],
      toDOM: () => ["p", 0],
    },

    heading: {
      group: "block",
      content: "inline*",
      defining: true,
      attrs: { level: { default: 2 } },
      parseDOM: [1, 2, 3, 4, 5, 6].map((level) => ({ tag: `h${level}`, attrs: { level } })),
      toDOM: (node) => [`h${node.attrs.level}`, 0],
    },

    blockquote: {
      group: "block",
      content: "block+",
      defining: true,
      parseDOM: [{ tag: "blockquote" }],
      toDOM: () => ["blockquote", 0],
    },

    code_block: {
      group: "block",
      content: "text*",
      marks: "",
      code: true,
      defining: true,
      attrs: { params: { default: "" }, fence: { default: "```" } },
      parseDOM: [{ tag: "pre", preserveWhitespace: "full", getAttrs: (dom) => ({ params: dom.getAttribute("data-params") || "" }) }],
      toDOM: (node) => ["pre", node.attrs.params ? { "data-params": node.attrs.params } : {}, ["code", 0]],
    },

    horizontal_rule: {
      group: "block",
      attrs: { markup: { default: "---" } },
      parseDOM: [{ tag: "hr" }],
      toDOM: () => ["hr"],
    },

    bullet_list: {
      group: "block",
      content: "list_item+",
      attrs: { tight: { default: true }, bullet: { default: "-" } },
      parseDOM: [{ tag: "ul", getAttrs: (dom) => ({ tight: dom.getAttribute("data-tight") !== "false" }) }],
      toDOM: (node) => ["ul", { "data-tight": node.attrs.tight ? null : "false" }, 0],
    },

    ordered_list: {
      group: "block",
      content: "list_item+",
      attrs: { order: { default: 1 }, tight: { default: true }, delim: { default: "." } },
      parseDOM: [{
        tag: "ol",
        getAttrs: (dom) => ({ order: dom.hasAttribute("start") ? Number(dom.getAttribute("start")) : 1, tight: dom.getAttribute("data-tight") !== "false" }),
      }],
      toDOM: (node) => ["ol", { start: node.attrs.order === 1 ? null : node.attrs.order, "data-tight": node.attrs.tight ? null : "false" }, 0],
    },

    //: `checked` is null for an ordinary item, true or false for a checklist item.
    list_item: {
      content: "paragraph block*",
      defining: true,
      attrs: { checked: { default: null } },
      parseDOM: [{
        tag: "li",
        getAttrs: (dom) => {
          const value = dom.getAttribute("data-checked");
          return { checked: value === null ? null : value === "true" };
        },
      }],
      toDOM(node) {
        const { checked } = node.attrs;
        if (checked === null) return ["li", 0];
        return ["li", { class: `nt-task${checked ? " done" : ""}`, "data-checked": String(checked) },
          ["span", { class: "nt-task-box", contenteditable: "false", role: "checkbox", "aria-checked": String(checked), "aria-label": checked ? "Done" : "Not done" }],
          ["div", { class: "nt-task-text" }, 0]];
      },
    },

    ...tableNodes({
      tableGroup: "block",
      cellContent: "inline*",
      cellAttributes: {
        align: {
          default: null,
          getFromDOM: (dom) => ALIGN.exec(dom.getAttribute("style") || "")?.[1] ?? null,
          setDOMAttr: (value, attrs) => { if (value) attrs.style = `${attrs.style || ""}text-align:${value};`; },
        },
      },
    }),

    text: { group: "inline" },

    //: A picture as markdown writes it, `![alt](src)`. What the screen shows for
    //: it is up to the editor (a file in the Vault, or only its name).
    image: {
      inline: true,
      group: "inline",
      atom: true,
      attrs: { src: {}, alt: { default: "" }, title: { default: null } },
      parseDOM: [{ tag: "img[data-src]", getAttrs: (dom) => ({ src: dom.getAttribute("data-src"), alt: dom.getAttribute("alt") || "", title: dom.getAttribute("title") }) }],
      toDOM: (node) => ["img", { "data-src": node.attrs.src, alt: node.attrs.alt, title: node.attrs.title }],
    },

    hard_break: {
      group: "inline",
      inline: true,
      selectable: false,
      parseDOM: [{ tag: "br" }],
      toDOM: () => ["br"],
    },
  },

  marks: {
    link: {
      attrs: { href: {}, title: { default: null } },
      inclusive: false,
      parseDOM: [{ tag: "a[href]", getAttrs: (dom) => ({ href: dom.getAttribute("href"), title: dom.getAttribute("title") }) }],
      toDOM: (mark) => ["a", { href: mark.attrs.href, title: mark.attrs.title, rel: "noreferrer noopener" }, 0],
    },
    em: {
      attrs: { markup: { default: "*" } },
      parseDOM: [{ tag: "i" }, { tag: "em" }, { style: "font-style=italic" }],
      toDOM: () => ["em", 0],
    },
    strong: {
      attrs: { markup: { default: "**" } },
      parseDOM: [{ tag: "strong" }, { tag: "b" }],
      toDOM: () => ["strong", 0],
    },
    strikethrough: {
      parseDOM: [{ tag: "s" }, { tag: "del" }],
      toDOM: () => ["del", 0],
    },
    code: {
      parseDOM: [{ tag: "code" }],
      toDOM: () => ["code", 0],
    },
  },
});
