/** Small shared controls: switch, segmented choice, toast, error line. */

import { h } from "./dom.js";

/** A switch. `onChange(next)` may return a promise; the switch is disabled
 *  while it runs and flips back if it throws. */
export function switchEl({ on = false, label, onChange, disabled = false }) {
  const button = h("button", {
    class: "switch", type: "button", role: "switch", "aria-checked": String(Boolean(on)), "aria-label": label,
    disabled: disabled || null,
  });
  button.addEventListener("click", async () => {
    const next = button.getAttribute("aria-checked") !== "true";
    button.setAttribute("aria-checked", String(next));
    button.disabled = true;
    try {
      await onChange?.(next);
    } catch (error) {
      button.setAttribute("aria-checked", String(!next));
      toast(error.message || "That did not work.");
    } finally {
      button.disabled = disabled;
    }
  });
  return button;
}

/** A segmented choice: [{value, label}]. */
export function seg(options, value, onChange, label = "") {
  const group = h("div", { class: "seg", role: "group", "aria-label": label || null });
  for (const option of options) {
    const button = h("button", { type: "button", "aria-pressed": String(option.value === value), text: option.label });
    button.addEventListener("click", () => {
      for (const other of group.children) other.setAttribute("aria-pressed", String(other === button));
      onChange?.(option.value);
    });
    group.append(button);
  }
  return group;
}

let toastTimer = null;

export function toast(message) {
  document.querySelector(".toast")?.remove();
  const node = h("div", { class: "toast", role: "status", text: message });
  document.body.append(node);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => node.remove(), 3200);
  return node;
}

/** A line under a control that says what went wrong. */
export function errorLine(message) {
  return h("div", { class: "error", role: "alert", text: message });
}
