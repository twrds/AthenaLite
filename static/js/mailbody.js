/**
 * A message body as its sender wrote it, without doing what its sender wanted.
 *
 * The server hands over a tree, not markup: `{t, a, c}` nodes made by the
 * mail sanitiser. This file turns that tree into elements with
 * `createElement` and `textContent`. There is no `innerHTML` and no parser
 * anywhere on this path, so there is nothing for markup to be parsed by.
 *
 * The allow-lists below repeat the server's on purpose. A bug in the
 * sanitiser, an older server behind a newer page or an answer changed on the
 * way should not be enough on its own.
 *
 * Remote images never load by themselves. One the sender hosts arrives as
 * `data-remote="3"`, an index and not an address. Loading it points an `<img>`
 * at Project Athena's own server, which fetches it through the network guard, so
 * the page's `img-src 'self'` still holds. Inline `cid:` images load at once:
 * they came inside the message, so showing one asks nobody for anything.
 */

const TAGS = new Set([
  "a", "abbr", "b", "big", "blockquote", "br", "caption", "center", "cite",
  "code", "col", "colgroup", "dd", "del", "div", "dl", "dt", "em", "figcaption",
  "figure", "font", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img",
  "ins", "kbd", "li", "mark", "ol", "p", "pre", "q", "s", "samp", "small",
  "span", "strike", "strong", "sub", "sup", "table", "tbody", "td", "tfoot",
  "th", "thead", "tr", "tt", "u", "ul", "var", "wbr",
]);

const COMMON = new Set(["style", "title", "dir", "lang", "align"]);

const PER_TAG = {
  a: new Set(["href"]),
  img: new Set(["src", "alt", "width", "height", "data-remote", "data-inline"]),
  td: new Set(["colspan", "rowspan", "valign", "bgcolor", "width", "height"]),
  th: new Set(["colspan", "rowspan", "valign", "bgcolor", "width", "height"]),
  table: new Set(["cellpadding", "cellspacing", "border", "bgcolor", "width"]),
  tr: new Set(["valign", "bgcolor"]),
  col: new Set(["span", "width"]),
  colgroup: new Set(["span", "width"]),
  ol: new Set(["start", "type"]),
  font: new Set(["color", "face", "size"]),
  blockquote: new Set(["cite"]),
};

/** Schemes a link may use, checked again on this side. */
const SCHEMES = new Set(["http:", "https:", "mailto:"]);

/** Nesting the renderer will build. Past this it is not a message. */
const MAX_DEPTH = 80;

/** Style text that could reach the network or leave the card. The server
 *  strips these already; this is the second check. */
const BAD_STYLE = /url\s*\(|expression\s*\(|@import|position\s*:\s*(fixed|absolute|sticky)|behavior\s*:|-moz-binding/i;

function safeHref(value) {
  try {
    const url = new URL(value, "https://invalid.example");
    return SCHEMES.has(url.protocol) ? value : null;
  } catch {
    return null;
  }
}

function build(node, context, depth) {
  if (typeof node === "string") return document.createTextNode(node);
  if (!node || typeof node !== "object") return null;

  const tag = String(node.t || "").toLowerCase();
  if (!TAGS.has(tag) || depth > MAX_DEPTH) return null;

  // A blocked image is not drawn as a broken image: that reads as "this
  // message is damaged" rather than "this was not loaded".
  if (tag === "img" && node.a?.["data-remote"] != null && !context.loadRemote) {
    const placeholder = document.createElement("span");
    placeholder.className = "mailhtml-blocked";
    const alt = typeof node.a.alt === "string" ? node.a.alt.trim() : "";
    placeholder.textContent = alt ? `${alt} (image not loaded)` : "Image not loaded";
    return placeholder;
  }

  const element = document.createElement(tag);
  const allowed = PER_TAG[tag] ?? new Set();

  for (const [name, value] of Object.entries(node.a ?? {})) {
    if (!COMMON.has(name) && !allowed.has(name)) continue;
    if (typeof value !== "string") continue;

    if (name === "href") {
      const href = safeHref(value);
      if (!href) continue;
      element.setAttribute("href", href);
      // Away from Project Athena, with no handle back to this page and no referrer.
      element.setAttribute("target", "_blank");
      element.setAttribute("rel", "noopener noreferrer nofollow");
      element.setAttribute("referrerpolicy", "no-referrer");
      // The real address on hover, always: link text in mail is often not where it goes.
      element.setAttribute("title", href);
      continue;
    }
    if (name === "src") {
      // Only a data: image reaches here; the server drops every other src.
      if (value.startsWith("data:image/")) element.setAttribute("src", value);
      continue;
    }
    if (name === "data-inline") {
      if (!/^\d+$/.test(value)) continue;
      element.setAttribute("src", `/api/mail/messages/${encodeURIComponent(context.messageId)}/inline/${value}`);
      element.setAttribute("loading", "lazy");
      continue;
    }
    if (name === "data-remote") {
      // Only reached when loading is on; the blocked case returned above.
      if (!/^\d+$/.test(value)) continue;
      element.setAttribute("src", `/api/mail/messages/${encodeURIComponent(context.messageId)}/remote/${value}`);
      element.setAttribute("loading", "lazy");
      continue;
    }
    if (name === "style" && BAD_STYLE.test(value)) continue;
    element.setAttribute(name, value);
  }

  if (tag === "img") {
    // Nothing a message says about its own size may push the layout around.
    element.classList.add("mailhtml-img");
    element.removeAttribute("width");
    element.removeAttribute("height");
  }

  for (const child of node.c ?? []) {
    const built = build(child, context, depth + 1);
    if (built) element.appendChild(built);
  }
  return element;
}

/**
 * The message body as elements. `doc` is what `/api/mail/messages/{id}`
 * returned under `html`.
 */
export function renderMailHtml(doc, { messageId = "", loadRemote = false } = {}) {
  const root = document.createElement("div");
  root.className = "mailhtml";
  const context = { messageId, loadRemote };
  for (const node of doc?.nodes ?? []) {
    const built = build(node, context, 0);
    if (built) root.appendChild(built);
  }
  if (doc?.truncated) {
    const note = document.createElement("p");
    note.className = "mailhtml-note";
    note.textContent = "This message is too large to show whole. The rest is on the server.";
    root.appendChild(note);
  }
  return root;
}

/**
 * The bar above a message whose images were not loaded, with the button that
 * loads them. Null when there is nothing to say.
 */
export function remoteBar(doc, { loaded, onLoad }) {
  const blocked = Number(doc?.blocked ?? 0);
  const pixels = Number(doc?.pixels ?? 0);
  if (!blocked && !pixels) return null;

  const bar = document.createElement("div");
  bar.className = loaded ? "mailbar loaded" : "mailbar";

  const text = document.createElement("span");
  text.className = "mailbar-text";
  if (loaded) {
    text.textContent = pixels
      ? `Images loaded through Project Athena. ${pixels} tracking pixel${pixels === 1 ? "" : "s"} removed.`
      : "Images loaded through Project Athena.";
  } else {
    const parts = [];
    if (blocked) parts.push(`${blocked} image${blocked === 1 ? "" : "s"} not loaded`);
    if (pixels) parts.push(`${pixels} tracking pixel${pixels === 1 ? "" : "s"} removed`);
    text.textContent = `${parts.join(", ")}.`;
  }
  bar.append(text);

  if (!loaded && blocked) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn sm";
    button.textContent = "Show images";
    button.title = "Loading them tells the sender you opened this.";
    button.addEventListener("click", onLoad);
    bar.append(button);
  }
  return bar;
}
