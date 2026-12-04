/** The phone app's own screens (mobile/ui/app.js, docs/PLAN-mobile.md stage 5): Connect, Sign in,
 *  Can't reach, Update and Locked, before the computer's pages open. `invoke` stands in for the app's
 *  Rust commands (mobile/src-tauri/src/lib.rs). */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { JSDOM } from "jsdom";

const html = readFileSync(new URL("../mobile/ui/index.html", import.meta.url), "utf8").replace(/<script[^>]*><\/script>/g, "");
const dom = new JSDOM(html, { url: "tauri://localhost/index.html" });
const { window } = dom;
for (const key of ["window", "document", "Node", "HTMLElement", "Event", "URL", "URLSearchParams"]) {
  Object.defineProperty(globalThis, key, { value: window[key] ?? globalThis[key], configurable: true, writable: true });
}
Object.defineProperty(globalThis, "navigator", { value: window.navigator, configurable: true, writable: true });

const { createApp, readLink, phoneName, digits } = await import("../mobile/ui/app.js");
const root = window.document.getElementById("screen");

let passes = 0;
let failures = 0;
async function test(name, fn) {
  try {
    await fn();
    passes += 1;
    console.log(`  ok   ${name}`);
  } catch (error) {
    failures += 1;
    console.log(`  FAIL ${name}\n       ${error?.stack?.split("\n").slice(0, 3).join("\n       ")}`);
  }
}
const settle = async () => {
  for (let i = 0; i < 5; i++) await new Promise((resolve) => setTimeout(resolve, 2));
};
const text = (node) => (node?.textContent ?? "").replace(/\s+/g, " ").trim();
const $ = (selector) => root.querySelector(selector);
const button = (label) => [...root.querySelectorAll("button")].find((b) => text(b) === label);
const submit = async (form) => {
  form.dispatchEvent(new window.Event("submit", { bubbles: true, cancelable: true }));
  await settle();
};
const type = (input, value) => {
  input.value = value;
};

/** The app's commands, with answers the test sets. */
function fakeApp(answers = {}) {
  const called = [];
  const invoke = async (command, args) => {
    called.push({ command, args });
    const answer = answers[command];
    if (answer instanceof Error || answer?.kind) throw answer;
    return typeof answer === "function" ? answer(args) : answer;
  };
  return { invoke, called };
}
const fail = (kind, message) => ({ kind, message });
const COMPUTER = { url: "https://mini.tail1234.ts.net", version: "0.9.0", computer: "Sam's Mac mini" };
const fresh = { url: "", computer: "", device: "", lock: false, signedIn: false, mobile: true };

function start(answers, hash = "") {
  window.history.replaceState(null, "", `/index.html${hash}`);
  const fake = fakeApp(answers);
  const app = createApp({ invoke: fake.invoke, root, win: window });
  return { ...fake, app };
}

await test("helpers: a projectathena link, this phone's name and the six digits", () => {
  assert.deepEqual(readLink("projectathena://connect?url=https%3A%2F%2Fmini.tail1234.ts.net&code=481%20516"), { url: "https://mini.tail1234.ts.net", code: "481516" });
  assert.equal(readLink("https://mini.tail1234.ts.net"), null);
  assert.equal(readLink("projectathena://connect?code=1"), null);
  assert.equal(readLink("not a link"), null);
  assert.equal(phoneName("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)"), "iPhone");
  assert.equal(phoneName("Mozilla/5.0 (iPad; CPU OS 18_0 like Mac OS X)"), "iPad");
  assert.equal(phoneName("Mozilla/5.0 (Linux; Android 15; Pixel 9)"), "Android phone");
  assert.equal(phoneName("Something else"), "Phone");
  assert.equal(digits("481 516"), "481516");
  assert.equal(digits("48-15-16-99"), "481516");
});

