/**
 * The @ palette in the chat composer: one search over workflows, Vault files,
 * mail and other chats, grouped by kind. A workflow that cannot run now (off,
 * a step to fix, or one already named in this message) is shown greyed with
 * its reason and cannot be picked. The search field is a combobox and the list
 * a listbox; arrow keys move, Enter picks, Escape closes, and the caret goes
 * back where it was in the message.
 */

import { api } from "./api.js";
import { dayLabel, h, mount } from "./dom.js";
import { icon } from "./icons.js";

const KIND_ICON = { file: "file", mail: "mail", chat: "chat", workflow: "branch" };
const SEARCH_WORDS = "Search files, mail, chats and workflows";
const DEBOUNCE_MS = 150;
const READ_AGAIN_MS = 1500;
let uid = 0;

export function mentionPalette({ sessionId, onPick, onClose, textarea, hasWorkflow = () => false }) {
  const listId = `mention-list-${++uid}`;
  const input = h("input", {
    class: "input mention-input", type: "text", role: "combobox", "aria-expanded": "true", "aria-controls": listId,
    "aria-autocomplete": "list", "aria-label": SEARCH_WORDS, placeholder: SEARCH_WORDS,
    autocomplete: "off", spellcheck: "false",
  });
  const list = h("div", { class: "mention-list", id: listId, role: "listbox", "aria-label": "Matches" });
  const el = h("div", { class: "mention", hidden: true }, input, list);

  let items = [];
  let active = -1;
  let caret = null;
  let timer = 0;
  let asked = 0;
  let open = false;

  /** Why a workflow cannot be picked now, or "". */
  function blocked(item) {
    if (item.kind !== "workflow") return "";
    return item.off || (hasWorkflow() ? "One workflow per message" : "");
  }

  function detail(item) {
    if (item.kind === "workflow") return blocked(item) || [item.detail, item.at ? `last run ${dayLabel(item.at)}` : ""].filter(Boolean).join(" · ");
    if (item.kind === "chat") return item.detail ? item.detail : item.at ? dayLabel(item.at) : "";
    if (item.kind === "mail") return [item.detail, item.date ? dayLabel(Date.parse(item.date)) : ""].filter(Boolean).join(" · ");
    return item.detail ?? "";
  }

  function render(groups, note = "") {
    items = [];
    const nodes = groups.map((group, g) => {
      const labelId = `${listId}-g${g}`;
      return h("div", { class: "mention-group", role: "group", "aria-labelledby": labelId },
        h("div", { class: "menu-label", id: labelId, text: group.label }),
        group.items.map((item) => {
          const index = items.push(item) - 1;
          return h("div", {
            class: "mention-item", id: `${listId}-o${index}`, role: "option", "aria-selected": "false",
            "aria-disabled": blocked(item) ? "true" : null,
            dataset: { kind: item.kind },
            // Keep the focus in the search field while the mouse picks.
            onmousedown: (event) => event.preventDefault(),
            onclick: () => pick(index),
          }, icon(KIND_ICON[item.kind] ?? "file", { size: 14 }),
          h("span", { class: "mention-label", text: item.label }),
          h("span", { class: "mention-detail", text: detail(item) }));
        }));
    });
    mount(list, nodes.length ? nodes : h("div", { class: "menu-note", text: note || "Nothing found." }));
    setActive(items.findIndex((item) => !blocked(item)));
  }

  function setActive(index) {
    active = index;
    for (const [i, node] of [...list.querySelectorAll('[role="option"]')].entries()) {
      const on = i === index;
      node.setAttribute("aria-selected", String(on));
      node.classList.toggle("on", on);
      if (on && typeof node.scrollIntoView === "function") node.scrollIntoView({ block: "nearest" });
    }
    if (index >= 0) input.setAttribute("aria-activedescendant", `${listId}-o${index}`);
    else input.removeAttribute("aria-activedescendant");
  }

  async function search() {
    const q = input.value.trim();
    const mine = ++asked;
    try {
      const data = await api.get(`/api/chat/mentions?q=${encodeURIComponent(q)}&session=${encodeURIComponent(sessionId() ?? "")}`);
      if (mine !== asked || !open) return;
      const groups = data.groups ?? [];
      // A Vault chosen a moment ago is still being read: say so, and look again shortly.
      if (data.reading && !groups.length) {
        render([], "Still reading the Vault...");
        clearTimeout(timer);
        timer = setTimeout(search, READ_AGAIN_MS);
        return;
      }
      render(groups, q ? "Nothing found." : "Type to search files, mail, chats and workflows.");
    } catch (error) {
      if (mine !== asked || !open) return;
      render([], error.message);
    }
  }

  function pick(index) {
    const item = items[index];
    if (!item || blocked(item)) return;
    onPick(item);
    close();
  }

  function show() {
    if (open) return;
    caret = [textarea.selectionStart ?? textarea.value.length, textarea.selectionEnd ?? textarea.value.length];
    open = true;
    el.hidden = false;
    input.value = "";
    mount(list, h("div", { class: "menu-note", text: "Looking..." }));
    input.focus();
    search();
  }

  function close({ restore = true } = {}) {
    if (!open) return;
    open = false;
    asked += 1;
    clearTimeout(timer);
    el.hidden = true;
    onClose?.();
    if (restore) {
      textarea.focus();
      if (caret) textarea.setSelectionRange(caret[0], caret[1]);
    }
  }

  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(search, DEBOUNCE_MS);
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!items.length) return;
      const step = event.key === "ArrowDown" ? 1 : -1;
      // Greyed workflows are passed over.
      let next = active;
      for (let i = 0; i < items.length; i++) {
        next = (next + step + items.length) % items.length;
        if (!blocked(items[next])) break;
      }
      setActive(next);
    } else if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      if (active >= 0) pick(active);
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close();
    } else if (event.key === "Tab") {
      event.preventDefault();
      close();
    }
  });

  return {
    el,
    open: show,
    close,
    isOpen: () => open,
    dispose: () => clearTimeout(timer),
  };
}
