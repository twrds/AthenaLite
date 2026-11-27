/** Two to four things side by side, and options weighed with pros and cons. */

import { h } from "../../dom.js";
import { card } from "./card.js";

export function compare(spec, ctx) {
  const tiles = spec.items.map((item) =>
    h(
      "div",
      { class: `ui-tile${item.highlight ? " is-picked" : ""}` },
      h("div", { class: "ui-tile-title" }, ...ctx.inline(item.title)),
      item.value ? h("div", { class: "ui-tile-value" }, ...ctx.inline(item.value)) : null,
      item.text ? h("div", { class: "ui-tile-text" }, ...ctx.inline(item.text)) : null,
      item.points.length ? h("ul", { class: "ui-tile-points" }, ...item.points.map((p) => h("li", null, ...ctx.inline(p)))) : null,
    ),
  );
  return card(spec, ctx, { flush: true, body: [h("div", { class: "ui-tiles", dataset: { count: String(spec.items.length) } }, ...tiles)] });
}

function points(kind, items, ctx) {
  if (!items.length) return null;
  return h(
    "div",
    { class: `ui-points ui-points--${kind}` },
    h("div", { class: "ui-points-label", text: kind === "pros" ? "Pros" : "Cons" }),
    h(
      "ul",
      null,
      ...items.map((p) => h("li", null, h("span", { class: "ui-points-mark", text: kind === "pros" ? "+" : "-", "aria-hidden": "true" }), h("span", null, ...ctx.inline(p)))),
    ),
  );
}

export function options(spec, ctx) {
  const tiles = spec.items.map((o) =>
    h(
      "div",
      { class: `ui-tile ui-option${o.recommended ? " is-picked" : ""}` },
      h(
        "div",
        { class: "ui-option-head" },
        h("div", { class: "ui-tile-title" }, ...ctx.inline(o.title)),
        o.recommended ? h("span", { class: "ui-badge", text: "Recommended" }) : null,
      ),
      o.text ? h("div", { class: "ui-tile-text" }, ...ctx.inline(o.text)) : null,
      points("pros", o.pros, ctx),
      points("cons", o.cons, ctx),
    ),
  );
  return card(spec, ctx, { flush: true, body: [h("div", { class: "ui-tiles", dataset: { count: String(spec.items.length) } }, ...tiles)] });
}
