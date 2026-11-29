/**
 * The note editor: rich text over ProseMirror, saved as markdown
 * (editor/markdown.js). The Notes screen draws its own bar and calls the
 * commands here; `active(state)` says which of them is on at the caret.
 *
 * Typing markdown works too: `# ` makes a heading, `- ` a list, `[ ] ` in a
 * list item a checkbox, `> ` a quote and three backticks a code block.
 */

import {
  EditorState,
  EditorView,
  Plugin,
  TextSelection,
  baseKeymap,
  chainCommands,
  exitCode,
  history,
  inputRules,
  keymap,
  lift,
  liftListItem,
  redo,
  setBlockType,
  sinkListItem,
  splitListItem,
  textblockTypeInputRule,
  toggleMark,
  undo,
  wrapIn,
  wrapInList,
  wrappingInputRule,
} from "../../vendor/prosemirror/prosemirror.js";
import { parseMarkdown, serializeMarkdown } from "./markdown.js";
import { schema } from "./schema.js";
import { wikilinksPlugin } from "./wikilinks.js";

const { nodes, marks } = schema;

/* ─────────────────────────────── Commands ─────────────────────────────── */

function listItemDepth($from) {
  for (let depth = $from.depth; depth > 0; depth -= 1) {
    if ($from.node(depth).type === nodes.list_item) return depth;
  }
  return -1;
}

function inside($from, type) {
  for (let depth = $from.depth; depth > 0; depth -= 1) {
    if ($from.node(depth).type === type) return depth;
  }
  return -1;
}

/** A heading (level 2) or back to a paragraph. */
export function toggleHeading(state, dispatch) {
  const { $from } = state.selection;
  if ($from.parent.type === nodes.heading) return setBlockType(nodes.paragraph)(state, dispatch);
  return setBlockType(nodes.heading, { level: 2 })(state, dispatch);
}

export const toggleBold = toggleMark(marks.strong);
export const toggleItalic = toggleMark(marks.em);
export const toggleCode = toggleMark(marks.code);
export const toggleStrike = toggleMark(marks.strikethrough);

/** A bulleted list, or out of the one the caret is in. */
export function toggleList(state, dispatch) {
  const depth = listItemDepth(state.selection.$from);
  if (depth > 0) {
    const list = state.selection.$from.node(depth - 1);
    const item = state.selection.$from.node(depth);
    if (list.type === nodes.bullet_list && item.attrs.checked === null) return liftListItem(nodes.list_item)(state, dispatch);
    if (item.attrs.checked !== null) {
      if (dispatch) dispatch(state.tr.setNodeMarkup(state.selection.$from.before(depth), null, { checked: null }));
      return true;
    }
  }
  return wrapInList(nodes.bullet_list)(state, dispatch);
}

/** A checklist item, or back to a plain one. Outside a list, makes one. */
export function toggleTask(state, dispatch) {
  const { $from } = state.selection;
  const depth = listItemDepth($from);
  if (depth > 0) {
    if (dispatch) {
      const checked = $from.node(depth).attrs.checked === null ? false : null;
      dispatch(state.tr.setNodeMarkup($from.before(depth), null, { checked }));
    }
    return true;
  }
  const wrap = wrapInList(nodes.bullet_list);
  if (!wrap(state)) return false;
  if (dispatch) {
    wrap(state, (tr) => {
      const at = listItemDepth(tr.selection.$from);
      if (at > 0) tr.setNodeMarkup(tr.selection.$from.before(at), null, { checked: false });
      dispatch(tr);
    });
  }
  return true;
}

export function toggleQuote(state, dispatch) {
  if (inside(state.selection.$from, nodes.blockquote) > 0) return lift(state, dispatch);
  return wrapIn(nodes.blockquote)(state, dispatch);
}

export function toggleCodeBlock(state, dispatch) {
  const { $from } = state.selection;
  if ($from.parent.type === nodes.code_block) return setBlockType(nodes.paragraph)(state, dispatch);
  return setBlockType(nodes.code_block)(state, dispatch);
}

/** The link mark at the caret or across the selection. */
export function linkAtSelection(state) {
  const { from, to, empty, $from } = state.selection;
  if (empty) return marks.link.isInSet($from.marks()) ?? null;
  let found = null;
  state.doc.nodesBetween(from, to, (node) => { found ??= marks.link.isInSet(node.marks); });
  return found;
}

/** Link the selection to `href`, or put the address in as a link when nothing is selected. */
export function setLink(href) {
  return (state, dispatch) => {
    const { from, to, empty } = state.selection;
    if (!href) return false;
    if (dispatch) {
      const mark = marks.link.create({ href });
      const tr = empty ? state.tr.insert(from, schema.text(href, [mark])) : state.tr.removeMark(from, to, marks.link).addMark(from, to, mark);
      dispatch(tr.scrollIntoView());
    }
    return true;
  };
}

