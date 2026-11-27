/** An area that is not built yet: its title and one line. */

import { h } from "../dom.js";
import { AREAS } from "../rail.js";

export function renderPlaceholder(route) {
  const area = AREAS.find((a) => a.name === route.name) ?? AREAS[0];
  const el = h("section", { class: "view", "aria-labelledby": "view-title" },
    h("header", { class: "bar" }, h("h1", { id: "view-title", text: area.label })),
    h("div", { class: "empty fade" }, h("div", null,
      h("i", { class: "mark", "aria-hidden": "true" }),
      h("p", { text: "Not built yet." }),
    )),
  );
  return { el };
}
