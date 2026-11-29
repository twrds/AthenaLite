/**
 * The model menu: one level at a time.
 *
 * First level: Recent (the last three models picked, any provider) and the
 * providers, each with how many models it has, a check when the current model
 * is there, and "Not reachable" when its server did not answer. Picking a
 * provider shows its models, with a back row and, past 12 models, a filter.
 *
 * The same menu in the Chat composer, the chat beside an app, the New app
 * form and an agent's model setting. Keyboard: Up and Down move, Enter picks,
 * Left or Escape goes back a level, Escape on the first level closes.
 *
 * `modelMenu(menuEl, {current, onPick, groups?, allowDefault, onClose})`
 * fills `menuEl` (a `.menu` element the caller shows and hides) and returns
 * `{open(), close(), isOpen()}`. `open()` loads /api/chat/models unless
 * `groups` was given.
 */

import { api } from "./api.js";
import { h, mount } from "./dom.js";
import { icon } from "./icons.js";

const RECENT_KEY = "athena-lite-recent-models";
export const RECENT_MAX = 3;
/** Models in one provider above which the list gets a filter box. */
export const FILTER_FROM = 12;

export const sameModel = (a, b) => Boolean(a && b && a.model === b.model && (a.endpointId ?? null) === (b.endpointId ?? null)
  && (a.endpointId ? true : (a.provider ?? null) === (b.provider ?? null)));

export function modelName(m) {
  return m ? m.display || m.model : "";
}

export function recentModels() {
  try {
    const list = JSON.parse(localStorage.getItem(RECENT_KEY) || "[]");
    return Array.isArray(list) ? list.filter((m) => m && typeof m.model === "string").slice(0, RECENT_MAX) : [];
  } catch {
    return [];
  }
}

export function rememberModel(model) {
  if (!model?.model) return;
  const list = [model, ...recentModels().filter((m) => !sameModel(m, model))].slice(0, RECENT_MAX);
  try {
    localStorage.setItem(RECENT_KEY, JSON.stringify(list));
  } catch {
    /* private mode: no recent list */
  }
}

/** The group a model belongs to, from the listed groups. */
function groupOf(groups, model) {
  return groups.findIndex((g) => (g.models ?? []).some((m) => sameModel(m, model)));
}