export function removeLink(state, dispatch) {
  const { from, to, empty, $from } = state.selection;
  let start = from;
  let end = to;
  if (empty) {
    // The whole run of linked text around the caret.
    const parent = $from.parent;
    const offset = $from.parentOffset;
    let at = 0;
    for (let i = 0; i < parent.childCount; i += 1) {
      const child = parent.child(i);
      if (offset >= at && offset <= at + child.nodeSize && marks.link.isInSet(child.marks)) {
        start = $from.start() + at;
        end = start + child.nodeSize;
        break;
      }
      at += child.nodeSize;
    }
  }
  if (start === end) return false;
  if (dispatch) dispatch(state.tr.removeMark(start, end, marks.link));
  return true;
}

/** `[[name]]` at the caret, around the selected words when there are any. */
export function insertWikilink(name) {
  return (state, dispatch) => {
    const clean = String(name || "").replace(/[[\]\n]/g, "").trim();
    if (!clean) return false;
    if (dispatch) {
      const { from, to, empty } = state.selection;
      const shown = empty ? "" : state.doc.textBetween(from, to, " ").replace(/[[\]|\n]/g, "").trim();
      const text = shown && shown !== clean ? `[[${clean}|${shown}]]` : `[[${clean}]]`;
      dispatch(state.tr.insertText(text, from, to).scrollIntoView());
    }
    return true;
  };
}

/** What is on at the caret, for the bar's pressed states. */
export function active(state) {
  const { $from, from, to, empty } = state.selection;
  const markOn = (type) => (empty ? Boolean(type.isInSet(state.storedMarks || $from.marks())) : state.doc.rangeHasMark(from, to, type));
  const itemDepth = listItemDepth($from);
  const item = itemDepth > 0 ? $from.node(itemDepth) : null;
  const list = itemDepth > 0 ? $from.node(itemDepth - 1) : null;
  return {
    heading: $from.parent.type === nodes.heading,
    bold: markOn(marks.strong),
    italic: markOn(marks.em),
    code: markOn(marks.code),
    list: Boolean(list && list.type === nodes.bullet_list && item.attrs.checked === null),
    task: Boolean(item && item.attrs.checked !== null),
    quote: inside($from, nodes.blockquote) > 0,
    link: Boolean(linkAtSelection(state)),
    inCode: $from.parent.type === nodes.code_block,
  };
}

/* ─────────────────────────────── Plugins ─────────────────────────────── */

/** A click on a checkbox ticks it. */
function taskClicks() {
  return new Plugin({
    props: {
      handleDOMEvents: {
        mousedown(view, event) {
          const box = event.target?.closest?.(".nt-task-box");
          if (!box) return false;
          event.preventDefault();
          const pos = view.posAtDOM(box.parentElement, 0);
          const $pos = view.state.doc.resolve(Math.min(pos, view.state.doc.content.size));
          for (let depth = $pos.depth; depth >= 0; depth -= 1) {
            const node = $pos.node(depth);
            if (node.type === nodes.list_item && depth > 0) {
              view.dispatch(view.state.tr.setNodeMarkup($pos.before(depth), null, { checked: !node.attrs.checked }));
              return true;
            }
          }
          // The box sits before the item's text: the position is just inside the item.
          const after = view.state.doc.nodeAt(pos);
          if (after?.type === nodes.list_item) {
            view.dispatch(view.state.tr.setNodeMarkup(pos, null, { checked: !after.attrs.checked }));
            return true;
          }
          return false;
        },
      },
    },
  });
}

/** `[ ] ` or `[x] ` typed at the start of a list item makes it a checklist item. */
function taskMarker() {
  return new Plugin({
    props: {
      handleTextInput(view, _from, _to, text) {
        if (text !== " ") return false;
        const { $from } = view.state.selection;
        if ($from.parent.type !== nodes.paragraph) return false;
        const before = $from.parent.textBetween(0, $from.parentOffset);
        const match = /^\[( |x|X)?\]$/.exec(before);
        const depth = listItemDepth($from);
        if (!match || depth < 0 || $from.index(depth) !== 0) return false;
        const start = $from.start();
        view.dispatch(view.state.tr.delete(start, start + before.length)
          .setNodeMarkup($from.before(depth), null, { checked: Boolean(match[1] && match[1] !== " ") }));
        return true;
      },
    },
  });
}

/** Enter in a list: a new item of the same kind (a checklist item stays one, unticked). */
function splitItem(state, dispatch) {
  const depth = listItemDepth(state.selection.$from);
  const task = depth > 0 && state.selection.$from.node(depth).attrs.checked !== null;
  return splitListItem(nodes.list_item, { checked: task ? false : null })(state, dispatch);
}