await test("the first start asks for the computer's address", async () => {
  const { app } = start({ saved: fresh });
  await app.start();
  assert.equal(text($("h1")), "Connect to your computer");
  assert.match(text(root), /Settings, Other devices and choose Add a device\. Scan the QR code with this phone's camera, or type the address it shows\./);
  assert.equal($("#address").getAttribute("placeholder"), "mini.tail1234.ts.net");
  assert.equal(text(button("Continue")), "Continue");
});

await test("an address that cannot be reached says why, and stays on Connect", async () => {
  const { app } = start({ saved: fresh, check: fail("unreachable", "Can't reach the computer.") });
  await app.start();
  type($("#address"), "mini.tail1234.ts.net");
  await submit($("form"));
  assert.equal(text($("h1")), "Connect to your computer");
  assert.equal(text($(".error")), "Can't reach that address. Check that Tailscale is on, on this phone and on the computer.");
  assert.equal(button("Continue").disabled, false);
});

await test("a computer that is too old shows Update, and Try again goes back to Connect", async () => {
  const message = "Update Project Athena on the computer. This app needs version 0.9.0 or later.";
  const { app } = start({ saved: fresh, check: fail("update-computer", message) });
  await app.start();
  type($("#address"), "mini.tail1234.ts.net");
  await submit($("form"));
  assert.equal(text($("h1")), "An update is needed");
  assert.match(text(root), /This app needs version 0\.9\.0 or later\./);
  button("Try again").click();
  await settle();
  assert.equal(text($("h1")), "Connect to your computer");
});

await test("a reached computer asks for the code, by its own name, and the code must be six digits", async () => {
  const { app, called } = start({ saved: fresh, check: COMPUTER, remember_computer: null });
  await app.start();
  type($("#address"), "mini.tail1234.ts.net");
  await submit($("form"));
  assert.deepEqual(called.find((c) => c.command === "check").args, { url: "mini.tail1234.ts.net" });
  assert.deepEqual(called.find((c) => c.command === "remember_computer").args, { computer: "Sam's Mac mini" });
  assert.equal(text($("h1")), "Sign in");
  assert.match(text(root), /On Sam's Mac mini, open Settings, Other devices and choose Add a device\. Enter the code it shows\./);
  assert.equal($("#code").getAttribute("inputmode"), "numeric");
  assert.equal($("#code").getAttribute("autocomplete"), "one-time-code");
  type($("#code"), "123");
  await submit($("form"));
  assert.equal(text($(".error")), "The code has six digits.");
  assert.equal(called.some((c) => c.command === "sign_in"), false);
});

await test("signing in sends the code and this phone's name, then opens the computer's pages", async () => {
  const { app, called } = start({ saved: fresh, check: COMPUTER, remember_computer: null, sign_in: { device: { name: "iPhone" } }, open: null });
  await app.start();
  type($("#address"), "mini.tail1234.ts.net");
  await submit($("form"));
  type($("#code"), "481 516");
  type($("#name"), "Sam's iPhone");
  await submit($("form"));
  assert.deepEqual(called.find((c) => c.command === "sign_in").args, { url: COMPUTER.url, code: "481516", name: "Sam's iPhone" });
  assert.equal(called.at(-1).command, "open");
  assert.ok($(".mark.big"));
});

await test("a wrong code says what the computer said and stays on Sign in", async () => {
  const { app } = start({ saved: { ...fresh, url: COMPUTER.url }, sign_in: fail("bad-code", "That code is not right, or it ran out. Make a new one on the computer.") });
  await app.start();
  type($("#code"), "000000");
  await submit($("form"));
  assert.equal(text($("h1")), "Sign in");
  assert.equal(text($(".error")), "That code is not right, or it ran out. Make a new one on the computer.");
  assert.equal(text(button("Sign in")), "Sign in");
});

await test("Use another computer forgets this one and goes back to Connect", async () => {
  const { app, called } = start({ saved: { ...fresh, url: COMPUTER.url, computer: "Sam's Mac mini" }, forget: null });
  await app.start();
  button("Use another computer").click();
  await settle();
  assert.deepEqual(called.find((c) => c.command === "forget").args, { computer: true });
  assert.equal(text($("h1")), "Connect to your computer");
  assert.equal($("#address").value, "");
});

await test("signed in before: the app goes straight to the computer's pages", async () => {
  const { app, called } = start({ saved: { ...fresh, url: COMPUTER.url, signedIn: true }, check: COMPUTER, remember_computer: null, open: null });
  await app.start();
  assert.deepEqual(called.map((c) => c.command), ["saved", "pending_link", "check", "remember_computer", "open"]);
});

await test("with the app lock on, Face ID comes first; a no keeps the app locked", async () => {
  let allow = false;
  const { app, called } = start({
    saved: { ...fresh, url: COMPUTER.url, signedIn: true, lock: true },
    "plugin:biometric|authenticate": () => {
      if (!allow) throw { message: "Face ID was canceled." };
    },
    check: COMPUTER, remember_computer: null, open: null,
  });
  await app.start();
  await settle();
  assert.equal(text($("h1")), "Project Athena is locked");
  assert.deepEqual(called[2], { command: "plugin:biometric|authenticate", args: { reason: "Unlock Project Athena", allowDeviceCredential: true } });
  assert.equal(text($(".error")), "Face ID was canceled.");
  assert.equal(called.some((c) => c.command === "open"), false);
  allow = true;
  button("Unlock").click();
  await settle();
  assert.equal(called.at(-1).command, "open");
});

await test("the lock is only asked for on a phone", async () => {
  const { app, called } = start({ saved: { ...fresh, url: COMPUTER.url, signedIn: true, lock: true, mobile: false }, check: COMPUTER, remember_computer: null, open: null });
  await app.start();
  assert.equal(called.some((c) => c.command.startsWith("plugin:biometric")), false);
  assert.equal(called.at(-1).command, "open");
});

await test("Can't reach lists the reasons, tries again by itself and when the network comes back", async () => {
  let reachable = false;
  const { app, called } = start({
    saved: { ...fresh, url: COMPUTER.url, signedIn: true, computer: "Sam's Mac mini" },
    check: () => {
      if (!reachable) throw fail("unreachable", "Can't reach the computer.");
      return COMPUTER;
    },
    remember_computer: null, open: null,
  });
  await app.start();
  assert.equal(text($("h1")), "Can't reach Sam's Mac mini");
  assert.deepEqual([...root.querySelectorAll(".reasons li")].map(text), [
    "Tailscale is off, on this phone or on the computer.",
    "The computer is asleep or turned off.",
    "Project Athena is not running on the computer.",
  ]);
  assert.equal(text($(".small")), "Trying again by itself every 10 seconds.");
  reachable = true;
  window.dispatchEvent(new window.Event("online"));
  await settle();
  assert.equal(called.at(-1).command, "open");
});

await test("the relay's signedout hash shows Sign in with the reason", async () => {
  const { app } = start({ saved: { ...fresh, url: COMPUTER.url, computer: "Sam's Mac mini" } }, "#signedout");
  await app.start();
  assert.equal(text($("h1")), "Sign in");
  assert.equal(text($(".note")), "This phone was signed out of the computer. Enter a new code to sign in again.");
  assert.equal(window.location.hash, "");
});

await test("the relay's unreachable hash shows Can't reach", async () => {
  const { app } = start({ saved: { ...fresh, url: COMPUTER.url, signedIn: true }, check: fail("unreachable", "x") }, "#unreachable");
  await app.start();
  assert.equal(text($("h1")), "Can't reach your computer");
});

await test("a QR link waiting in the app connects and signs in at once, in place of the old key", async () => {
  const link = "projectathena://connect?url=https%3A%2F%2Fmini.tail1234.ts.net&code=481516";
  const { app, called } = start({ saved: fresh, pending_link: link, forget: null, check: COMPUTER, remember_computer: null, sign_in: { device: { name: "iPhone" } }, open: null },
    "#link");
  await app.start();
  assert.deepEqual(called.map((c) => c.command), ["saved", "pending_link", "forget", "check", "remember_computer", "sign_in", "open"]);
  assert.deepEqual(called[2].args, { computer: false });
  assert.deepEqual(called[3].args, { url: "https://mini.tail1234.ts.net" });
  assert.equal(called[5].args.code, "481516");
  assert.equal(window.location.hash, "");
});

await test("a link that opened the app is read on the first start, with no hash", async () => {
  const link = "projectathena://connect?url=https%3A%2F%2Fmini.tail1234.ts.net&code=481516";
  const { app, called } = start({ saved: { ...fresh, url: "https://old.tail1234.ts.net", signedIn: true }, pending_link: link, forget: null, check: COMPUTER,
    remember_computer: null, sign_in: { device: { name: "iPhone" } }, open: null });
  await app.start();
  assert.equal(called.find((c) => c.command === "sign_in").args.url, COMPUTER.url);
});

await test("no link waiting: the app starts as usual", async () => {
  const { app, called } = start({ saved: fresh, pending_link: null });
  await app.start();
  assert.equal(text($("h1")), "Connect to your computer");
  assert.equal(called.some((c) => c.command === "forget"), false);
});

await test("a QR link with a used code lands on Sign in with what the computer said", async () => {
  const link = "projectathena://connect?url=https%3A%2F%2Fmini.tail1234.ts.net&code=481516";
  const { app } = start({ saved: fresh, pending_link: link, forget: null, check: COMPUTER, remember_computer: null, sign_in: fail("bad-code", "That code is not right, or it ran out.") });
  await app.start();
  assert.equal(text($("h1")), "Sign in");
  assert.equal(text($(".note")), "That code is not right, or it ran out.");
});

await test("the screens' copy keeps to straight quotes and has no em dashes", () => {
  const source = readFileSync(new URL("../mobile/ui/app.js", import.meta.url), "utf8") + readFileSync(new URL("../mobile/ui/index.html", import.meta.url), "utf8");
  assert.doesNotMatch(source, /[—‘’“”]/);
});

console.log(`${passes} passed, ${failures} failed`);
process.exit(failures ? 1 : 0);
