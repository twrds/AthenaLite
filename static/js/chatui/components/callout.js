/** One thing set apart from the prose: a note, a tip, a warning. */

import { h } from "../../dom.js";

const SVG = "http://www.w3.org/2000/svg";

//: Drawn here on the icon grid (24 px, one stroke); our own strings only.
const GLYPHS = {
  note: ["M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17z", "M12 11v5", "M12 8h.01"],
  tip: ["m5 12.5 4.5 4.5L19 7"],
  warning: ["M12 4 2.8 19.5h18.4z", "M12 10v4", "M12 17h.01"],
  danger: ["M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17z", "m9 9 6 6", "m15 9-6 6"],
  idea: ["M9 18h6", "M10 21h4", "M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2V16h5v-.1c0-.8.4-1.5 1-2A6 6 0 0 0 12 3z"],
};

const TITLES = { note: "Note", tip: "Tip", warning: "Warning", danger: "Important", idea: "Idea" };

function glyph(tone) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("class", "i");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  for (const d of GLYPHS[tone] ?? GLYPHS.note) {
    const path = document.createElementNS(SVG, "path");
    path.setAttribute("d", d);
    svg.appendChild(path);
  }
  return svg;
}

export function callout(spec, ctx) {
  const title = spec.title || TITLES[spec.tone];
  return h(
    "aside",
    { class: `aicard aicard--callout ui-tone--${spec.tone}`, dataset: { ui: "callout" }, role: "note" },
    h("span", { class: "ui-callout-icon" }, glyph(spec.tone)),
    h(
      "div",
      { class: "ui-callout-body" },
      h("div", { class: "ui-callout-title" }, ...ctx.inline(title)),
      spec.text ? h("p", { class: "ui-callout-text" }, ...ctx.inline(spec.text)) : null,
    ),
  );
}
