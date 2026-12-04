/**
 * A ```widget block: a diagram (SVG) or a small app (HTML with a script)
 * that a model wrote into its answer.
 *
 * It runs in the app kit's sandbox (src/apppage.py, `GET /api/chat/answer-frame`):
 * a frame with `sandbox="allow-scripts"`, no origin, and a policy that lets
 * it reach nothing. The frame's page is the same for every block; the
 * block's HTML is handed to it by message once it says it is ready, and it
 * answers with its height. Nothing the model wrote is ever put into this
 * page.
 *
 * While the answer is still arriving the block is a placeholder, so the
 * frame is made once, when the answer is whole.
 */

import { h } from "../dom.js";
import { placeholder } from "./render.js";

export const MAX_WIDGET = 64 * 1024;
const MIN_HEIGHT = 40;
const MAX_HEIGHT = 2400;

/** The frames made, so a message finds its frame by its window. */
const frames = new Set();
/** The last height of each block, so a block drawn again keeps its place. */
const heights = new Map();

let listening = false;

function theme() {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

function listen() {
  if (listening) return;
  listening = true;
  window.addEventListener("message", (event) => {
    let entry = null;
    for (const item of frames) {
      if (item.frame.contentWindow === event.source) entry = item;
      else if (!item.frame.isConnected && (item.seen || Date.now() - item.at > 60_000)) frames.delete(item);
    }
    if (!entry) return;
    entry.seen = true;
    const m = event.data;
    if (!m || typeof m !== "object") return;
    if (m.type === "athena:ready") {
      event.source.postMessage({ type: "athena:widget", html: entry.html }, "*");
    } else if (m.type === "athena:size" && Number.isFinite(m.height)) {
      const height = Math.min(MAX_HEIGHT, Math.max(MIN_HEIGHT, Math.round(m.height)));
      entry.frame.style.height = `${height}px`;
      heights.set(entry.html, height);
    }
  });
  // Light and dark follow the app.
  new MutationObserver(() => {
    for (const entry of frames) {
      if (entry.frame.isConnected) entry.frame.contentWindow?.postMessage({ type: "athena:theme", theme: theme() }, "*");
      else if (entry.seen) frames.delete(entry);
    }
  }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
}

/** What the block is, for its placeholder and the frame's title. */
export function widgetLabel(source) {
  const s = String(source ?? "");
  if (/<script\b|<input\b|<button\b|<select\b/i.test(s)) return "a small app";
  if (/<svg\b/i.test(s)) return "a diagram";
  return "";
}

/**
 * @param {string} source  the block's body
 * @param {{closed?: boolean, streaming?: boolean}} opts
 */
export function renderWidgetBlock(source, opts = {}) {
  const html = String(source ?? "").trim();
  if (opts.streaming) return placeholder(widgetLabel(html));
  if (!html || html.length > MAX_WIDGET) return unshown(html);
  const label = widgetLabel(html);
  const frame = h("iframe", {
    class: "ui-widget-frame",
    title: label === "a small app" ? "Small app" : label === "a diagram" ? "Diagram" : "Answer card",
    sandbox: "allow-scripts",
    src: `/api/chat/answer-frame?theme=${theme()}`,
    loading: "lazy",
    referrerpolicy: "no-referrer",
  });
  frame.style.height = `${heights.get(html) ?? 160}px`;
  listen();
  frames.add({ frame, html, seen: false, at: Date.now() });
  return h("div", { class: "aicard aicard--widget" }, frame);
}

function unshown(html) {
  return h(
    "details",
    { class: "aicard-fallback" },
    h("summary", { text: html ? "This card is too large to show." : "This card is empty." }),
    html ? h("pre", null, h("code", { text: html.slice(0, 4000) })) : null,
  );
}
