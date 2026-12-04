/**
 * Add to the Vault on a phone (docs/PLAN-mobile.md, stage 3): a picture from the camera, photos
 * or any file into the folder you are in, or a new folder or note there.
 *
 * `addSheet({folder, pick(kind), newFolder(), newNote()})`, kind "camera", "photos" or "files".
 */

import { h } from "../dom.js";
import { icon } from "../icons.js";
import { openSheet } from "./sheet.js";

export function addSheet({ folder = "", pick, newFolder, newNote }) {
  let sheet = null;
  const go = (fn) => () => { sheet.close(); fn(); };
  const tile = (ic, name, kind) => h("button", { class: "p-tile", type: "button", onclick: go(() => pick(kind)) }, icon(ic, { size: 24 }), h("span", { text: name }));
  const row = (ic, title, fn) => h("button", { class: "p-row", type: "button", onclick: go(fn) },
    h("span", { class: "p-ic" }, icon(ic, { size: 18 })), h("span", { class: "p-tx" }, h("span", { class: "p-t", text: title })), icon("chevron", { size: 16 }));
  const name = folder ? folder.split("/").pop() : "Vault";
  sheet = openSheet({ title: `Add to ${name}`, body: [
    h("div", { class: "p-tiles" }, tile("camera", "Camera", "camera"), tile("image", "Photos", "photos"), tile("file", "Files", "files")),
    h("div", { class: "p-grp" }, row("folder", "New folder", newFolder), row("note", "New note here", newNote)),
  ] });
  return sheet;
}
