/**
 * `[[Name]]` in the note editor: drawn as a link over the text, which stays
 * text so the file keeps it as typed. A click on one calls `onOpen(name)`;
 * the Notes screen decides where it leads.
 */

import { Decoration, DecorationSet, Plugin, PluginKey } from "../../vendor/prosemirror/prosemirror.js";

export const WIKILINK = /(!?)\[\[([^\]\n]+)\]\]/g;
const key = new PluginKey("wikilinks");

/** `Name` from the inside of `[[Name#Heading|shown text]]`. */
export function linkTarget(inner) {
  return String(inner || "").split("|")[0].split("#")[0].trim();
}

function decorate(doc) {
  const found = [];
  doc.descendants((node, pos) => {
    if (!node.isText || node.marks.some((m) => m.type.name === "code")) return;
    for (const match of node.text.matchAll(WIKILINK)) {
      if (match[1]) continue; // ![[embed]]: a picture or a whole note, shown as typed
      const name = linkTarget(match[2]);
      if (!name) continue;
      found.push(Decoration.inline(pos + match.index, pos + match.index + match[0].length,
        { class: "wikilink", "data-wikilink": name, title: `Open ${name}` }));
    }
  });
  return DecorationSet.create(doc, found);
}

/** The link name at a document position, if it sits inside one. */
export function linkAt(doc, pos) {
  const $pos = doc.resolve(pos);
  const parent = $pos.parent;
  if (!parent.isTextblock) return null;
  const offset = $pos.parentOffset;
  let at = 0;
  for (let i = 0; i < parent.childCount; i += 1) {
    const child = parent.child(i);
    if (child.isText && offset >= at && offset <= at + child.nodeSize) {
      for (const match of child.text.matchAll(WIKILINK)) {
        const start = at + match.index;
        if (!match[1] && offset > start && offset < start + match[0].length) return linkTarget(match[2]) || null;
      }
    }
    at += child.nodeSize;
  }
  return null;
}

export function wikilinksPlugin({ onOpen = () => {} } = {}) {
  return new Plugin({
    key,
    state: {
      init: (_config, state) => decorate(state.doc),
      apply: (tr, old) => (tr.docChanged ? decorate(tr.doc) : old),
    },
    props: {
      decorations: (state) => key.getState(state),
      handleClick(view, pos, event) {
        const fromDom = event.target?.closest?.("[data-wikilink]")?.getAttribute("data-wikilink");
        const name = fromDom ?? linkAt(view.state.doc, pos);
        if (!name || event.shiftKey || event.altKey) return false;
        event.preventDefault();
        onOpen(name);
        return true;
      },
    },
  });
}
