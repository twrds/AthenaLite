/**
 * The workflow editor's model: a saved workflow as something the canvas can
 * draw and change, and back again as exactly what `PATCH /api/workflows/<id>`
 * takes (src/workflows.py). Pure: every function reads or changes only the
 * model it is given, and the page repaints after each one.
 *
 * The graph keeps the server's shape: nodes, edges (with `when`), sendBack,
 * picks, forEach and layout. Order is never stored: stages are the layers of
 * the edges, the same as the engine reads them.
 */

export const NODE_W = 200;
export const NODE_H = 64;
const STAGE_GAP = 280;
const ROW_GAP = 120;

/** What "What to do" can insert, as the chips name them (src/workflows.py INSERTS). */
export const INSERTS = [
  ["request", "The request"],
  ["previous", "The previous answer"],
  ["feedback", "Feedback when sent back"],
  ["folder", "The run folder"],
  ["date", "Today's date"],
  ["item", "The current task"],
];
export const DECISION = "decision";
export const DECISION_WORDS = ["accept", "again"];
export const DEFAULT_TIMES = 2;
export const DEFAULT_TASKS = 10;
export const PYTHON_START = 'import json\n\ngiven = json.load(open("workflow.json"))\nprint(given["request"])\n';

export function insertName(name) {
  return INSERTS.find(([key]) => key === name)?.[1] ?? name;
}

let counter = 0;
export function freshId() {
  counter += 1;
  return `s${Date.now().toString(36)}${counter}`;
}

const clone = (value) => JSON.parse(JSON.stringify(value));

/* ---------- Loading ---------- */

export function blankModel() {
  return fromWorkflow({ id: "", name: "", description: "", enabled: true, graph: { nodes: [], edges: [] } });
}

/** A workflow as `GET /api/workflows/<id>` gives it, as the editor's model. */
export function fromWorkflow(flow) {
  const graph = clone(flow.graph ?? { nodes: [], edges: [] });
  const model = {
    id: flow.id ?? "",
    name: flow.name ?? "",
    description: flow.description ?? "",
    enabled: flow.enabled !== false,
    nodes: (graph.nodes ?? []).map((n) => ({ ...n, kind: n.kind === "python" ? "python" : "agent" })),
    edges: (graph.edges ?? []).map((e) => ({ ...e })),
    sendBack: (graph.sendBack ?? []).map((b) => ({ ...b })),
    picks: (graph.picks ?? []).map((p) => ({ by: p.by, nodes: [...p.nodes] })),
    forEach: graph.forEach ? { ...graph.forEach, nodes: [...graph.forEach.nodes] } : null,
    layout: {},
  };
  model.layout = withLayout(model, graph.layout ?? {});
  return model;
}

/** Stages: a step's stage is one past its latest input. */
export function layers(model) {
  const ids = model.nodes.map((n) => n.id);
  const incoming = new Map(ids.map((id) => [id, new Set()]));
  for (const e of model.edges) if (incoming.has(e.to) && incoming.has(e.from)) incoming.get(e.to).add(e.from);
  const level = new Map();
  const remaining = new Set(ids);
  while (remaining.size) {
    const ready = ids.filter((id) => remaining.has(id) && [...incoming.get(id)].every((p) => level.has(p)));
    if (!ready.length) break;
    for (const id of ready) {
      level.set(id, Math.max(-1, ...[...incoming.get(id)].map((p) => level.get(p))) + 1);
      remaining.delete(id);
    }
  }
  const out = [];
  for (const id of ids) {
    if (!level.has(id)) continue;
    (out[level.get(id)] ??= []).push(id);
  }
  return out.filter(Boolean);
}

/** Where every step sits: its saved spot, else one column per stage. */
export function withLayout(model, saved = {}) {
  const out = {};
  const stages = layers(model);
  const tallest = Math.max(1, ...stages.map((s) => s.length));
  stages.forEach((ids, column) => {
    const top = 120 + ((tallest - ids.length) * ROW_GAP) / 2;
    ids.forEach((id, row) => {
      const spot = saved[id];
      out[id] = spot && Number.isFinite(spot.x) && Number.isFinite(spot.y) ? { x: spot.x, y: spot.y } : { x: 160 + column * STAGE_GAP, y: top + row * ROW_GAP };
    });
  });
  for (const n of model.nodes) if (!out[n.id]) out[n.id] = saved[n.id] ? { ...saved[n.id] } : { x: 160, y: 120 };
  return out;
}

