/**
 * "Try it yourself": a slider per input, a formula and the result, live.
 * The formula was checked against the closed grammar in ../expr.js when
 * the block was read; here it is only evaluated.
 */

import { h } from "../../dom.js";
import { evaluate, parseExpr } from "../expr.js";
import { formatValue } from "./chart.js";
import { card } from "./card.js";

function decimals(step) {
  const s = String(step);
  return s.includes(".") ? Math.min(6, s.split(".")[1].length) : 0;
}

export function calc(spec, ctx) {
  const tree = parseExpr(spec.output.expr, spec.inputs.map((v) => v.name));
  const values = Object.fromEntries(spec.inputs.map((v) => [v.name, v.value]));
  const resultValue = h("div", { class: "ui-calc-value" });
  const readouts = {};

  const show = (number, input) => {
    if (number === null) return "-";
    return formatValue(Number(number.toFixed(input ? decimals(input.step) : spec.output.digits)), input ? input.unit : spec.output.unit);
  };

  const update = () => {
    resultValue.textContent = show(evaluate(tree, values), null);
    for (const v of spec.inputs) readouts[v.name].textContent = show(values[v.name], v);
  };

  const rows = spec.inputs.map((v) => {
    const readout = h("span", { class: "ui-calc-current" });
    const slider = h("input", { type: "range", class: "ui-calc-slider", min: String(v.min), max: String(v.max), step: String(v.step), value: String(v.value), "aria-label": v.label });
    slider.value = String(v.value);
    slider.addEventListener("input", () => {
      values[v.name] = Number(slider.value);
      update();
    });
    readouts[v.name] = readout;
    return h(
      "label",
      { class: "ui-calc-input" },
      h("span", { class: "ui-calc-row" }, h("span", { class: "ui-calc-name", text: v.label }), readout),
      slider,
    );
  });

  update();
  return card(spec, ctx, {
    body: [
      h("div", { class: "ui-calc-inputs" }, ...rows),
      h("div", { class: "ui-calc-result", "aria-live": "polite" }, h("div", { class: "ui-calc-label", text: spec.output.label }), resultValue),
    ],
  });
}
