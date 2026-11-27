/**
 * DOM helpers.
 *
 * `h()` builds elements from arguments instead of parsing HTML strings. This
 * app shows text written by language models, so text always arrives as a
 * text node and markup in it stays inert. The one exception, `html`, is only
 * used with strings this code wrote itself (icons).
 */

/**
 * @param {string} tag
 * @param {object|null} props  class, dataset, style, on*, text, html, attributes
 * @param {...(Node|string|number|null|false|Array)} children
 */
export function h(tag, props, ...children) {
  const node = document.createElement(tag);
  if (props) {
    for (const [key, value] of Object.entries(props)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class" || key === "className") node.className = value;
      else if (key === "dataset") Object.assign(node.dataset, value);
      else if (key === "style" && typeof value === "object") Object.assign(node.style, value);
      else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2).toLowerCase(), value);
      else if (key === "text") node.textContent = String(value);
      else if (key === "html") node.innerHTML = value;
      else if (value === true) node.setAttribute(key, "");
      else node.setAttribute(key, String(value));
    }
  }
  append(node, children);
  return node;
}

export function append(parent, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false || child === true) continue;
    parent.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return parent;
}

export function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
  return node;
}

export function mount(node, ...children) {
  clear(node);
  append(node, children);
  return node;
}

export const $ = (selector, scope = document) => scope.querySelector(selector);
export const $$ = (selector, scope = document) => [...scope.querySelectorAll(selector)];

//: Whether this computer shows a 12-hour clock, read once.
const twelveHour = (() => {
  try {
    const cycle = new Intl.DateTimeFormat(undefined, { hour: "numeric" }).resolvedOptions().hourCycle;
    return cycle === "h12" || cycle === "h11";
  } catch {
    return false;
  }
})();

/** "14:32", or "2:32 PM" on a computer set to a 12-hour clock. */
export function clockTime(ms, { hour12 = twelveHour } = {}) {
  return new Date(ms).toLocaleTimeString("en-US", { hour: hour12 ? "numeric" : "2-digit", minute: "2-digit", hour12 });
}

/** "Friday, November 27, 2026, 14:32": a full date and time, for a hover title. */
export function fullDateTime(ms) {
  const date = new Date(ms).toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric", year: "numeric" });
  return `${date}, ${clockTime(ms)}`;
}

/** "Today", "Yesterday", or "Mon, Nov 23". */
export function dayLabel(ms, now = Date.now()) {
  const start = (t) => { const d = new Date(t); return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime(); };
  const days = Math.round((start(now) - start(ms)) / 86_400_000);
  if (days === 0) return "Today";
  if (days === 1) return "Yesterday";
  return new Date(ms).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
}

/** "740 B", "12 KB", "3.4 MB". */
export function bytes(count) {
  const n = Number(count) || 0;
  if (n < 1000) return `${n} B`;
  if (n < 1_000_000) return `${Math.round(n / 1000)} KB`;
  return `${(n / 1_000_000).toFixed(1)} MB`;
}

/** A path shortened for display: the home folder as ~. */
export function tildePath(path) {
  return String(path || "").replace(/^\/Users\/[^/]+/, "~").replace(/^\/home\/[^/]+/, "~").replace(/^[A-Za-z]:\\Users\\[^\\]+/, "~");
}
