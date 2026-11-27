/** Steps, a timeline and a checklist: three kinds of ordered list. */

import { h } from "../../dom.js";
import { card } from "./card.js";

export function steps(spec, ctx) {
  return card(spec, ctx, {
    body: [
      h(
        "ol",
        { class: "ui-steps" },
        ...spec.items.map((item, i) =>
          h(
            "li",
            { class: "ui-step" },
            h("span", { class: "ui-step-num", text: String(i + 1), "aria-hidden": "true" }),
            h(
              "div",
              { class: "ui-step-body" },
              h("div", { class: "ui-step-title" }, ...ctx.inline(item.title)),
              item.text ? h("div", { class: "ui-step-text" }, ...ctx.inline(item.text)) : null,
            ),
          ),
        ),
      ),
    ],
  });
}

export function timeline(spec, ctx) {
  return card(spec, ctx, {
    body: [
      h(
        "ol",
        { class: "ui-timeline" },
        ...spec.items.map((e) =>
          h(
            "li",
            { class: "ui-event" },
            h("span", { class: "ui-event-dot", "aria-hidden": "true" }),
            e.date ? h("div", { class: "ui-event-date", text: e.date }) : null,
            h("div", { class: "ui-event-title" }, ...ctx.inline(e.title)),
            e.text ? h("div", { class: "ui-event-text" }, ...ctx.inline(e.text)) : null,
          ),
        ),
      ),
    ],
  });
}

/** Ticks live on the page only; a reload shows the answer as written. */
export function checklist(spec, ctx) {
  const ticked = spec.items.map((item) => item.checked);
  const count = h("span", { class: "ui-count" });
  const refresh = () => {
    count.textContent = `${ticked.filter(Boolean).length} of ${ticked.length} done`;
  };
  const rows = spec.items.map((item, i) => {
    const box = h("input", { type: "checkbox", class: "ui-check-box" });
    box.checked = ticked[i];
    const row = h("label", { class: `ui-check${ticked[i] ? " is-done" : ""}` }, box, h("span", { class: "ui-check-text" }, ...ctx.inline(item.text)));
    box.addEventListener("change", () => {
      ticked[i] = box.checked;
      row.classList.toggle("is-done", box.checked);
      refresh();
    });
    return row;
  });
  refresh();
  return card(spec, ctx, { side: [count], body: [h("div", { class: "ui-checklist" }, ...rows)] });
}
