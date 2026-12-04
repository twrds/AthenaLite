/**
 * Settings, Other devices: reach this Project Athena from a laptop, phone or
 * tablet over the person's own tailnet (src/remote.py), and the devices that
 * signed in (src/devices.py).
 *
 * On another device the page shows the same, without the controls: only the
 * computer Project Athena runs on changes them. That device can sign itself out.
 */

import { api } from "../api.js";
import { clockTime, dayLabel, h, mount } from "../dom.js";
import { icon } from "../icons.js";
import * as store from "../store.js";
import { errorLine, seg, toast } from "../ui.js";

export const KINDS = [
  { value: "tailscale", label: "Tailscale" },
  { value: "headscale", label: "Headscale" },
];

export function seenText(ms, now = Date.now()) {
  if (!ms) return "Not seen yet";
  if (now - ms < 120_000) return "Active now";
  return `Last seen ${dayLabel(ms, now).toLowerCase()} at ${clockTime(ms)}`;
}

function step(done, title, detail = null) {
  return h("div", { class: `rstep${done ? " done" : ""}` },
    h("span", { class: "rstep-mark", "aria-hidden": "true" }, done ? icon("check", { size: 12 }) : null),
    h("div", { class: "txt" }, h("div", { class: "t", text: title }), detail ? h("div", { class: "s", text: detail }) : null),
    h("span", { class: "sr-only", text: done ? "Done" : "Not done yet" }));
}

/** The steps for the pick, as checked on this computer. */
export function steps(kind, tailscale) {
  const ts = tailscale ?? {};
  const rows = [
    step(Boolean(ts.installed), "Tailscale is installed on this computer",
      ts.installed ? null : "Get it from tailscale.com/download. Headscale uses the same Tailscale app."),
    step(Boolean(ts.running),
      kind === "headscale" ? "Signed in to your Headscale server" : "Signed in to your tailnet",
      ts.running ? null : kind === "headscale"
        ? "Sign in with your server's address: tailscale login --login-server https://your-server"
        : "Open Tailscale and sign in."),
    step(Boolean(ts.dnsName), "This computer has a tailnet name", ts.dnsName || "It shows once Tailscale is signed in."),
  ];
  if (kind === "tailscale") {
    rows.push(step(Boolean(ts.serving?.https), "HTTPS certificates are on for your tailnet",
      ts.serving?.https ? null : "Tailscale's admin page, DNS: turn on MagicDNS and HTTPS Certificates. Turn on below checks it."));
  }
  return rows;
}

function deviceRow(device, { remote, onRemove, onSignOut }) {
  const who = [seenText(device.lastSeen), device.login].filter(Boolean).join(" · ");
  return h("div", { class: "srow device-row" },
    icon("globe"),
    h("div", { class: "txt" },
      h("div", { class: "t" }, device.name, device.current ? h("span", { class: "chip", text: "This device" }) : null),
      h("div", { class: "s", text: who })),
    h("span", { class: "sp" }),
    device.current
      ? h("button", { class: "btn sm", type: "button", text: "Sign out", onclick: onSignOut })
      : remote ? null : h("button", { class: "btn sm ghost", type: "button", text: "Remove", "aria-label": `Remove ${device.name}`, onclick: () => onRemove(device) }));
}