function plugins({ onOpenLink }) {
  const rules = [
    wrappingInputRule(/^\s*([-+*])\s$/, nodes.bullet_list, (m) => ({ bullet: m[1] === "*" ? "*" : "-" })),
    wrappingInputRule(/^(\d+)([.)])\s$/, nodes.ordered_list, (m) => ({ order: Number(m[1]), delim: m[2] }),
      (m, node) => node.childCount + node.attrs.order === Number(m[1])),
    wrappingInputRule(/^\s*>\s$/, nodes.blockquote),
    textblockTypeInputRule(/^(#{1,6})\s$/, nodes.heading, (m) => ({ level: m[1].length })),
    textblockTypeInputRule(/^```([\w+-]*)\s$/, nodes.code_block, (m) => ({ params: m[1] || "" })),
  ];
  const hardBreak = chainCommands(exitCode, (state, dispatch) => {
    if (dispatch) dispatch(state.tr.replaceSelectionWith(nodes.hard_break.create()).scrollIntoView());
    return true;
  });
  return [
    inputRules({ rules }),
    taskMarker(),
    keymap({
      "Mod-z": undo,
      "Shift-Mod-z": redo,
      "Mod-y": redo,
      "Mod-b": toggleBold,
      "Mod-i": toggleItalic,
      "Mod-e": toggleCode,
      "Shift-Mod-x": toggleStrike,
      "Shift-Mod-7": toggleList,
      "Shift-Mod-9": toggleTask,
      "Shift-Enter": hardBreak,
      Enter: splitItem,
      Tab: sinkListItem(nodes.list_item),
      "Shift-Tab": liftListItem(nodes.list_item),
    }),
    keymap(baseKeymap),
    history(),
    taskClicks(),
    wikilinksPlugin({ onOpen: onOpenLink }),
  ];
}

/* ─────────────────────────────── The editor ─────────────────────────────── */

const REMOTE = /^(?:[a-z][a-z0-9+.-]*:|\/\/)/i;

/** A picture: a file in the Vault is shown, anything else only by its name (never fetched). */
function imageView(resolveSrc) {
  return (node) => {
    const url = REMOTE.test(node.attrs.src || "") ? null : resolveSrc(node.attrs.src);
    let dom;
    if (url) {
      dom = document.createElement("img");
      dom.src = url;
      dom.alt = node.attrs.alt || "";
      dom.className = "nt-image";
    } else {
      dom = document.createElement("span");
      dom.className = "nt-image-name";
      dom.textContent = node.attrs.alt || node.attrs.src || "Picture";
      dom.title = node.attrs.src || "";
    }
    dom.contentEditable = "false";
    return { dom };
  };
}

function isEmpty(doc) {
  return doc.childCount === 1 && doc.firstChild.type === nodes.paragraph && doc.firstChild.content.size === 0;
}

/**
 * Put an editor in `host`. `onChange(markdown)` follows every change to the
 * text; `onState(state)` every change at all (for the bar); `onOpenLink(name)`
 * a click on a `[[link]]`; `onOpenHref(href)` a click on an ordinary link
 * with Cmd or Ctrl held.
 */
export function createNoteEditor({
  host, markdown = "", onChange = () => {}, onState = () => {}, onOpenLink = () => {}, onOpenHref = () => {},
  resolveSrc = () => null, label = "Note", placeholder = "",
}) {
  let view = null;
  view = new EditorView(host, {
    state: EditorState.create({ schema, doc: parseMarkdown(markdown), plugins: plugins({ onOpenLink }) }),
    attributes: (state) => ({
      class: `nt-editor md${isEmpty(state.doc) ? " is-empty" : ""}`, role: "textbox", "aria-multiline": "true", "aria-label": label,
      spellcheck: "true", "data-placeholder": placeholder,
    }),
    nodeViews: { image: imageView(resolveSrc) },
    handleClick(_view, _pos, event) {
      const anchor = event.target?.closest?.("a[href]");
      if (!anchor || !(event.metaKey || event.ctrlKey)) return false;
      event.preventDefault();
      onOpenHref(anchor.getAttribute("href"));
      return true;
    },
    dispatchTransaction(tr) {
      const next = view.state.apply(tr);
      view.updateState(next);
      onState(next);
      if (tr.docChanged) onChange(serializeMarkdown(next.doc));
    },
  });

  return {
    view,
    getMarkdown: () => serializeMarkdown(view.state.doc),
    run(command) {
      const done = command(view.state, view.dispatch);
      view.focus();
      return done;
    },
    can: (command) => command(view.state),
    active: () => active(view.state),
    /** Put the caret at the start or the end. */
    focus(where = "end") {
      const sel = where === "start" ? TextSelection.atStart(view.state.doc) : TextSelection.atEnd(view.state.doc);
      view.dispatch(view.state.tr.setSelection(sel));
      view.focus();
    },
    hasFocus: () => view.hasFocus(),
    destroy: () => view.destroy(),
  };
}
