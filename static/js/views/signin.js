/**
 * Sign in on another device (src/devices.py): the six-digit code the computer
 * Project Athena runs on shows under Settings, Other devices, and a name for
 * this device. The key comes back in a cookie this page never sees.
 */

import { api } from "../api.js";
import { h } from "../dom.js";
import { errorLine } from "../ui.js";

export function guessName(agent = globalThis.navigator?.userAgent ?? "") {
  const known = [["iPhone", "iPhone"], ["iPad", "iPad"], ["Android", "Android phone"], ["Macintosh", "Mac"],
    ["Windows", "Windows PC"], ["CrOS", "Chromebook"], ["Linux", "Linux computer"]];
  return known.find(([needle]) => agent.includes(needle))?.[1] ?? "";
}

export function renderSignIn({ onDone }) {
  const code = h("input", {
    class: "input signin-code", type: "text", inputmode: "numeric", autocomplete: "one-time-code", maxlength: "7",
    placeholder: "123456", "aria-label": "Code", pattern: "[0-9 ]*", spellcheck: "false",
  });
  const name = h("input", { class: "input", type: "text", maxlength: "60", value: guessName(), placeholder: "Sam's phone",
    "aria-label": "Name for this device" });
  const button = h("button", { class: "btn primary", type: "submit", text: "Sign in" });
  const problem = h("div", { class: "signin-error" });

  const submit = async (event) => {
    event.preventDefault();
    problem.replaceChildren();
    button.disabled = true;
    try {
      await api.post("/api/devices/signin", { code: code.value.replace(/\D/g, ""), name: name.value });
      await onDone?.();
    } catch (error) {
      problem.replaceChildren(errorLine(error.message));
      code.select();
    } finally {
      button.disabled = false;
    }
  };

  const el = h("section", { class: "view signin", "aria-labelledby": "signin-title" },
    h("form", { class: "signin-card", onsubmit: submit },
      h("i", { class: "mark", "aria-hidden": "true" }),
      h("h1", { id: "signin-title", class: "title", text: "Sign in to Project Athena" }),
      h("p", { class: "lede", text: "On the computer Project Athena runs on, open Settings, Other devices and choose Add a device. Enter the code it shows." }),
      h("label", { class: "signin-field" }, h("span", { text: "Code" }), code),
      h("label", { class: "signin-field" }, h("span", { text: "Name for this device" }), name),
      problem,
      button));
  queueMicrotask(() => code.focus());
  return { el };
}