/* ---------- Reading ---------- */

export function nodeOf(model, id) {
  return model.nodes.find((n) => n.id === id) ?? null;
}

export function labelOf(model, id, agents = []) {
  const node = nodeOf(model, id);
  if (!node) return id;
  if (node.label) return node.label;
  if (node.kind === "python") return "Python";
  return agents.find((a) => a.id === node.agentId)?.name || "Step";
}

/** Whether `to` can be reached from `from` along the links. */
export function reaches(model, from, to) {
  const seen = new Set([from]);
  const todo = [from];
  while (todo.length) {
    const at = todo.pop();
    if (at === to) return true;
    for (const e of model.edges) if (e.from === at && !seen.has(e.to)) { seen.add(e.to); todo.push(e.to); }
  }
  return false;
}

/** Steps nothing links into: they are handed the request. */
export function firstSteps(model) {
  return model.nodes.filter((n) => !model.edges.some((e) => e.to === n.id));
}

export function fieldsOf(node) {
  return { ...(node?.answer?.fields ?? {}) };
}

/** Answer fields that hold a choice of words: [{name, words}]. */
export function choicesOf(node) {
  return Object.entries(fieldsOf(node)).filter(([, kind]) => Array.isArray(kind)).map(([name, words]) => ({ name, words }));
}

export function hasDecision(node) {
  return DECISION in fieldsOf(node);
}

/** "always", "when kind is data", "otherwise", "when it succeeds". */
export function whenWords(edge) {
  const w = edge.when;
  if (!w) return "always";
  if (w.otherwise) return "otherwise";
  if ("ok" in w) return w.ok ? "when it succeeds" : "when it fails";
  if (w.field && w.is !== "" && w.is !== undefined) {
    return `when ${w.field.replace(/_/g, " ")} is ${w.is === true ? "yes" : w.is === false ? "no" : w.is}`;
  }
  return "only when...";
}

/** The step in front of the box: the one that writes the list. */
export function listOwners(model, group) {
  const inside = new Set(group);
  return [...new Set(model.edges.filter((e) => inside.has(e.to) && !inside.has(e.from)).map((e) => e.from))];
}

/* ---------- Changing ---------- */

export function addStep(model, { kind = "agent", agentId = "", label = "", at = { x: 200, y: 200 } } = {}) {
  const id = freshId();
  const node = kind === "python"
    ? { id, kind: "python", label: label || "Python", code: PYTHON_START, timeout: 60 }
    : { id, kind: "agent", agentId, label, prompt: "{{request}}" };
  model.nodes.push(node);
  model.layout[id] = { x: Math.round(at.x), y: Math.round(at.y) };
  return node;
}

export function duplicateStep(model, id) {
  const node = nodeOf(model, id);
  if (!node) return null;
  const copy = { ...clone(node), id: freshId(), label: node.label ? `${node.label} copy` : "" };
  model.nodes.push(copy);
  const spot = model.layout[id] ?? { x: 200, y: 200 };
  model.layout[copy.id] = { x: spot.x + 32, y: spot.y + NODE_H + 40 };
  return copy;
}

export function removeStep(model, id) {
  model.nodes = model.nodes.filter((n) => n.id !== id);
  model.edges = model.edges.filter((e) => e.from !== id && e.to !== id);
  model.sendBack = model.sendBack.filter((b) => b.node !== id && b.to !== id);
  model.picks = model.picks.map((p) => ({ ...p, nodes: p.nodes.filter((n) => n !== id) })).filter((p) => p.by !== id && p.nodes.length);
  if (model.forEach) {
    model.forEach.nodes = model.forEach.nodes.filter((n) => n !== id);
    if (model.forEach.list === id || !model.forEach.nodes.length) model.forEach = null;
  }
  delete model.layout[id];
}

function addDecision(node) {
  if (!node || node.kind === "python" || hasDecision(node)) return false;
  node.answer = { fields: { ...fieldsOf(node), [DECISION]: [...DECISION_WORDS], ...(fieldsOf(node).reason ? {} : { reason: "text" }) } };
  return true;
}

