/** First run: pick a Vault (required), a model (can wait), and say a little
 *  about your work (optional; it becomes your first memory lines). */

import { api } from "../api.js";
import { h } from "../dom.js";
import * as store from "../store.js";
import { errorLine } from "../ui.js";
import { modelPicker, vaultPicker } from "./pickers.js";

export function renderWelcome({ onDone }) {
  const boot = store.state.boot ?? {};
  let vault = boot.vault ?? null;
  let model = boot.model ?? null;

  const vaultNum = h("span", { class: "stepnum", text: "1" });
  const modelNum = h("span", { class: "stepnum", text: "2" });
  const workNum = h("span", { class: "stepnum", text: "3" });
  const work = h("textarea", { class: "input welcome-work", rows: "3", "aria-label": "About your work",
    placeholder: "I run the office at a small electrical firm. A callout is an unplanned visit to a customer, billed by the hour.",
    oninput: () => workNum.classList.toggle("done", Boolean(work.value.trim())) });
  const modelLater = h("p", { class: "sub", style: { marginTop: "8px" }, text: "You can also add one later in Settings." });
  const start = h("button", { class: "btn primary", type: "button", text: "Start" });
  const errorSlot = h("div");

  const mark = () => {
    vaultNum.classList.toggle("done", Boolean(vault));
    modelNum.classList.toggle("done", Boolean(model));
    modelLater.hidden = Boolean(model);
    start.disabled = !vault;
  };

  start.addEventListener("click", async () => {
    start.disabled = true;
    errorSlot.replaceChildren();
    try {
      if (work.value.trim()) {
        // Your first memory lines. A line that does not pass the checks is left out, never a reason to stop.
        await api.post("/api/memory/welcome", { text: work.value }).catch(() => null);
      }
      await api.post("/api/setup/done");
      await onDone?.();
    } catch (error) {
      errorSlot.replaceChildren(errorLine(error.message));
      start.disabled = false;
    }
  });

  const el = h("section", { class: "welcome" }, h("div", { class: "wcard fade" },
    h("i", { class: "mark", "aria-hidden": "true" }),
    h("h1", { class: "title", text: "Welcome to Project Athena" }),
    h("p", { class: "lede", text: "Two choices and you are ready. The third is up to you." }),
    h("div", { class: "card steps" },
      h("div", { class: "steprow" }, vaultNum, h("div", null,
        h("h2", { text: "Your Vault" }),
        h("p", { class: "sub", style: { margin: 0 }, text: "The folder Athena can read and write." }),
        vaultPicker({ current: vault, onChosen: (v) => { vault = v; mark(); } }),
      )),
      h("div", { class: "steprow" }, modelNum, h("div", null,
        h("h2", { text: "A model" }),
        h("p", { class: "sub", style: { margin: 0 }, text: "On this computer, on your network, or a cloud provider." }),
        modelPicker({ current: model, onSaved: (m) => { model = m; mark(); } }),
        modelLater,
      )),
      h("div", { class: "steprow" }, workNum, h("div", { class: "grow" },
        h("h2", { text: "About your work" }),
        h("p", { class: "sub", style: { margin: 0 }, text: "Optional. What you do, and words your work uses. Athena keeps it in Memory." }),
        work,
      )),
    ),
    errorSlot,
    h("div", { class: "actions" }, start),
  ));
  mark();
  return { el };
}
