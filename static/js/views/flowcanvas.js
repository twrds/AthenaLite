/**
 * The workflow canvas: steps where they were put, the links between them, a
 * Request pill linked to the first steps, and a For each task box. Drag empty
 * space to pan, Cmd or Ctrl and scroll to zoom, Fit at the bottom left.
 *
 * Used by the editor (flowedit.js), where it draws with the active tool, and
 * by the run view (workflows.js), read-only with each step's live state.
 *
 * Linking works by dragging (from a step's handle, or anywhere on a step with
 * a link tool) and by keyboard or two clicks: with a link tool, pick the
 * first step, then the second. With For each task, drag a box or pick the
 * steps and press Enter.
 */

import { h } from "../dom.js";
import { icon } from "../icons.js";
import {
  NODE_H, NODE_W, bowed, firstSteps, labelOf, nodeOf, route, stepAt, stepsInside, whenWords,
} from "./flowmodel.js";

const SVG_NS = "http://www.w3.org/2000/svg";
export const LINK_TOOLS = ["then", "when", "back", "pick"];

export const STEP_WORDS = {
  waiting: "Not started",
  working: "Working",
  needs_you: "Needs you",
  done: "Done",
  failed: "Failed",
  skipped: "Skipped",
  stopped: "Stopped",
};

function svg(tag, attrs) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) node.setAttribute(k, String(v));
  return node;
}

/**
 * @param {object} o
 *   model(), agents()       the workflow and the agents, read at each paint
 *   readOnly                no moving, linking or drawing
 *   tool()                  the active tool id (editor)
 *   sel(), select(sel)      what is selected
 *   status(id)              in a run: {status, note, task}
 *   problemOf(id)           the step's first problem, for its mark
 *   onLink(kind, from, to), onMoved(before), onBox(ids), onToolUsed()
 *   snapshot()              the model before a move, for undo
 *   inset()                 how much of the right edge a card covers, for Fit
 *   painted(layer)          after each paint, with the steps drawn (a chat card marks them for its animations)
 *   pageWheel               a plain wheel scrolls the page, not the canvas; ctrl or pinch still zooms (a chat card)
 */