/**
 * A link drawn from one step to another, by tool:
 *   then, when   a link (with an empty case for `when`); one that would go
 *                round in a circle becomes a send back instead
 *   back         a send back; drawn forward it becomes a link
 *   pick         the step chooses one of the steps it is drawn to
 * Returns what was made: {made, turned, addedDecision}.
 */
export function connect(model, kind, from, to) {
  if (from === to || !nodeOf(model, from) || !nodeOf(model, to)) return { made: "nothing" };
  if (kind === "back") {
    if (!reaches(model, to, from)) return { ...connect(model, "then", from, to), turned: "forward" };
    return sendBack(model, from, to);
  }
  if (reaches(model, to, from)) return { ...sendBack(model, from, to), turned: "backward" };
  let edge = model.edges.find((e) => e.from === from && e.to === to);
  if (!edge) { edge = { from, to }; model.edges.push(edge); }
  if (kind === "pick") {
    delete edge.when;
    let pick = model.picks.find((p) => p.by === from);
    if (!pick) { pick = { by: from, nodes: [] }; model.picks.push(pick); }
    if (!pick.nodes.includes(to)) pick.nodes.push(to);
    return { made: "pick", from, to };
  }
  if (kind === "when" && !edge.when) edge.when = { field: "", is: "" };
  return { made: "edge", from, to };
}

function sendBack(model, from, to) {
  const addedDecision = addDecision(nodeOf(model, from));
  model.sendBack = model.sendBack.filter((b) => b.node !== from);
  model.sendBack.push({ node: from, to, times: DEFAULT_TIMES });
  return { made: "back", from, to, addedDecision };
}

export function removeEdge(model, from, to) {
  model.edges = model.edges.filter((e) => !(e.from === from && e.to === to));
  for (const pick of model.picks) if (pick.by === from) pick.nodes = pick.nodes.filter((n) => n !== to);
  model.picks = model.picks.filter((p) => p.nodes.length);
}

export function removeSendBack(model, from) {
  model.sendBack = model.sendBack.filter((b) => b.node !== from);
}

export function removePick(model, by) {
  model.picks = model.picks.filter((p) => p.by !== by);
}

/**
 * A box drawn round some steps: they run once for each task on the list the
 * step in front of them writes. Returns {owner, nodes}, or {problem} when
 * the box cannot be made as drawn.
 */
export function boxTasks(model, ids) {
  const group = ids.filter((id) => nodeOf(model, id));
  if (!group.length) return { problem: "Draw the box round at least one step." };
  const owners = listOwners(model, group);
  if (!owners.length) return { problem: "The steps in the box need a step before them that writes the list. Link one first." };
  const most = model.forEach?.most ?? DEFAULT_TASKS;
  model.forEach = { list: owners[0], nodes: group, most };
  return { owner: owners[0], nodes: group };
}

export function removeTasks(model) {
  model.forEach = null;
}

/** Which step a point on the canvas is on, or "". */
export function stepAt(model, point) {
  for (const n of [...model.nodes].reverse()) {
    const s = model.layout[n.id];
    if (s && point.x >= s.x && point.x <= s.x + NODE_W && point.y >= s.y && point.y <= s.y + NODE_H) return n.id;
  }
  return "";
}

/** Steps whose middle is inside a box. */
export function stepsInside(model, box) {
  const x0 = Math.min(box.x0, box.x1), x1 = Math.max(box.x0, box.x1), y0 = Math.min(box.y0, box.y1), y1 = Math.max(box.y0, box.y1);
  return model.nodes.filter((n) => {
    const s = model.layout[n.id];
    const cx = s.x + NODE_W / 2, cy = s.y + NODE_H / 2;
    return cx > x0 && cx < x1 && cy > y0 && cy < y1;
  }).map((n) => n.id);
}

/* ---------- Problems (the same list as src/workflows.py `problems`) ---------- */

const UNKNOWN_INSERT = /\{\{\s*([A-Za-z_][\w.]*)\s*\}\}/g;

