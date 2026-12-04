/**
 * Settings on a phone (docs/PLAN-mobile.md): what this device can change. Stage 1 has this phone
 * (its name and Sign out), the connection to the computer, and Full version; stage 3 adds the
 * default model, web search, the look and the lock. Settings only the computer may change stay
 * on the computer.
 */

import { api } from "../api.js";
import { h } from "../dom.js";
import { icon } from "../icons.js";
import * as store from "../store.js";
import { computerName, connection } from "./connection.js";
import { chooseLayout } from "./shell.js";

function row(ic, title, { sub = "", value = null, onclick = null } = {}) {
  const inner = [h("span", { class: "p-ic" }, icon(ic, { size: 18 })),
    h("span", { class: "p-tx" }, h("span", { class: "p-t", text: title }), sub ? h("span", { class: "p-s", text: sub }) : null),
    value];
  return onclick ? h("button", { class: "p-row", type: "button", onclick }, inner) : h("div", { class: "p-row" }, inner);
}

export function renderPhoneSettings({ onLayout } = {}) {
  const session = store.state.session ?? {};
  const device = session.device;
  const computer = computerName();
  const c = connection();
  const status = h("span", { class: "p-v" }, h("span", { class: `p-dot ${c.level}`, "aria-hidden": "true" }), h("span", { text: c.short }));
  const signOut = async () => {
    try {
      await api.post("/api/devices/signout");
    } catch {
      /* signed out either way */
    }
    location.reload();
  };
  const el = h("section", { class: "view p-settings", "aria-labelledby": "view-title" },
    h("header", { class: "p-top" },
      h("a", { class: "p-round", href: "#/chat", "aria-label": "Close", title: "Close" }, icon("close", { size: 18 })),
      h("h1", { id: "view-title", class: "p-top-title", text: "Settings" }),
      h("span", { class: "p-round-gap" })),
    h("div", { class: "p-scroll" }, h("div", { class: "p-set" },
      h("div", { class: "p-grp" }, h("div", { class: "p-me" },
        h("span", { class: "p-ic big" }, icon(device ? "phone" : "computer", { size: 20 })),
        h("span", { class: "p-tx" }, h("b", { text: device?.name ?? computer }),
          h("span", { class: "p-s", text: device ? `Signed in to ${computer}` : "Project Athena runs here" })))),
      h("div", { class: "p-glabel", text: "Connection" }),
      h("div", { class: "p-grp" },
        row("computer", "Computer", { value: h("span", { class: "p-v", text: computer }) }),
        row("shield", "Network", { sub: session.remote ? "Your tailnet" : "This computer", value: status })),
      h("div", { class: "p-glabel", text: "More" }),
      h("div", { class: "p-grp" },
        row("out", "Full version", { sub: "Agents, Mail, Calendar and the rest", value: icon("chevron", { size: 16 }),
          onclick: () => { chooseLayout("full"); onLayout?.(); } })),
      device ? h("button", { class: "p-out", type: "button", text: `Sign out ${device.name}`, onclick: signOut }) : null)));
  const off = store.on("live", () => {
    const now = connection();
    status.replaceChildren(h("span", { class: `p-dot ${now.level}`, "aria-hidden": "true" }), h("span", { text: now.short }));
  });
  return { el, dispose: off };
}