export function createCanvas(o) {
  const view = { pan: { x: 40, y: 20 }, zoom: 1, linkFrom: "", picked: new Set() };
  const lines = svg("g", { class: "wf-lines" });
  const lineSvg = svg("svg", { class: "wf-svg", width: 4000, height: 3000, "aria-hidden": "true" });
  const defs = svg("defs", {});
  const marker = svg("marker", { id: "wf-arrow", viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto-start-reverse" });
  marker.append(svg("path", { d: "M0 1 9 5 0 9z", class: "wf-arrowhead" }));
  defs.append(marker);
  lineSvg.append(defs, lines);
  const layer = h("div", { class: "wf-layer" });
  const world = h("div", { class: "wf-world" }, lineSvg, layer);
  const zoomBar = h("div", { class: "wf-zoom", role: "group", "aria-label": "Zoom" });
  // The empty canvas's words sit over the canvas, not in the world, so they
  // keep a readable width at any zoom and window size.
  const emptyNote = h("div", { class: "wf-empty", hidden: true },
    h("h2", { class: "title", text: "An empty workflow" }),
    h("p", { class: "lede", text: "Press + below to add the first step: one of your agents, or Python." }));
  const el = h("div", { class: `wf-canvas${o.readOnly ? " read" : ""}`, tabindex: "0", "aria-label": "Workflow canvas" }, world, emptyNote, zoomBar);

  const model = () => o.model();
  const agents = () => o.agents?.() ?? [];
  const spot = (id) => model().layout[id] ?? { x: 160, y: 160 };
  const rectOf = (id) => ({ ...spot(id), w: NODE_W, h: NODE_H });
  const selKey = (sel) => (sel ? JSON.stringify(sel) : "");
  const place = () => { world.style.transform = `translate(${view.pan.x}px, ${view.pan.y}px) scale(${view.zoom})`; };

  function tag(sel, kind, text, x, y, label, on) {
    return h("button", {
      class: `wf-tag wf-tag-${kind}${on ? " on" : ""}`, type: "button", "aria-pressed": String(on), "aria-label": label,
      dataset: { sel: JSON.stringify(sel) }, style: { left: `${x}px`, top: `${y}px` },
    }, text ? h("span", { text }) : null);
  }

  function paint(live = null) {
    const m = model();
    place();
    const chosen = selKey(o.sel?.());
    const name = (id) => labelOf(m, id, agents());
    lines.replaceChildren();
    const items = [];
    const path = (d, cls, hit = null) => {
      lines.append(svg("path", { d, class: cls, "marker-end": cls.includes("request") ? null : "url(#wf-arrow)" }));
      if (hit) lines.append(svg("path", { d, class: "wf-hit", "data-sel": JSON.stringify(hit) }));
    };

    emptyNote.hidden = Boolean(m.nodes.length) || Boolean(o.readOnly);

    const each = m.forEach;
    if (each?.nodes.length) {
      const rects = each.nodes.filter((id) => nodeOf(m, id)).map(rectOf);
      if (rects.length) {
        const x0 = Math.min(...rects.map((r) => r.x)) - 24, y0 = Math.min(...rects.map((r) => r.y)) - 44;
        const x1 = Math.max(...rects.map((r) => r.x + r.w)) + 24, y1 = Math.max(...rects.map((r) => r.y + r.h)) + 24;
        const sel = { type: "tasks" };
        const on = chosen === selKey(sel);
        items.push(h("button", {
          class: `wf-box${on ? " on" : ""}`, type: "button", "aria-pressed": String(on), "aria-label": `For each task on ${name(each.list)}'s list`,
          dataset: { sel: JSON.stringify(sel) }, style: { left: `${x0}px`, top: `${y0}px`, width: `${x1 - x0}px`, height: `${y1 - y0}px` },
        }, h("span", { class: "wf-box-label" }, icon("repeat", { size: 13 }), `For each task on ${name(each.list)}'s list`)));
      }
    }

    if (m.nodes.length) {
      const roots = firstSteps(m);
      const rx = Math.min(...m.nodes.map((n) => spot(n.id).x)) - 136;
      const ry = roots.length ? roots.reduce((s, n) => s + spot(n.id).y, 0) / roots.length + NODE_H / 2 : 200;
      const pill = { x: rx, y: ry - 16, w: 100, h: 32 };
      items.push(h("div", { class: "wf-request", style: { left: `${pill.x}px`, top: `${pill.y}px` }, title: "What the workflow is given when it runs" },
        icon("chat", { size: 14 }), h("span", { text: "Request" })));
      for (const n of roots) path(route(pill, rectOf(n.id)).d, "wf-ln wf-ln-request");
    }

    const picked = new Set(m.picks.flatMap((p) => p.nodes.map((to) => `${p.by}>${to}`)));
    for (const e of m.edges) {
      if (!nodeOf(m, e.from) || !nodeOf(m, e.to)) continue;
      const sel = { type: "edge", from: e.from, to: e.to };
      const on = chosen === selKey(sel);
      const r = route(rectOf(e.from), rectOf(e.to));
      const isPick = picked.has(`${e.from}>${e.to}`);
      const off = o.status && ["skipped", "waiting"].includes(o.status(e.to)?.status) && o.status(e.from)?.status === "done";
      path(r.d, `wf-ln${e.when ? " wf-ln-when" : ""}${isPick ? " wf-ln-pick" : ""}${on ? " on" : ""}${off ? " off" : ""}`, sel);
      const words = isPick ? "if picked" : e.when ? whenWords(e).replace(/^when /, "") : "";
      const label = `${isPick ? "Pick one" : e.when ? "Only when" : "Then"}: ${name(e.from)} to ${name(e.to)}${e.when ? `, ${whenWords(e)}` : ""}`;
      items.push(tag(sel, isPick ? "pick" : e.when ? "when" : "then", words, r.mx, r.my, label, on));
    }
    for (const p of m.picks) {
      if (!nodeOf(m, p.by)) continue;
      const r = rectOf(p.by);
      const sel = { type: "pick", from: p.by };
      items.push(tag(sel, "picks", "picks one", r.x + r.w / 2, r.y + r.h + 16, `${name(p.by)} picks one`, chosen === selKey(sel)));
    }
    for (const b of m.sendBack) {
      if (!nodeOf(m, b.node) || !nodeOf(m, b.to)) continue;
      const sel = { type: "back", from: b.node };
      const on = chosen === selKey(sel);
      const r = bowed(rectOf(b.node), rectOf(b.to));
      path(r.d, `wf-ln wf-ln-back${on ? " on" : ""}`, sel);
      const times = b.times === 1 ? "1 time" : `${b.times} times`;
      items.push(tag(sel, "back", `Send back · up to ${times}`, r.mx, r.my, `Send back from ${name(b.node)} to ${name(b.to)}, up to ${times}`, on));
    }
    if (live?.type === "link") path(route(rectOf(live.from), { x: live.x, y: live.y, w: 0, h: 0 }).d, "wf-ln wf-ln-ghost");
    if (live?.type === "lasso") {
      items.push(h("div", { class: "wf-lasso", style: { left: `${Math.min(live.x0, live.x)}px`, top: `${Math.min(live.y0, live.y)}px`,
        width: `${Math.abs(live.x - live.x0)}px`, height: `${Math.abs(live.y - live.y0)}px` } }));
    }

    const tool = o.tool?.() ?? "select";
    for (const n of m.nodes) {
      const s = spot(n.id);
      const sel = o.sel?.();
      const on = sel?.type === "node" && sel.id === n.id;
      const python = n.kind === "python";
      const agentName = agents().find((a) => a.id === n.agentId)?.name ?? "";
      const who = python ? "Runs Python" : agentName || "Nobody yet";
      const state = o.status?.(n.id) ?? null;
      const problem = !state && o.problemOf ? o.problemOf(n.id) : null;
      const marked = view.linkFrom === n.id || view.picked.has(n.id);
      const kindWords = python ? "Python step" : "agent step";
      items.push(h("div", {
        class: `wf-step${on ? " on" : ""}${state ? ` st-${state.status}` : ""}${marked ? " marked" : ""}${live?.over === n.id ? " target" : ""}`,
        role: "button", tabindex: "0", "aria-pressed": String(on),
        "aria-label": `${name(n.id)}, ${kindWords}${python ? "" : `, ${who}`}${state ? `, ${STEP_WORDS[state.status] ?? state.status}` : ""}`,
        dataset: { id: n.id }, style: { left: `${s.x}px`, top: `${s.y}px` },
      },
      h("span", { class: `wf-ava${python ? " py" : ""}`, "aria-hidden": "true" }, python ? h("span", { text: "Py" }) : h("span", { text: (agentName || name(n.id) || "?").slice(0, 1).toUpperCase() })),
      h("span", { class: "wf-step-text" }, h("b", { text: name(n.id) }), h("span", { text: who })),
      problem ? h("span", { class: "wf-warn", text: problem.unlinked ? "Not linked yet" : "Needs a fix" }) : null,
      state ? h("span", { class: "wf-state" }, h("span", { class: `wf-dot d-${state.status}`, "aria-hidden": "true" }),
        h("span", { text: state.task ? `Task ${state.task.index} of ${state.task.total}` : state.note && state.status === "skipped" ? state.note : STEP_WORDS[state.status] ?? state.status })) : null,
      o.readOnly ? null : h("span", { class: "wf-handle", "aria-hidden": "true", title: "Drag to the next step" })));
    }
    layer.replaceChildren(...items);
    el.dataset.tool = tool;
    paintZoom();
    o.painted?.(layer);
  }

  function paintZoom() {
    const at = (z) => zoomAt(z, el.clientWidth / 2, el.clientHeight / 2);
    zoomBar.replaceChildren(
      h("button", { class: "wf-zbtn", type: "button", "aria-label": "Zoom out", title: "Zoom out", onclick: () => at(view.zoom - 0.1) }, icon("dash", { size: 14 })),
      h("button", { class: "wf-zbtn wf-zpct", type: "button", "aria-label": "Zoom to 100%", title: "Zoom to 100%", text: `${Math.round(view.zoom * 100)}%`, onclick: () => at(1) }),
      h("button", { class: "wf-zbtn", type: "button", "aria-label": "Zoom in", title: "Zoom in", onclick: () => at(view.zoom + 0.1) }, icon("plus", { size: 14 })),
      h("button", { class: "wf-zbtn", type: "button", "aria-label": "Fit the workflow", title: "Fit the workflow", text: "Fit", onclick: fit }));
  }

  function zoomAt(z, cx, cy) {
    const next = Math.min(1.8, Math.max(0.35, Math.round(z * 100) / 100));
    view.pan = { x: cx - (cx - view.pan.x) * (next / view.zoom), y: cy - (cy - view.pan.y) * (next / view.zoom) };
    view.zoom = next;
    place();
    paintZoom();
  }

  function fit() {
    const m = model();
    if (!m.nodes.length) return;
    const spots = m.nodes.map((n) => spot(n.id));
    const b = { x0: Math.min(...spots.map((s) => s.x)) - 150, x1: Math.max(...spots.map((s) => s.x)) + NODE_W + 40,
      y0: Math.min(...spots.map((s) => s.y)) - 60, y1: Math.max(...spots.map((s) => s.y)) + NODE_H + 60 };
    const room = el.clientWidth - (o.inset?.() ?? 0), tall = el.clientHeight - 70;
    if (room <= 0 || tall <= 0) return;
    view.zoom = Math.min(1.2, Math.max(0.35, Math.min(room / (b.x1 - b.x0), tall / (b.y1 - b.y0))));
    view.pan = { x: (room - (b.x1 - b.x0) * view.zoom) / 2 - b.x0 * view.zoom, y: Math.max(8, (tall - (b.y1 - b.y0) * view.zoom) / 2) - b.y0 * view.zoom };
    paint();
  }

  /* ---------- Pointer and keys ---------- */

  function toWorld(event) {
    const r = el.getBoundingClientRect();
    return { x: (event.clientX - r.left - view.pan.x) / view.zoom, y: (event.clientY - r.top - view.pan.y) / view.zoom };
  }

  /** A step clicked or pressed with a tool: link two steps, or pick steps for a box. */
  function useOn(id) {
    const tool = o.tool?.() ?? "select";
    if (LINK_TOOLS.includes(tool)) {
      if (view.linkFrom && view.linkFrom !== id) {
        const from = view.linkFrom;
        view.linkFrom = "";
        o.onLink?.(tool, from, id);
      } else {
        view.linkFrom = view.linkFrom === id ? "" : id;
        paint();
      }
      return true;
    }
    if (tool === "each") {
      if (view.picked.has(id)) view.picked.delete(id); else view.picked.add(id);
      paint();
      return true;
    }
    return false;
  }

  let drag = null;
  el.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || event.target.closest?.(".wf-zoom, .wf-tools, .wf-pop, .wf-hintline")) return;
    const step = event.target.closest?.(".wf-step");
    const marked = event.target.closest?.("[data-sel]");
    const at = toWorld(event);
    const tool = o.tool?.() ?? "select";
    if (o.readOnly) {
      if (step) { o.select?.({ type: "node", id: step.dataset.id }); return; }
      drag = { type: "pan", sx: event.clientX, sy: event.clientY, px: view.pan.x, py: view.pan.y, moved: false };
    } else if (step && (LINK_TOOLS.includes(tool) || event.target.closest(".wf-handle"))) {
      drag = { type: "link", kind: LINK_TOOLS.includes(tool) ? tool : "then", from: step.dataset.id, x: at.x, y: at.y, sx: event.clientX, sy: event.clientY, moved: false };
    } else if (step && tool === "each") {
      drag = { type: "tap", id: step.dataset.id };
    } else if (step) {
      const s = spot(step.dataset.id);
      drag = { type: "move", id: step.dataset.id, dx: at.x - s.x, dy: at.y - s.y, moved: false, before: o.snapshot?.() };
      const sel = o.sel?.();
      if (sel?.type !== "node" || sel.id !== step.dataset.id) o.select?.({ type: "node", id: step.dataset.id });
    } else if (tool === "each") {
      drag = { type: "lasso", x0: at.x, y0: at.y, x: at.x, y: at.y };
    } else if (marked && tool === "select") {
      o.select?.(JSON.parse(marked.dataset.sel));
      return;
    } else {
      drag = { type: "pan", sx: event.clientX, sy: event.clientY, px: view.pan.x, py: view.pan.y, moved: false };
      el.classList.add("panning");
    }
    el.setPointerCapture?.(event.pointerId);
  });
  el.addEventListener("pointermove", (event) => {
    if (!drag) return;
    const at = toWorld(event);
    if (drag.type === "move") {
      const x = Math.round(at.x - drag.dx), y = Math.round(at.y - drag.dy);
      const s = spot(drag.id);
      if (!drag.moved && Math.abs(x - s.x) + Math.abs(y - s.y) < 3) return;
      drag.moved = true;
      model().layout[drag.id] = { x, y };
      paint();
    } else if (drag.type === "pan") {
      view.pan = { x: drag.px + event.clientX - drag.sx, y: drag.py + event.clientY - drag.sy };
      drag.moved = drag.moved || Math.abs(event.clientX - drag.sx) + Math.abs(event.clientY - drag.sy) > 3;
      place();
    } else if (drag.type === "link") {
      drag.x = at.x;
      drag.y = at.y;
      drag.moved = drag.moved || Math.abs(event.clientX - drag.sx) + Math.abs(event.clientY - drag.sy) > 3;
      const over = stepAt(model(), at);
      drag.over = over && over !== drag.from ? over : "";
      paint(drag);
    } else if (drag.type === "lasso") {
      drag.x = at.x;
      drag.y = at.y;
      paint(drag);
    }
  });
  const finish = (event) => {
    if (!drag) return;
    const d = drag;
    drag = null;
    el.classList.remove("panning");
    if (d.type === "move") {
      if (d.moved) o.onMoved?.(d.before);
      paint();
    } else if (d.type === "pan") {
      if (!d.moved && o.sel?.()) o.select?.(null);
    } else if (d.type === "tap") {
      useOn(d.id);
    } else if (d.type === "link") {
      if (!d.moved) {
        if (!useOn(d.from)) o.select?.({ type: "node", id: d.from });
        return;
      }
      const to = event.type === "pointerup" ? stepAt(model(), toWorld(event)) : d.over;
      view.linkFrom = "";
      if (to && to !== d.from) o.onLink?.(d.kind, d.from, to);
      else paint();
    } else if (d.type === "lasso") {
      const inside = stepsInside(model(), { x0: d.x0, y0: d.y0, x1: d.x, y1: d.y });
      if (inside.length) o.onBox?.(inside);
      else paint();
    }
  };
  el.addEventListener("pointerup", finish);
  el.addEventListener("pointercancel", finish);
  el.addEventListener("wheel", (event) => {
    if (event.target.closest?.(".wf-pop")) return;
    if (o.pageWheel && !event.ctrlKey && !event.metaKey) return;
    event.preventDefault();
    if (event.ctrlKey || event.metaKey) {
      const r = el.getBoundingClientRect();
      zoomAt(view.zoom * (event.deltaY < 0 ? 1.08 : 0.92), event.clientX - r.left, event.clientY - r.top);
    } else {
      view.pan = { x: view.pan.x - event.deltaX, y: view.pan.y - event.deltaY };
      place();
    }
  }, { passive: false });
  el.addEventListener("keydown", (event) => {
    const step = event.target.closest?.(".wf-step");
    const marked = event.target.closest?.("[data-sel]");
    if (event.key === "Enter" && !step && (o.tool?.() === "each") && view.picked.size) {
      event.preventDefault();
      const ids = [...view.picked];
      view.picked.clear();
      o.onBox?.(ids);
      return;
    }
    if (event.key !== "Enter" && event.key !== " ") return;
    // Tags and the box are buttons: Enter and Space click them, and the click selects.
    if (step && !marked) {
      event.preventDefault();
      if (o.readOnly || !useOn(step.dataset.id)) o.select?.({ type: "node", id: step.dataset.id });
    }
  });
  el.addEventListener("click", (event) => {
    const marked = event.target.closest?.("[data-sel]");
    if (marked && event.detail === 0) o.select?.(JSON.parse(marked.dataset.sel));
  });

  return {
    el,
    paint,
    fit,
    view,
    /** Pending picks: the first step of a link, the steps for a box. */
    reset: () => { view.linkFrom = ""; view.picked.clear(); },
    boxPicked: () => {
      const ids = [...view.picked];
      view.picked.clear();
      if (ids.length) o.onBox?.(ids);
    },
  };
}