export function problemsOf(model, agents = []) {
  if (!model.nodes.length) return [{ id: "", text: "Add a first step with +." }];
  const known = new Map(agents.map((a) => [a.id, a]));
  const name = (id) => labelOf(model, id, agents);
  const out = [];
  for (const n of model.nodes) {
    if (n.kind === "python") {
      if (!String(n.code ?? "").trim()) out.push({ id: n.id, text: `${name(n.id)} needs Python code to run.` });
    } else if (!known.has(n.agentId)) {
      out.push({ id: n.id, text: `${name(n.id)} needs an agent to do it.` });
    } else if (known.get(n.agentId).enabled === false) {
      out.push({ id: n.id, text: `${name(n.id)} uses ${known.get(n.agentId).name}, which is turned off.` });
    }
    if (n.kind === "agent") {
      const wrong = [...new Set([...String(n.prompt ?? "").matchAll(UNKNOWN_INSERT)].map((m) => m[1]).filter((w) => !INSERTS.some(([k]) => k === w)))].sort();
      if (wrong.length) out.push({ id: n.id, text: `${name(n.id)} has ${wrong.map((w) => `{{${w}}}`).join(", ")} in What to do, which nothing fills.` });
    }
    if (model.nodes.length > 1 && !model.edges.some((e) => e.from === n.id || e.to === n.id)) {
      out.push({ id: n.id, text: `${name(n.id)} is not linked to anything yet.`, unlinked: true });
    }
  }
  if (model.nodes.length > 1 && !out.some((p) => p.unlinked) && !connected(model)) {
    out.push({ id: "", text: "The workflow is in two pieces. Link them with a Then." });
  }
  for (const e of model.edges) {
    const w = e.when;
    if (!w || w.otherwise) continue;
    const source = nodeOf(model, e.from);
    if ("ok" in w) {
      if (source.kind !== "python") out.push({ id: e.from, edge: [e.from, e.to], text: `The link from ${name(e.from)} to ${name(e.to)} needs its case: only a Python step succeeds or fails.` });
      continue;
    }
    const kind = fieldsOf(source)[w.field ?? ""];
    if (kind === undefined || w.is === "" || w.is === undefined || (Array.isArray(kind) && !kind.includes(String(w.is)))) {
      out.push({ id: e.from, edge: [e.from, e.to], text: `The link from ${name(e.from)} to ${name(e.to)} needs its case: pick the answer it goes on.` });
    }
  }
  for (const back of model.sendBack) {
    if (!reaches(model, back.to, back.node)) out.push({ id: back.node, text: `${name(back.node)} sends work back to a step that does not come before it.` });
  }
  for (const pick of model.picks) {
    if (pick.nodes.length < 2) out.push({ id: pick.by, text: `${name(pick.by)} picks from one step only. Draw Pick one to a second step.` });
    for (const member of pick.nodes) {
      if (!model.edges.some((e) => e.from === pick.by && e.to === member)) out.push({ id: pick.by, text: `${name(pick.by)} picks ${name(member)} but is not linked to it.` });
    }
  }
  const each = model.forEach;
  if (each) {
    const group = new Set(each.nodes);
    if (group.has(each.list)) out.push({ id: each.list, text: "The step that writes the list must come before the For each task box." });
    for (const e of model.edges) {
      if (group.has(e.to) && !group.has(e.from) && e.from !== each.list) {
        out.push({ id: e.to, text: `${name(e.to)} runs once per task, so only ${name(each.list)} and the steps in the box may link into it.` });
      }
    }
    if (!model.edges.some((e) => e.from === each.list && group.has(e.to))) out.push({ id: each.list, text: `${name(each.list)} writes the list, so link it to the first step in the For each task box.` });
    for (const back of model.sendBack) {
      if (group.has(back.node) !== group.has(back.to)) out.push({ id: back.node, text: `${name(back.node)} sends work back across the For each task box. Keep both steps inside it or outside it.` });
    }
    for (const pick of model.picks) {
      if (pick.nodes.some((m) => group.has(m) !== group.has(pick.by))) out.push({ id: pick.by, text: `${name(pick.by)} picks across the For each task box. Keep the steps it picks on the same side.` });
    }
  }
  return out;
}

function connected(model) {
  if (model.nodes.length < 2) return true;
  const links = new Map(model.nodes.map((n) => [n.id, new Set()]));
  for (const e of model.edges) { links.get(e.from)?.add(e.to); links.get(e.to)?.add(e.from); }
  const seen = new Set([model.nodes[0].id]);
  const todo = [model.nodes[0].id];
  while (todo.length) for (const next of links.get(todo.pop()) ?? []) if (!seen.has(next)) { seen.add(next); todo.push(next); }
  return seen.size === model.nodes.length;
}

