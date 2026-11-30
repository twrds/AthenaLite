/**
 * A rolling number, like an odometer: one column per digit, each a strip of
 * 0 to 9 moved with translateY, so a change rolls instead of jumping. A new
 * leading digit slides in. With "reduce motion" on, the CSS turns the rolling
 * off and the number just changes.
 *
 * `odometer(el).set(n)` rolls `el` to n (written with commas, en-US).
 */

import { h } from "./dom.js";

function strip() {
  return h("span", { class: "odo-strip" }, [0, 1, 2, 3, 4, 5, 6, 7, 8, 9].map((d) => h("span", { text: String(d) })));
}

const shift = (digit) => `translateY(-${Number(digit) * 10}%)`;

export function odometer(el) {
  el.classList.add("odo");
  let shown = "";
  return {
    get text() {
      return shown;
    },
    set(value) {
      const text = Math.max(0, Math.round(Number(value) || 0)).toLocaleString("en-US");
      if (text === shown) return;
      el.setAttribute("aria-label", text);
      if (text.length !== shown.length) {
        // A digit more (or fewer): new columns, each starting where its digit was.
        const old = shown;
        const offset = text.length - old.length;
        el.replaceChildren(...[...text].map((ch, i) => {
          if (ch === ",") return h("span", { class: "odo-sep", text: "," });
          const before = old ? old[i - offset] : ch;
          const box = h("span", { class: `odo-digit${old && i < offset ? " enter" : ""}`, "aria-hidden": "true" }, strip());
          box.firstChild.style.transform = shift(/\d/.test(before ?? "") ? before : 0);
          return box;
        }));
        // Read the layout once, so the move below is animated from the start position.
        void el.offsetWidth;
      }
      [...text].forEach((ch, i) => {
        if (ch !== ",") el.children[i]?.firstChild?.style.setProperty("transform", shift(ch));
      });
      shown = text;
    },
  };
}
