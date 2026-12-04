/**
 * Settings on a phone (docs/PLAN-mobile.md, stage 3): what this device can change, and what it
 * should know. This phone (its name and Sign out), the connection to the computer, Search the
 * web, the look on this phone, Full version and About. The default model is shown: it is
 * changed on the computer, as are the other settings that belong to it.
 *
 * In the phone app, About also has the app's own version, and when the computer says a newer one
 * is out (`/api/session`, `app`), the way to it (stage 7): on Android the computer hands the
 * new app over and Android installs it; on iPhone it is in TestFlight.
 */

import { api } from "../api.js";
import { h } from "../dom.js";
import { icon } from "../icons.js";
import { modelName } from "../modelmenu.js";
import * as native from "../native.js";
import * as store from "../store.js";
import { toast } from "../ui.js";
import { segmented, switchButton } from "./chatsheets.js";
import { computerName, connection } from "./connection.js";
import { chooseLayout } from "./shell.js";

function row(ic, title, { sub = "", value = null, onclick = null } = {}) {
  const inner = [h("span", { class: "p-ic" }, icon(ic, { size: 18 })),
    h("span", { class: "p-tx" }, h("span", { class: "p-t", text: title }), sub ? h("span", { class: "p-s", text: sub }) : null),
    value];
  return onclick ? h("button", { class: "p-row", type: "button", onclick }, inner) : h("div", { class: "p-row" }, inner);
}

const LOOKS = [["light", "Light"], ["dark", "Dark"], ["system", "System"]];

/** True when version `a` ("0.9.2") is newer than `b`. */
export function newer(a, b) {
  const parts = (v) => String(v ?? "").replace(/^v/, "").split(/[-+]/)[0].split(".").map((n) => Number.parseInt(n, 10) || 0);
  const [x, y] = [parts(a), parts(b)];
  for (let i = 0; i < 3; i += 1) {
    if ((x[i] ?? 0) !== (y[i] ?? 0)) return (x[i] ?? 0) > (y[i] ?? 0);
  }
  return false;
}

/**
 * The phone app's row in About: its version, or the way to a newer one. Filled in once the app
 * says what it is; in a browser it stays empty.
 */
function appRow(session) {
  // A placeholder the row takes the place of, so it sits between the rows like the others.
  const slot = h("span", { class: "p-app-slot", hidden: true });
  native.appInfo().then((info) => {
    if (!info) return;
    const latest = session.app?.version;
    const ios = info.platform === "ios";
    // Android: when the release has the Android app. iPhone: when this app came from TestFlight.
    const canUpdate = latest && newer(latest, info.version) && (ios ? info.testflight : info.platform === "android" && session.app.android);
    if (!canUpdate) {
      slot.replaceWith(row("phone", "Phone app", { value: h("span", { class: "p-v", text: info.version }) }));
      return;
    }
    const sub = ios ? "Install it from TestFlight" : `This phone has ${info.version}`;
    const button = row("refresh", `Update the app to ${latest}`, { sub, onclick: async () => {
      const line = button.querySelector(".p-s");
      button.disabled = true;
      if (!ios) line.textContent = "Getting it from the computer...";
      try {
        const done = await native.updateApp();
        if (done.allow) {
          line.textContent = sub;
          toast("Allow Project Athena to install apps, then tap Update again.");
        } else if (!ios) {
          line.textContent = "Android asks you to install it.";
        }
      } catch (error) {
        line.textContent = sub;
        toast(error?.message ?? "The update did not work. Try again.");
      } finally {
        button.disabled = false;
      }
    } });
    button.classList.add("p-update");
    slot.replaceWith(button);
  });
  return slot;
}

export function renderPhoneSettings({ onLayout } = {}) {
  const session = store.state.session ?? {};
  const boot = store.state.boot ?? {};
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
  const setWeb = async (on) => {
    try {
      const prefs = await api.patch("/api/prefs", { chatWeb: on });
      if (store.state.boot) store.state.boot.prefs = { ...(store.state.boot.prefs ?? {}), ...prefs };
    } catch (error) {
      toast(error.message);
    }
  };
  // Inside the phone app: the app lock, read from the app once Settings opens.
  const lockSwitch = native.inApp() ? switchButton(false, async (on) => {
    try {
      await native.setLock(on);
      toast(on ? "The app asks for Face ID or a fingerprint when it opens." : "The app lock is off.");
    } catch (error) {
      lockSwitch.setAttribute("aria-checked", String(!on));
      toast(error?.message ?? "The app lock did not change.");
    }
  }, "App lock") : null;
  if (lockSwitch) native.lockOn().then((on) => lockSwitch.setAttribute("aria-checked", String(on)));
  const model = boot.model;
  const address = (session.host ?? [])[0];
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
        session.remote && address ? row("globe", "Address", { sub: address }) : null,
        row("shield", "Network", { sub: session.remote ? "Your tailnet" : "This computer", value: status })),
      h("div", { class: "p-glabel", text: "Chat" }),
      h("div", { class: "p-grp" },
        row("spark", "Default model", { sub: "Set on the computer",
          value: h("span", { class: "p-v", text: model ? modelName(model) : "None yet" }) }),
        row("globe", "Search the web", { sub: "In new chats",
          value: switchButton(boot.prefs?.chatWeb !== false, setWeb, "Search the web") })),
      h("div", { class: "p-glabel", text: device ? "This phone" : "This screen" }),
      h("div", { class: "p-grp" },
        h("div", { class: "p-row-wrap" }, row("contrast", "Appearance"),
          h("div", { class: "p-row-below" }, segmented(LOOKS, window.__athenaTheme?.get() ?? "system",
            (value) => window.__athenaTheme?.set(value), "Appearance"))),
        lockSwitch ? row("key", "App lock", { sub: "Face ID or a fingerprint when the app opens", value: lockSwitch }) : null),
      h("div", { class: "p-glabel", text: "More" }),
      h("div", { class: "p-grp" },
        row("out", "Full version", { sub: "Agents, Mail, Calendar and the rest", value: icon("chevron", { size: 16 }),
          onclick: () => { chooseLayout("full"); onLayout?.(); } }),
        row("info", "About", { value: h("span", { class: "p-v", text: `Project Athena ${session.version ?? boot.version ?? ""}`.trim() }) }),
        appRow(session)),
      device ? h("button", { class: "p-out", type: "button", text: `Sign out ${device.name}`, onclick: signOut }) : null)));
  const off = store.on("live", () => {
    const now = connection();
    status.replaceChildren(h("span", { class: `p-dot ${now.level}`, "aria-hidden": "true" }), h("span", { text: now.short }));
  });
  return { el, dispose: off };
}
