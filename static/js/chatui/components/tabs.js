/**
 * The same thing several ways: code in two languages, a short and a long
 * answer. Each tab is Markdown, drawn without cards inside it (one level).
 */

import { h } from "../../dom.js";
import { card } from "./card.js";

let counter = 0;

export function tabs(spec, ctx) {
  let active = 0;
  const id = `ui-tabs-${++counter}`;
  const panel = h("div", { class: "ui-tab-panel", role: "tabpanel", id: `${id}-panel` });
  const buttons = spec.items.map((t, i) =>
    h("button", { type: "button", role: "tab", class: "ui-tab", id: `${id}-${i}`, "aria-controls": `${id}-panel`, text: t.label, onclick: () => select(i) }),
  );
  const tablist = h("div", { class: "ui-tablist", role: "tablist", "aria-label": spec.title || "Tabs" }, ...buttons);
  tablist.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
    event.preventDefault();
    select((active + (event.key === "ArrowRight" ? 1 : spec.items.length - 1)) % spec.items.length);
    buttons[active].focus();
  });

  function select(i) {
    active = i;
    buttons.forEach((b, k) => {
      b.setAttribute("aria-selected", String(k === i));
      b.tabIndex = k === i ? 0 : -1;
    });
    panel.setAttribute("aria-labelledby", `${id}-${i}`);
    const content = spec.items[i].content;
    panel.replaceChildren(ctx.markdown ? ctx.markdown(content) : h("p", null, ...ctx.inline(content)));
  }

  select(0);
  return card(spec, ctx, { flush: true, body: [tablist, panel] });
}
