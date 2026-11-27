/**
 * The frame every card sits in: a header row with the title (and anything
 * the card puts beside it, such as a chart's legend), the body, and an
 * optional caption under it. A hairline border, a 12 px radius, no shadow.
 */

import { h } from "../../dom.js";

/**
 * @param {object} spec  the normalised spec (type, title, caption)
 * @param {object} ctx   { inline }
 * @param {object} parts { side: Node[] beside the title, body: Node[], flush: no body padding, foot: Node[] }
 */
export function card(spec, ctx, { side = [], body = [], flush = false, foot = [] } = {}) {
  const sideNodes = side.filter(Boolean);
  const head = spec.title || sideNodes.length
    ? h(
        "div",
        { class: "aicard-head" },
        spec.title ? h("span", { class: "aicard-title" }, ...ctx.inline(spec.title)) : null,
        h("span", { class: "sp" }),
        ...sideNodes,
      )
    : null;
  return h(
    "section",
    { class: `aicard aicard--${spec.type}`, dataset: { ui: spec.type }, "aria-label": spec.title || null },
    head,
    h("div", { class: `aicard-body${flush ? " is-flush" : ""}` }, ...body),
    ...foot.filter(Boolean),
    spec.caption ? h("p", { class: "aicard-caption" }, ...ctx.inline(spec.caption)) : null,
  );
}