export function modelMenu(menu, { current = () => null, onPick = () => {}, groups: given = null, allowDefault = "", onClose = () => {} } = {}) {
  const st = { open: false, groups: given ?? [], level: -1, filter: "", loaded: Boolean(given), error: "" };

  /** Escape closes the menu wherever the focus is (inside it, Escape goes back a level first). */
  const onKey = (event) => {
    if (event.key === "Escape" && st.open && !menu.contains(event.target)) close();
  };

  function close() {
    if (!st.open) return;
    st.open = false;
    menu.hidden = true;
    document.removeEventListener("keydown", onKey);
    onClose();
  }

  function pick(model) {
    if (model) rememberModel(model);
    close();
    onPick(model);
  }

  function rowsOf() {
    return [...menu.querySelectorAll(".mm-row:not([disabled])")];
  }

  function focusRow(index) {
    const rows = rowsOf();
    if (!rows.length) return;
    rows[(index + rows.length) % rows.length].focus();
  }

  function modelRow(m, { meta = "" } = {}) {
    const on = sameModel(m, current());
    return h("button", { class: "mm-row", type: "button", role: "option", "aria-selected": String(on), title: m.model, onclick: () => pick(m) },
      h("span", { class: "name", text: modelName(m) }), meta ? h("span", { class: "meta", text: meta }) : null,
      on ? icon("check", { size: 14 }) : null);
  }

  function top() {
    const cur = current();
    const listed = st.groups.flatMap((g) => (g.models ?? []).map((m) => ({ ...m, group: g.label })));
    const recent = recentModels().map((r) => listed.find((m) => sameModel(m, r))).filter(Boolean);
    const out = [];
    if (allowDefault) {
      out.push(h("button", { class: "mm-row", type: "button", role: "option", "aria-selected": String(!cur), onclick: () => pick(null) },
        h("span", { class: "name", text: allowDefault }), !cur ? icon("check", { size: 14 }) : null));
      out.push(h("div", { class: "mm-sep" }));
    }
    if (recent.length) {
      out.push(h("div", { class: "menu-label", text: "Recent" }), ...recent.map((m) => modelRow(m, { meta: m.group })), h("div", { class: "mm-sep" }));
    }
    if (st.groups.length) {
      out.push(h("div", { class: "menu-label", text: "Providers" }));
      st.groups.forEach((g, i) => {
        const count = (g.models ?? []).length;
        const down = Boolean(g.endpointId) && !count;
        const holds = cur && (g.models ?? []).some((m) => sameModel(m, cur));
        out.push(h("button", {
          class: `mm-row mm-provider${down ? " off" : ""}`, type: "button", disabled: down || null, "aria-haspopup": "listbox",
          title: down ? `${g.label} did not answer` : `${count} ${count === 1 ? "model" : "models"} at ${g.label}`,
          // The menu is drawn again, so the click must not reach a "click outside closes it" handler.
          onclick: (event) => { event.stopPropagation(); st.level = i; st.filter = ""; paint(); focusRow(1); },
        }, h("span", { class: "name", text: g.label }),
        h("span", { class: "meta", text: down ? "Not reachable" : `${count} ${count === 1 ? "model" : "models"}` }),
        holds ? icon("check", { size: 14 }) : null, down ? null : icon("chevron", { size: 14 })));
      });
    } else {
      out.push(h("div", { class: "menu-note", text: st.error || "No models found. Add one in Settings, Models." }));
    }
    return out;
  }

  function level() {
    const g = st.groups[st.level];
    const models = g.models ?? [];
    const query = st.filter.trim().toLowerCase();
    const shown = query ? models.filter((m) => `${m.display} ${m.model}`.toLowerCase().includes(query)) : models;
    const out = [h("button", { class: "mm-row mm-back", type: "button", "aria-label": `Back to all providers from ${g.label}`,
      onclick: (event) => { event.stopPropagation(); st.level = -1; paint(); focusRow(0); } }, icon("back", { size: 14 }), h("span", { class: "name", text: g.label }))];
    out.push(h("div", { class: "mm-sep" }));
    if (models.length > FILTER_FROM) {
      const input = h("input", { class: "mm-filter", type: "search", placeholder: `Filter ${models.length} models`, "aria-label": "Filter models",
        value: st.filter, spellcheck: "false" });
      input.addEventListener("input", () => {
        st.filter = input.value;
        const at = input.selectionStart;
        paint();
        const again = menu.querySelector(".mm-filter");
        again?.focus();
        again?.setSelectionRange(at, at);
      });
      out.push(input);
    }
    out.push(...shown.map((m) => modelRow(m)));
    if (!shown.length) out.push(h("div", { class: "menu-note", text: "No model matches." }));
    return out;
  }

  function paint() {
    if (!st.loaded) {
      mount(menu, h("div", { class: "menu-note", text: "Looking for models..." }));
      return;
    }
    mount(menu, ...(st.level >= 0 && st.groups[st.level] ? level() : top()),
      h("div", { class: "mm-sep" }), h("a", { class: "menu-item", href: "#/settings/models", text: "Model settings", onclick: () => close() }));
  }

  menu.classList.add("mm");
  menu.setAttribute("role", "listbox");
  menu.addEventListener("keydown", (event) => {
    if (!st.open) return;
    const rows = rowsOf();
    const at = rows.indexOf(document.activeElement);
    if (event.key === "ArrowDown") {
      event.preventDefault();
      focusRow(at + 1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      focusRow(at - 1);
    } else if (event.key === "ArrowRight" && document.activeElement?.classList.contains("mm-provider")) {
      event.preventDefault();
      document.activeElement.click();
    } else if ((event.key === "ArrowLeft" && !document.activeElement?.classList.contains("mm-filter")) || event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      if (st.level >= 0) {
        st.level = -1;
        paint();
        focusRow(0);
      } else {
        close();
      }
    }
  });

  return {
    async open() {
      st.open = true;
      st.level = -1;
      st.filter = "";
      menu.hidden = false;
      document.addEventListener("keydown", onKey);
      // What was found last time shows at once; the server's answer (cached
      // for a few seconds there) replaces it.
      paint();
      if (!given) {
        try {
          st.groups = (await api.get("/api/chat/models")).groups ?? [];
          st.error = "";
        } catch (error) {
          if (!st.loaded) st.groups = [];
          st.error = error.message;
        }
        st.loaded = true;
        if (!st.open) return;
        paint();
      }
      // The current model's provider is one Right press away.
      const holder = groupOf(st.groups, current());
      const target = holder >= 0 ? menu.querySelectorAll(".mm-provider")[holder] : null;
      if (target && !target.disabled) target.focus();
      else focusRow(0);
    },
    close,
    isOpen: () => st.open,
    setGroups(groups) {
      st.groups = groups ?? [];
      st.loaded = true;
      if (st.open) paint();
    },
  };
}