export function devicesSection() {
  const body = h("div");
  const st = { data: null, list: null, code: null, error: "", busy: false, failure: null };
  let tick = 0;
  const remote = store.remote();

  const load = async () => {
    try {
      const [data, list] = await Promise.all([api.get("/api/remote"), api.get("/api/devices")]);
      st.data = data;
      st.list = list.devices;
      if (list.code && !st.code) st.code = list.code;
      st.error = "";
    } catch (error) {
      st.error = error.message;
    }
    render();
  };

  const run = async (work) => {
    st.busy = true;
    st.failure = null;
    render();
    try {
      await work();
    } catch (error) {
      st.failure = { message: error.message, link: error.link ?? "" };
    }
    st.busy = false;
    render();
  };

  const turnOn = () => run(async () => { st.data = await api.post("/api/remote/on", { kind: st.data.kind }); });
  const turnOff = () => run(async () => { st.data = await api.post("/api/remote/off"); });
  const pick = (kind) => run(async () => { st.data = await api.patch("/api/remote", { kind }); });
  const check = () => run(async () => { st.data = await api.get("/api/remote"); });
  const newCode = () => run(async () => { st.code = await api.post("/api/devices/code"); });
  const remove = async (device) => {
    try {
      await api.del(`/api/devices/${encodeURIComponent(device.id)}`);
      toast(`${device.name} is signed out.`);
      await load();
    } catch (error) {
      toast(error.message);
    }
  };
  const signOut = async () => {
    try {
      await api.post("/api/devices/signout");
    } catch {
      /* signed out either way */
    }
    location.reload();
  };

  const codeCard = () => {
    const left = st.code ? Math.max(0, Math.round((st.code.expiresAt - Date.now()) / 1000)) : 0;
    if (!st.code || left <= 0) {
      return h("div", { class: "srow" },
        h("div", { class: "txt" }, h("div", { class: "t", text: "Add a device" }),
          h("div", { class: "s", text: "Open the address on the new device, then enter the code this shows." })),
        h("span", { class: "sp" }),
        h("button", { class: "btn sm", type: "button", text: "Add a device", disabled: st.busy || null, onclick: newCode }));
    }
    const digits = h("div", { class: "device-code" },
      h("div", { class: "faint small", text: "Enter this code on the new device:" }),
      h("div", { class: "code-digits", "aria-label": `Code ${st.code.code.split("").join(" ")}`, text: `${st.code.code.slice(0, 3)} ${st.code.code.slice(3)}` }),
      h("div", { class: "faint small code-left", text: `Works for ${left} more ${left === 1 ? "second" : "seconds"}, for one device.` }),
      st.code.qr ? h("div", { class: "faint small", text: "In the Project Athena phone app, scan the QR code to connect and sign in at once." }) : null);
    if (!st.code.qr) return h("div", { class: "pad" }, digits);
    return h("div", { class: "pad reach-on" },
      h("img", { class: "qr app-qr", alt: "QR code for the Project Athena phone app", src: `data:image/svg+xml;charset=utf-8,${encodeURIComponent(st.code.qr)}` }),
      digits);
  };

  const reachCard = () => {
    const data = st.data;
    const ts = data.tailscale;
    const on = data.on;
    const rows = [];
    rows.push(h("div", { class: "srow" },
      h("div", { class: "txt" }, h("div", { class: "t", text: "Your private network" }),
        h("div", { class: "s", text: "Devices reach this computer over your own tailnet. Nothing goes over the open internet." })),
      h("span", { class: "sp" }),
      remote || on ? h("span", { class: "chip", text: data.kind === "headscale" ? "Headscale" : "Tailscale" })
        : seg(KINDS, data.kind, pick, "Private network")));
    if (!remote && !on) {
      rows.push(h("div", { class: "pad rsteps" }, steps(data.kind, ts),
        h("div", { class: "racts" },
          h("button", { class: "btn primary", type: "button", disabled: st.busy || !ts?.running || null, text: st.busy ? "Turning on..." : "Turn on", onclick: turnOn }),
          h("button", { class: "btn ghost", type: "button", disabled: st.busy || null, text: "Check again", onclick: check }))));
      if (data.kind === "headscale") {
        rows.push(h("div", { class: "pad faint small", text: "Headscale has no certificates, so the address starts with http://. Your tailnet still encrypts it. On a phone, Add to Home Screen opens it like a bookmark, and copy buttons may need a long press." }));
      }
    }
    if (on) {
      rows.push(h("div", { class: "pad reach-on" },
        data.qr ? h("img", { class: "qr", alt: `QR code for ${data.address}`, src: `data:image/svg+xml;charset=utf-8,${encodeURIComponent(data.qr)}` }) : null,
        h("div", { class: "reach-text" },
          h("div", { class: "t", text: "Open this on your other devices" }),
          h("a", { class: "reach-url mono", href: data.address, target: "_blank", rel: "noopener noreferrer", text: data.address }),
          h("div", { class: "s faint small", text: "Scan it with the phone's camera, or type it. Each device signs in once with a code." }),
          remote ? null : h("div", { class: "racts" },
            h("button", { class: "btn sm", type: "button", text: "Copy address", onclick: async () => {
              try {
                await navigator.clipboard.writeText(data.address);
                toast("Address copied.");
              } catch {
                toast(data.address);
              }
            } }),
            h("button", { class: "btn sm ghost", type: "button", disabled: st.busy || null, text: "Turn off", onclick: turnOff })))));
      if (!remote && data.background && !data.background.keepRunning && data.background.available) {
        rows.push(h("div", { class: "pad" }, errorLine("Keep running in the background is off, so other devices find nothing once this window closes. Turn it on in Settings, General.")));
      }
    }
    if (st.failure) {
      rows.push(h("div", { class: "pad" }, errorLine(st.failure.message),
        st.failure.link ? h("a", { class: "btn sm", style: { marginTop: "8px" }, href: st.failure.link, target: "_blank", rel: "noopener noreferrer", text: "Open Tailscale's page" }) : null));
    }
    return h("div", { class: "card" }, rows);
  };

  const render = () => {
    if (st.error) {
      mount(body, errorLine(st.error));
      return;
    }
    if (!st.data) {
      mount(body, h("p", { class: "faint", text: "Loading..." }));
      return;
    }
    const list = st.list ?? [];
    mount(body,
      remote ? h("div", { class: "group" }, h("div", { class: "card host-note" }, h("div", { class: "srow" }, icon("shield"),
        h("div", { class: "txt" }, h("div", { class: "t", text: `You are on ${store.state.session.device?.name || "another device"}` }),
          h("div", { class: "s", text: "These settings belong to the computer Project Athena runs on. You can see them here and change them there." })))))
        : null,
      h("div", { class: "group" }, h("h3", { text: "Reach from other devices" }), reachCard()),
      h("div", { class: "group" }, h("h3", { text: "Devices" }),
        h("div", { class: "card" },
          remote || !st.data.on ? null : codeCard(),
          list.length
            ? list.map((device) => deviceRow(device, { remote, onRemove: remove, onSignOut: signOut }))
            : h("div", { class: "pad faint small", text: st.data.on ? "No other device has signed in yet." : "Turn on remote access first. Then add each device once." }))));
  };

  const off = [store.on("live:devices", () => load()), store.on("live:prefs", (event) => {
    if (!event?.keys || event.keys.includes("remote") || event.keys.includes("keepRunning")) load();
  })];
  tick = setInterval(() => {
    if (st.code && !st.busy) render();
    if (st.code && st.code.expiresAt <= Date.now()) st.code = null;
  }, 1000);
  render();
  load();
  return {
    el: h("section", null, h("h1", { class: "title", style: { fontSize: "26px" }, text: "Other devices" }),
      h("p", { class: "lede", text: "Use this Project Athena from your laptop, phone or tablet, with one chat history." }), body),
    dispose: () => {
      clearInterval(tick);
      for (const fn of off) fn();
    },
  };
}

