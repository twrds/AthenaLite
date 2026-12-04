/** Other devices: Settings, Other devices on the computer and on a device, signing in with a code,
 *  keep running in the background, and what another device cannot change. */

import assert from "node:assert/strict";
import { baseState, byText, calls, click, done, goTo, settle, sources, startPage, test, text } from "./_env.mjs";

const NOW = Date.now();
const state = baseState();
let session = { version: "0.1.0", remote: false, signedIn: true, device: null, host: [] };
let tailscale = { installed: true, running: true, state: "Running", dnsName: "mini.tail1234.ts.net", hostName: "mini", tailnet: "sam@example.com", serving: { https: false, http: false } };
let remote = { on: false, kind: "tailscale", hosts: [], url: "", address: "", qr: "", port: 7300, background: { available: true, keepRunning: false, openAtLogin: false } };
let deviceList = [];
let background = { available: true, keepRunning: false, openAtLogin: false };
let turnOnFails = null;
let signInAnswer = null;

const view = () => ({ ...remote, tailscale });
const routes = {
  "GET /api/session": () => session,
  "GET /api/state": () => state,
  "GET /api/prefs": () => state.prefs,
  "GET /api/remote": () => (session.remote ? { ...remote } : view()),
  "PATCH /api/remote": (body) => { remote = { ...remote, kind: body.kind }; return view(); },
  "POST /api/remote/on": () => {
    if (turnOnFails) throw turnOnFails;
    remote = { ...remote, on: true, url: "https://mini.tail1234.ts.net", address: "https://mini.tail1234.ts.net", qr: "<svg xmlns='http://www.w3.org/2000/svg'></svg>",
      hosts: ["mini.tail1234.ts.net", "mini"], background: { ...remote.background, keepRunning: true } };
    tailscale = { ...tailscale, serving: { https: true, http: false } };
    return view();
  },
  "POST /api/remote/off": () => { remote = { ...remote, on: false, url: "", address: "", qr: "" }; return view(); },
  "GET /api/devices": () => ({ devices: deviceList, code: null }),
  "POST /api/devices/code": () => ({ code: "481516", expiresAt: Date.now() + 120_000, seconds: 120,
    link: "projectathena://connect?url=https%3A%2F%2Fmini.tail1234.ts.net&code=481516", qr: "<svg xmlns='http://www.w3.org/2000/svg'></svg>" }),
  "DELETE /api/devices/d2": () => { deviceList = deviceList.filter((d) => d.id !== "d2"); return { ok: true }; },
  "POST /api/devices/signin": (body) => signInAnswer(body),
  "POST /api/devices/signout": () => ({ ok: true }),
  "GET /api/background": () => background,
  "PATCH /api/background": (body) => { background = { ...background, ...body }; return background; },
  "GET /api/egress/summary": () => state.egress,
  "GET /api/egress/log": () => ({ entries: [], ...state.egress }),
  "GET /api/updates": () => ({ status: "current", local: { git: false }, commits: [], packaged: true }),
  "GET /api/endpoints": () => ({ endpoints: [{ id: "e1", label: "Box", provider: "openai-compatible", baseUrl: "http://box.local:8080/v1", kind: "server", host: "box.local", keySaved: false, keyHint: "" }] }),
  "GET /api/chat/models": () => ({ groups: [] }),
  "GET /api/prefs/search-key": () => ({ saved: false }),
  "GET /api/vault/status": () => ({ index: { files: 0 }, graph: { state: "ready", nodes: 0 }, graphModel: "links" }),
  "GET /api/schedules/python": () => ({ installed: true, docker: true, version: "29", image: true, imageName: "project-athena-python:1", wanted: true, mode: "docker", fetching: false, fetchError: "" }),
  "GET /api/chat/sessions": () => ({ sessions: [] }),
  "GET /api/connections": () => ({ connections: [] }),
};

const { document, main } = await startPage({ routes, hash: "#/settings/devices" });
const pane = () => document.querySelector(".spane");

