/**
 * A sheet from the bottom of the screen, for the phone layout (docs/PLAN-mobile.md, stage 1).
 *
 * A grabber, an optional title with a close button, and what the caller puts in it, over the
 * page dimmed. It closes on a drag down, a tap on the dimmed page, the close button or Escape,
 * and slides away as it goes. While it is open the keyboard's focus stays inside it, and it goes
 * back where it was after.
 *
 * `openSheet({title, body, tall, label, onClose})` returns `{el, close}`.
 */

import { h } from "../dom.js";
import { icon } from "../icons.js";

/** How far down a drag has to go before the sheet closes, in px. */
export const DRAG_CLOSE = 80;
/** How long the closing slide takes, in ms (static/css/phone.css). */
export const CLOSE_MS = 260;

const FOCUSABLE = "a[href], button:not([disabled]), input:not([disabled]), textarea, select, [tabindex]:not([tabindex='-1'])";

export function openSheet({ title = "", body = null, tall = false, label = "", onClose = null } = {}) {
  const before = document.activeElement;
  const closeBtn = title ? h("button", { class: "p-round sm", type: "button", "aria-label": "Close", onclick: () => close() }, icon("close", { size: 16 })) : null;
  const head = h("div", { class: "p-sheet-head" },
    h("div", { class: "p-grab", "aria-hidden": "true" }),
    title ? h("div", { class: "p-sheet-title" }, h("span", { class: "p-sheet-gap" }), h("h2", { text: title }), closeBtn) : null);
  const sheet = h("div", { class: `p-sheet${tall ? " tall" : ""}`, role: "dialog", "aria-modal": "true", "aria-label": label || title || "Sheet" },
    head, h("div", { class: "p-sheet-body" }, body));
  const scrim = h("div", { class: "p-scrim", onclick: () => close() });
  const el = h("div", { class: "p-sheet-layer" }, scrim, sheet);
  // A tap in the sheet is not a tap on the page under it ("a click outside closes it" handlers).
  el.addEventListener("click", (event) => event.stopPropagation());
  // Going to another page (a link, the back gesture) takes the sheet away with the page.
  window.addEventListener("hashchange", close);
  let closed = false;

  function close() {
    if (closed) return;
    closed = true;
    document.removeEventListener("keydown", onKey, true);
    window.removeEventListener("hashchange", close);
    el.classList.add("closing");
    setTimeout(() => el.remove(), CLOSE_MS);
    if (before?.isConnected) before.focus?.();
    onClose?.();
  }

  function onKey(event) {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close();
      return;
    }
    if (event.key !== "Tab") return;
    const items = [...sheet.querySelectorAll(FOCUSABLE)].filter((n) => !n.hidden && !n.closest("[hidden]"));
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  // Drag the top of the sheet down to close it.
  let startY = null;
  let moved = 0;
  head.addEventListener("pointerdown", (event) => {
    if (event.target.closest("button")) return;
    startY = event.clientY;
    moved = 0;
    sheet.classList.add("dragging");
    head.setPointerCapture?.(event.pointerId);
  });
  head.addEventListener("pointermove", (event) => {
    if (startY === null) return;
    moved = Math.max(0, event.clientY - startY);
    sheet.style.transform = `translateY(${moved}px)`;
  });
  const drop = () => {
    if (startY === null) return;
    startY = null;
    sheet.classList.remove("dragging");
    sheet.style.transform = "";
    if (moved > DRAG_CLOSE) close();
  };
  head.addEventListener("pointerup", drop);
  head.addEventListener("pointercancel", drop);

  document.addEventListener("keydown", onKey, true);
  (document.querySelector("#app") ?? document.body).append(el);
  queueMicrotask(() => (sheet.querySelector("input, textarea") ?? closeBtn ?? sheet.querySelector(FOCUSABLE))?.focus?.());
  return { el, close };
}