/** Settings, Privacy: the other devices that reach this Project Athena over the tailnet. */
export function otherDevicesGroup() {
  const wrap = h("div", { class: "group", hidden: true });
  const paint = (data, list) => {
    const on = Boolean(data?.on);
    wrap.hidden = !on && !list.length;
    mount(wrap, h("h3", { text: "Other devices (your tailnet)" }),
      h("div", { class: "card" },
        h("div", { class: "srow" },
          h("div", { class: "txt" },
            h("div", { class: "t", text: on ? `Reachable at ${data.address}` : "Remote access is off" }),
            h("div", { class: "s", text: "Devices you signed in see your chats, notes, Vault and apps, as this computer does. Each one's requests go over your tailnet, never the open internet." })),
          h("span", { class: "sp" }),
          h("a", { class: "btn sm ghost", href: "#/settings/devices", text: "Manage" })),
        list.map((device) => h("div", { class: "srow" }, icon("globe"),
          h("div", { class: "txt" }, h("div", { class: "t", text: device.name }), h("div", { class: "s", text: [seenText(device.lastSeen), device.login].filter(Boolean).join(" · ") }))))));
  };
  Promise.all([api.get("/api/remote"), api.get("/api/devices")])
    .then(([data, list]) => paint(data, list.devices ?? []), () => {});
  return wrap;
}

/** Disables a part of Settings on another device, with the reason as its title. */
export function hostOnly(node) {
  if (!node || !store.remote()) return node;
  node.inert = true;
  node.classList?.add("host-locked");
  node.setAttribute?.("title", "Change this on the computer Project Athena runs on.");
  return node;
}

export function hostNote() {
  return store.remote()
    ? h("div", { class: "card host-note" }, h("div", { class: "srow" }, icon("lock"),
      h("div", { class: "txt" }, h("div", { class: "t", text: "Changed on the computer Project Athena runs on" }),
        h("div", { class: "s", text: "You can see these settings here. Change them on that computer." }))))
    : null;
}