await test("the computer: the steps for Tailscale, checked, and Turn on", () => {
  assert.equal(document.querySelector('.snav [aria-current="page"]').textContent, "Other devices");
  assert.match(text(pane()), /Use this Project Athena from your laptop, phone or tablet, with one chat history\./);
  const steps = [...pane().querySelectorAll(".rstep")].map((s) => [text(s.querySelector(".t")), s.classList.contains("done")]);
  assert.deepEqual(steps, [
    ["Tailscale is installed on this computer", true],
    ["Signed in to your tailnet", true],
    ["This computer has a tailnet name", true],
    ["HTTPS certificates are on for your tailnet", false],
  ]);
  assert.ok(byText(".spane button", "Turn on"));
  assert.match(text(pane()), /Turn on remote access first\. Then add each device once\./);
});

await test("Headscale says what its plain address means", async () => {
  click(byText(".spane .seg button", "Headscale"));
  await settle();
  assert.deepEqual(calls.filter((c) => c.path === "/api/remote" && c.method === "PATCH").map((c) => c.body), [{ kind: "headscale" }]);
  assert.match(text(pane()), /Signed in to your Headscale server/);
  assert.match(text(pane()), /Headscale has no certificates, so the address starts with http:\/\/\. Your tailnet still encrypts it\./);
  assert.ok(!text(pane()).includes("HTTPS certificates are on"));
  click(byText(".spane .seg button", "Tailscale"));
  await settle();
});

await test("a refused Turn on says why and links to Tailscale's page", async () => {
  turnOnFails = { status: 400, kind: "tailscale", message: "Turn on HTTPS certificates for your tailnet in Tailscale's admin page, then try again." };
  click(byText(".spane button", "Turn on"));
  await settle();
  assert.match(text(pane().querySelector(".error")), /Turn on HTTPS certificates for your tailnet/);
  turnOnFails = null;
});

await test("Turn on shows the address and its QR code, then Add a device shows a code", async () => {
  click(byText(".spane button", "Turn on"));
  await settle();
  assert.equal(pane().querySelector(".reach-url").textContent, "https://mini.tail1234.ts.net");
  const qr = pane().querySelector("img.qr");
  assert.ok(qr.getAttribute("src").startsWith("data:image/svg+xml"));
  assert.equal(qr.getAttribute("alt"), "QR code for https://mini.tail1234.ts.net");
  assert.ok(byText(".spane button", "Copy address") && byText(".spane button", "Turn off"));
  assert.match(text(pane()), /No other device has signed in yet\./);
  click(byText(".spane button", "Add a device"));
  await settle();
  assert.equal(text(pane().querySelector(".code-digits")), "481 516");
  assert.match(text(pane()), /Works for 1[12][0-9] more seconds, for one device\./);
  const appQr = pane().querySelector("img.app-qr");
  assert.equal(appQr.getAttribute("alt"), "QR code for the Project Athena phone app");
  assert.ok(appQr.getAttribute("src").startsWith("data:image/svg+xml"));
  assert.match(text(pane()), /In the Project Athena phone app, scan the QR code to connect and sign in at once\./);
});

await test("the device list: each device with when it was last seen, and Remove", async () => {
  deviceList = [
    { id: "d2", name: "Sam's phone", login: "sam@example.com", createdAt: NOW - 86_400_000, lastSeen: NOW - 30_000, current: false },
  ];
  sources.at(-1)?.emit("devices", {});
  await goTo("#/settings/privacy");
  await goTo("#/settings/devices");
  await settle();
  const row = byText(".spane .device-row", "Sam's phone");
  assert.match(text(row), /Active now · sam@example\.com/);
  click(row.querySelector('[aria-label="Remove Sam\'s phone"]'));
  await settle();
  assert.ok(calls.some((c) => c.method === "DELETE" && c.path === "/api/devices/d2"));
  assert.equal(byText(".spane .device-row", "Sam's phone"), null);
});

