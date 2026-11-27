/** Figures at a glance: a label, a big number, a change and a hint. */

import { h } from "../../dom.js";
import { card } from "./card.js";

export function stats(spec, ctx) {
  const tiles = spec.items.map((item) =>
    h(
      "div",
      { class: "ui-stat" },
      h("div", { class: "ui-stat-label", text: item.label }),
      h("div", { class: "ui-stat-value" }, ...ctx.inline(item.value)),
      item.delta ? h("span", { class: `ui-delta ui-delta--${item.trend || "flat"}`, text: item.delta }) : null,
      item.hint ? h("div", { class: "ui-stat-hint" }, ...ctx.inline(item.hint)) : null,
    ),
  );
  return card(spec, ctx, { flush: true, body: [h("div", { class: "ui-stats", dataset: { count: String(spec.items.length) } }, ...tiles)] });
}