/* ---------- Saving ---------- */

/** The graph the server takes, positions included. */
export function graphPayload(model) {
  const graph = {
    nodes: model.nodes.map((n) => {
      const out = { ...n };
      if (out.kind === "python") { delete out.agentId; delete out.prompt; } else { delete out.code; delete out.timeout; delete out.vaultFiles; }
      if (!out.answer || !Object.keys(out.answer.fields ?? {}).length) delete out.answer;
      return out;
    }),
    edges: model.edges.map((e) => ({ from: e.from, to: e.to, ...(e.when ? { when: { ...e.when } } : {}) })),
  };
  if (model.sendBack.length) graph.sendBack = model.sendBack.map(({ node, to, times }) => ({ node, to, times: times ?? DEFAULT_TIMES }));
  const picks = model.picks.filter((p) => p.nodes.length);
  if (picks.length) graph.picks = picks.map((p) => ({ by: p.by, nodes: [...p.nodes] }));
  if (model.forEach) graph.forEach = { list: model.forEach.list, nodes: [...model.forEach.nodes], most: model.forEach.most ?? DEFAULT_TASKS };
  const layout = {};
  for (const n of model.nodes) {
    const spot = model.layout[n.id];
    if (spot) layout[n.id] = { x: Math.round(spot.x), y: Math.round(spot.y) };
  }
  if (Object.keys(layout).length) graph.layout = layout;
  return graph;
}

export function savePayload(model) {
  return { name: model.name.trim(), description: model.description, enabled: model.enabled !== false, graph: graphPayload(model) };
}

/** The parts of the model an undo brings back. */
export function snapshot(model) {
  const { nodes, edges, sendBack, picks, forEach, layout, name, description, enabled } = model;
  return clone({ nodes, edges, sendBack, picks, forEach, layout, name, description, enabled });
}

export function restore(model, snap) {
  Object.assign(model, clone(snap));
}

/* ---------- Drawing ---------- */

/** A link leaves the side of a step that faces the other one. */
export function route(a, b) {
  const ax = a.x + a.w / 2, ay = a.y + a.h / 2, bx = b.x + b.w / 2, by = b.y + b.h / 2;
  const dx = bx - ax, dy = by - ay;
  let x1, y1, x2, y2, c1, c2;
  if (Math.abs(dy) > Math.abs(dx) * 0.6) {
    const down = dy > 0;
    x1 = ax; y1 = down ? a.y + a.h : a.y; x2 = bx; y2 = down ? b.y : b.y + b.h;
    const k = Math.max(30, Math.abs(y2 - y1) / 2) * (down ? 1 : -1);
    c1 = [x1, y1 + k]; c2 = [x2, y2 - k];
  } else {
    const right = dx > 0;
    x1 = right ? a.x + a.w : a.x; y1 = ay; x2 = right ? b.x : b.x + b.w; y2 = by;
    const k = Math.max(30, Math.abs(x2 - x1) / 2) * (right ? 1 : -1);
    c1 = [x1 + k, y1]; c2 = [x2 - k, y2];
  }
  const mx = (x1 + 3 * c1[0] + 3 * c2[0] + x2) / 8, my = (y1 + 3 * c1[1] + 3 * c2[1] + y2) / 8;
  return { d: `M${x1} ${y1} C${c1[0]} ${c1[1]} ${c2[0]} ${c2[1]} ${x2} ${y2}`, mx, my };
}

/** A send back arches over the steps, from the top of the checking step to the top of the one that redoes the work. */
export function bowed(a, b) {
  const x1 = a.x + a.w * 0.5, y1 = a.y, x2 = b.x + b.w * 0.5, y2 = b.y;
  const top = Math.min(y1, y2) - Math.max(56, Math.abs(x2 - x1) * 0.22);
  const d = `M${x1} ${y1} C${x1} ${top} ${x2} ${top} ${x2} ${y2}`;
  return { d, mx: (x1 + x2) / 2, my: (y1 + y2) / 8 + (3 * top) / 4 };
}