await test("Privacy lists the other devices", async () => {
  deviceList = [{ id: "d3", name: "Sam's tablet", login: "", createdAt: NOW, lastSeen: NOW - 3 * 3_600_000, current: false }];
  await goTo("#/settings/privacy");
  await settle();
  const group = byText(".spane .group", "Other devices (your tailnet)");
  assert.ok(group);
  assert.match(text(group), /Reachable at https:\/\/mini\.tail1234\.ts\.net/);
  assert.match(text(group), /Sam's tablet/);
});

await test("General: keep running in the background and open at login", async () => {
  await goTo("#/settings/general");
  await settle();
  const group = byText(".spane .group", "When the window closes");
  assert.ok(group && !group.hidden);
  click(group.querySelector('[aria-label="Open at login"]'));
  await settle();
  assert.deepEqual(calls.filter((c) => c.path === "/api/background" && c.method === "PATCH").map((c) => c.body), [{ openAtLogin: true }]);
});

await test("on another device: the settings show, the computer's controls do not", async () => {
  session = { version: "0.1.0", remote: true, signedIn: true, device: { id: "d3", name: "Sam's tablet" }, host: ["mini.tail1234.ts.net"] };
  deviceList = [{ id: "d3", name: "Sam's tablet", login: "", createdAt: NOW, lastSeen: NOW, current: true }];
  location.hash = "#/settings/devices";
  await main.boot();
  await settle();
  assert.match(text(pane()), /You are on Sam's tablet/);
  assert.match(text(pane()), /These settings belong to the computer Project Athena runs on\. You can see them here and change them there\./);
  assert.equal(byText(".spane button", "Turn off"), null);
  assert.equal(byText(".spane button", "Add a device"), null);
  assert.equal(pane().querySelector(".seg"), null);
  const me = byText(".spane .device-row", "Sam's tablet");
  assert.match(text(me), /This device/);
  assert.ok(byText(".spane .device-row button", "Sign out"));
});

await test("on another device: model servers, Docker and updates belong to the computer", async () => {
  await goTo("#/settings/models");
  await settle();
  const servers = byText(".spane .group", "Model servers");
  assert.ok(servers.inert && servers.classList.contains("host-locked"));
  await goTo("#/settings/general");
  await settle();
  assert.equal(byText(".spane button", "Change"), null, "the Vault is chosen on the computer");
  assert.match(text(byText(".spane .group", "Updates")), /Updates are installed on the computer Project Athena runs on\./);
  assert.equal(byText(".spane .group", "When the window closes")?.hidden ?? true, true);
  await goTo("#/settings/connections");
  await settle();
  assert.match(text(pane()), /Changed on the computer Project Athena runs on/);
});

await test("a device that is not signed in gets the sign-in screen, and a wrong code says so", async () => {
  session = { version: "0.1.0", remote: true, signedIn: false, device: null, host: ["mini.tail1234.ts.net"] };
  signInAnswer = () => { throw { status: 400, kind: "bad-code", message: "That code is wrong. Check the code on the computer and try again." }; };
  await main.boot();
  await settle();
  assert.equal(document.title, "Sign in · Project Athena");
  assert.match(text(document.querySelector(".signin")), /On the computer Project Athena runs on, open Settings, Other devices and choose Add a device\. Enter the code it shows\./);
  const code = document.querySelector(".signin-code");
  assert.equal(code.getAttribute("inputmode"), "numeric");
  assert.equal(code.getAttribute("autocomplete"), "one-time-code");
  code.value = "000 000";
  document.querySelector(".signin-card").dispatchEvent(new window.Event("submit", { bubbles: true, cancelable: true }));
  await settle();
  assert.match(text(document.querySelector(".signin-error")), /That code is wrong\./);
});

await test("the right code opens the app", async () => {
  signInAnswer = (body) => {
    session = { version: "0.1.0", remote: true, signedIn: true, device: { id: "d4", name: body.name }, host: [] };
    return { device: { id: "d4", name: body.name } };
  };
  const code = document.querySelector(".signin-code");
  code.value = "481 516";
  document.querySelector('[aria-label="Name for this device"]').value = "Sam's phone";
  document.querySelector(".signin-card").dispatchEvent(new window.Event("submit", { bubbles: true, cancelable: true }));
  await settle(60);
  const sent = calls.filter((c) => c.path === "/api/devices/signin").at(-1).body;
  assert.deepEqual(sent, { code: "481516", name: "Sam's phone" });
  assert.equal(document.querySelector(".signin"), null);
  assert.ok(document.querySelector(".side .nav"));
});

await test("a key removed on the computer brings sign-in back", async () => {
  window.dispatchEvent(new window.Event("athena:signin"));
  await settle();
  assert.ok(document.querySelector(".signin"));
});

await test("the copy has no em dashes or curly quotes", async () => {
  const { readFileSync } = await import("node:fs");
  for (const file of ["devices.js", "signin.js"]) {
    const source = readFileSync(new URL(`../static/js/views/${file}`, import.meta.url), "utf8");
    assert.ok(!/[—‘’“”]/.test(source), file);
  }
});

done();
