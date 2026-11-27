/**
 * A table that sorts. Click a header to sort by it, again to reverse.
 * Numbers sort as numbers ("1,200" after "900"), everything else by
 * locale. Cells are inline Markdown, so a highlight or a link still works.
 */

import { h } from "../../dom.js";
import { card } from "./card.js";

function numeric(value) {
  if (typeof value === "number") return value;
  const cleaned = String(value).replace(/[\s,%$€£¥]/g, "").replace("−", "-").replace(/^==(?:\w+:)?|==$/g, "");
  return cleaned !== "" && /^[-+]?\d*\.?\d+$/.test(cleaned) ? Number(cleaned) : null;
}

const ALIGN = { right: "is-right", center: "is-center" };

export function table(spec, ctx) {
  const tbody = h("tbody");
  let order = spec.rows.map((_, i) => i);
  let sorted = { index: -1, dir: 1 };

  const fill = () => {
    tbody.replaceChildren(
      ...order.map((r) =>
        h("tr", null, ...spec.rows[r].map((value, c) => h("td", { class: ALIGN[spec.columns[c].align] ?? null }, ...ctx.inline(String(value))))),
      ),
    );
  };

  const headers = spec.columns.map((column, c) => {
    const button = h("button", { type: "button", class: "ui-sort", title: "Sort" }, ...ctx.inline(column.label));
    const th = h("th", { class: ALIGN[column.align] ?? null, scope: "col", "aria-sort": "none" }, button);
    button.addEventListener("click", () => {
      sorted = { index: c, dir: sorted.index === c ? -sorted.dir : 1 };
      order = spec.rows
        .map((_, i) => i)
        .sort((a, b) => {
          const x = spec.rows[a][c];
          const y = spec.rows[b][c];
          const nx = numeric(x);
          const ny = numeric(y);
          const cmp = nx !== null && ny !== null ? nx - ny : String(x).localeCompare(String(y), "en", { numeric: true });
          return cmp * sorted.dir || a - b;
        });
      for (const other of thead.querySelectorAll("th")) other.setAttribute("aria-sort", "none");
      th.setAttribute("aria-sort", sorted.dir === 1 ? "ascending" : "descending");
      fill();
    });
    return th;
  });

  const thead = h("thead", null, h("tr", null, ...headers));
  fill();
  return card(spec, ctx, { flush: true, body: [h("div", { class: "ui-table-wrap" }, h("table", { class: "ui-table" }, thead, tbody))] });
}
