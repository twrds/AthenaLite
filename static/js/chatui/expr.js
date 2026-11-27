/**
 * A small arithmetic language for the calculator card.
 *
 * The model writes `0.2 + 0.15 * log2(n + 1)`; the page evaluates it as a
 * slider moves. Model output never reaches `eval` or `Function`: this is a
 * hand-written parser over a closed grammar (numbers, the card's own input
 * names, `pi` and `e`, + - * / % ^, parentheses, and the functions listed
 * in FUNCTIONS). Anything else is a parse error, and a card whose formula
 * does not parse is not drawn.
 */

export const FUNCTIONS = {
  ln: [1, Math.log],
  log: [1, Math.log10],
  log10: [1, Math.log10],
  log2: [1, Math.log2],
  exp: [1, Math.exp],
  sqrt: [1, Math.sqrt],
  abs: [1, Math.abs],
  round: [1, Math.round],
  floor: [1, Math.floor],
  ceil: [1, Math.ceil],
  sin: [1, Math.sin],
  cos: [1, Math.cos],
  tan: [1, Math.tan],
  min: [2, Math.min],
  max: [2, Math.max],
  pow: [2, Math.pow],
};
export const CONSTANTS = { pi: Math.PI, e: Math.E };
export const MAX_EXPR = 300;
const MAX_DEPTH = 40;

function tokenize(source) {
  const tokens = [];
  const re = /\s*(?:(\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?)|([A-Za-z_]\w*)|(\*\*|[-+*/%^(),×÷−]))/y;
  let at = 0;
  const text = String(source);
  while (at < text.length) {
    if (/^\s*$/.test(text.slice(at))) break;
    re.lastIndex = at;
    const m = re.exec(text);
    if (!m) throw new Error(`unexpected "${text[at]}"`);
    at = re.lastIndex;
    if (m[1] !== undefined) tokens.push({ t: "num", v: Number(m[1]) });
    else if (m[2] !== undefined) tokens.push({ t: "id", v: m[2] });
    else tokens.push({ t: "op", v: { "**": "^", "×": "*", "÷": "/", "−": "-" }[m[3]] ?? m[3] });
  }
  return tokens;
}

/**
 * Parse to a tree. `names` are the identifiers the formula may use besides
 * the constants; anything else is refused here rather than at evaluation.
 *
 * @returns {object} the tree
 * @throws {Error} with a short reason
 */
export function parseExpr(source, names = []) {
  const text = String(source ?? "");
  if (!text.trim()) throw new Error("empty formula");
  if (text.length > MAX_EXPR) throw new Error("formula too long");
  const tokens = tokenize(text);
  const allowed = new Set(names);
  let i = 0;
  let depth = 0;
  const peek = () => tokens[i];
  const isOp = (v) => tokens[i]?.t === "op" && tokens[i].v === v;
  const expect = (v) => {
    if (!isOp(v)) throw new Error(`expected "${v}"`);
    i += 1;
  };
  const deeper = () => {
    depth += 1;
    if (depth > MAX_DEPTH) throw new Error("formula nested too deeply");
  };

  function expr() {
    deeper();
    let node = term();
    while (isOp("+") || isOp("-")) {
      const op = tokens[i++].v;
      node = { op, a: node, b: term() };
    }
    depth -= 1;
    return node;
  }
  function term() {
    let node = unary();
    while (isOp("*") || isOp("/") || isOp("%")) {
      const op = tokens[i++].v;
      node = { op, a: node, b: unary() };
    }
    return node;
  }
  function unary() {
    if (isOp("-") || isOp("+")) {
      const op = tokens[i++].v;
      deeper();
      const node = unary();
      depth -= 1;
      return op === "-" ? { op: "neg", a: node } : node;
    }
    return power();
  }
  function power() {
    const base = atom();
    if (isOp("^")) {
      i += 1;
      deeper();
      const exponent = unary();
      depth -= 1;
      return { op: "^", a: base, b: exponent };
    }
    return base;
  }
  function atom() {
    const token = peek();
    if (!token) throw new Error("formula ends too early");
    if (token.t === "num") {
      i += 1;
      return { num: token.v };
    }
    if (token.t === "id") {
      i += 1;
      if (isOp("(")) {
        // Own keys only: `in` would also find "constructor" and the rest
        // of Object.prototype, and call them.
        const fn = Object.hasOwn(FUNCTIONS, token.v) ? FUNCTIONS[token.v] : null;
        if (!fn) throw new Error(`unknown function "${token.v}"`);
        i += 1;
        const args = [expr()];
        while (isOp(",")) {
          i += 1;
          args.push(expr());
        }
        expect(")");
        if (args.length !== fn[0]) throw new Error(`${token.v} takes ${fn[0]} argument${fn[0] > 1 ? "s" : ""}`);
        return { fn: token.v, args };
      }
      if (Object.hasOwn(CONSTANTS, token.v)) return { num: CONSTANTS[token.v] };
      if (!allowed.has(token.v)) throw new Error(`unknown name "${token.v}"`);
      return { name: token.v };
    }
    if (isOp("(")) {
      i += 1;
      const node = expr();
      expect(")");
      return node;
    }
    throw new Error(`unexpected "${token.v}"`);
  }

  const tree = expr();
  if (i < tokens.length) throw new Error(`unexpected "${tokens[i].v}"`);
  return tree;
}

/** Evaluate a tree; anything not finite comes back as null. */
export function evaluate(tree, values) {
  const run = (node) => {
    if ("num" in node) return node.num;
    if ("name" in node) return Object.hasOwn(values, node.name) ? Number(values[node.name]) : NaN;
    if ("fn" in node) return FUNCTIONS[node.fn][1](...node.args.map(run));
    const a = run(node.a);
    switch (node.op) {
      case "neg": return -a;
      case "+": return a + run(node.b);
      case "-": return a - run(node.b);
      case "*": return a * run(node.b);
      case "/": return a / run(node.b);
      case "%": return a % run(node.b);
      case "^": return a ** run(node.b);
      default: return NaN;
    }
  };
  const out = run(tree);
  return Number.isFinite(out) ? out : null;
}
