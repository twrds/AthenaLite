/**
 * Where an app fits, as two icons (docs/PLAN-mobile.md, "The look"): a computer and a phone.
 * Green fits; a yellow phone may work on a phone but is not checked; no icon means the app is not
 * made for that screen. From the app's `fits` (src/apps.py), or `fitsPhone` from before it.
 */

import { h } from "../dom.js";
import { icon } from "../icons.js";

/** {computer: true|false, phone: "fits"|"maybe"|"no"} for an app. */
export function fitsOf(app) {
  if (app?.fits && typeof app.fits === "object") return { computer: app.fits.computer !== false, phone: app.fits.phone ?? "fits" };
  return { computer: true, phone: app?.fitsPhone === false ? "no" : "fits" };
}

/** What the icons say, in words. */
export function fitWords(fits) {
  if (!fits.computer) return "Made for a phone, not for a computer";
  if (fits.phone === "fits") return "Fits a computer and a phone";
  if (fits.phone === "maybe") return "Fits a computer. May work on a phone, not checked";
  return "Made for a computer, not for a phone";
}

function colored(name, level) {
  const svg = icon(name, { size: 19 });
  svg.classList.add(level);
  return svg;
}

/** The icons, with their words for screen readers. */
export function fitIcons(app) {
  const fits = fitsOf(app);
  const words = fitWords(fits);
  return h("span", { class: "p-fit", role: "img", "aria-label": words, title: words },
    fits.computer ? colored("computer", "ok") : null,
    fits.phone !== "no" ? colored("phone", fits.phone === "maybe" ? "warn" : "ok") : null);
}

/** A line that says what the icons mean, under the cards. */
export function fitLegend() {
  const one = (app, words) => h("span", null, fitIcons(app), words);
  return h("div", { class: "p-fit-legend" },
    one({ fits: { computer: true, phone: "fits" } }, "Fits both"),
    one({ fits: { computer: true, phone: "maybe" } }, "May work on a phone"),
    one({ fits: { computer: true, phone: "no" } }, "Computer only"),
    one({ fits: { computer: false, phone: "fits" } }, "Phone only"));
}
