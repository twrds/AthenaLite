/**
 * The Mail page's own icons, drawn on the same 24 px grid and stroke as
 * icons.js (the shapes come from the design mockup). Anything icons.js
 * already has is drawn by it.
 */

import { ICONS, icon } from "../../icons.js";

const SVG_NS = "http://www.w3.org/2000/svg";

const MAIL_ICONS = {
  pen: '<path d="M4 20h4L19 9l-4-4L4 16z"/>',
  inbox: '<path d="M4 13h4l1.5 3h5L16 13h4M4 13l2.5-8h11l2.5 8v6H4z"/>',
  star: '<path d="m12 4 2.4 5 5.4.7-4 3.7 1 5.4L12 16.3 7.2 18.8l1-5.4-4-3.7 5.4-.7z"/>',
  send: '<path d="M20 4 3 11l7 2 2 7z"/><path d="m10 13 10-9"/>',
  box: '<path d="M3 5h18v4H3zM5 9v10h14V9M10 13h4"/>',
  trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4 4"/>',
  reply: '<path d="M9 7 4 12l5 5M4 12h10a6 6 0 0 1 6 6"/>',
  replyAll: '<path d="M8 7 3 12l5 5M13 7l-5 5 5 5M8 12h6a6 6 0 0 1 6 6"/>',
  forward: '<path d="m15 7 5 5-5 5M20 12H10a6 6 0 0 0-6 6"/>',
  clip: '<path d="m20 11.5-8 8a5 5 0 0 1-7-7l8.5-8.5a3.3 3.3 0 0 1 4.7 4.7L9.7 17.2a1.7 1.7 0 0 1-2.4-2.4L15 7"/>',
  unread: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3.5 6.5 8.5 6.5 8.5-6.5"/><circle cx="19" cy="5" r="2.5"/>',
  download: '<path d="M12 4v12M6 10l6 6 6-6M5 20h14"/>',
  move: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="M10 13h6M13.5 10.5 16 13l-2.5 2.5"/>',
  minus: '<path d="M6 12h12"/>',
  grow: '<path d="M14 4h6v6M10 20H4v-6M20 4l-7 7M4 20l7-7"/>',
  shrink: '<path d="M20 10h-6V4M4 14h6v6M14 10l7-7M10 14l-7 7"/>',
  list: '<path d="M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01" stroke-width="2.2"/>',
  numbered: '<path d="M10 6h10M10 12h10M10 18h10M4 5l1.5-1v5M3.5 14.5a1.5 1.5 0 1 1 2.5 1.2L3.5 19H6"/>',
  quote: '<path d="M5 7h5v5H7c0 2 1 3 3 4M14 7h5v5h-3c0 2 1 3 3 4"/>',
  link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
  eraser: '<path d="M8 20h12M5 15l8-8 5 5-6 6H8z"/>',
  back: '<path d="M15 6 9 12l6 6"/>',
};

/** An icon from icons.js, or one of the Mail icons above. */
export function micon(name, { size = 16, label = "" } = {}) {
  if (ICONS[name] || !MAIL_ICONS[name]) return icon(name, { size, label });
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("class", "i");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  if (label) {
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", label);
  } else {
    svg.setAttribute("aria-hidden", "true");
  }
  // Strings this file wrote itself, never message content.
  svg.innerHTML = MAIL_ICONS[name];
  return svg;
}
