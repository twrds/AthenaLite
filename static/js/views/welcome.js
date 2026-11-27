/** First run: pick a Vault (required) and a model (can wait). */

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
      await api.post("/api/setup/done");
      await onDone?.();
    } catch (error) {
      errorSlot.replaceChildren(errorLine(error.message));
      start.disabled = false;
    }
  });

  const el = h("section", { class: "welcome" }, h("div", { class: "wcard fade" },
    h("i", { class: "mark", "aria-hidden": "true" }),
    h("h1", { class: "title", text: "Welcome to Athena Lite" }),
    h("p", { class: "lede", text: "Two choices and you are ready." }),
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
    ),
    errorSlot,
    h("div", { class: "actions" }, start),
  ));
  mark();
  return { el };
}
