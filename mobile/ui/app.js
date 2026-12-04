/**
 * The app's own screens, before the computer's pages open (docs/PLAN-mobile.md, stage 5).
 *
 * - Connect: the computer's address, typed, or from the QR code that Add a device shows on the
 *   computer (the phone's camera opens projectathena://connect?url=...&code=..., and the app
 *   connects and signs in at once).
 * - Sign in: the six-digit code. The computer hands back a key, which the app keeps in the
 *   Keychain or Keystore.
 * - Can't reach: why that may be, and Try again (and again by itself every 10 seconds, and when
 *   the network comes back).
 * - Update: the computer or the app is too old for the other.
 * - Locked: Face ID or a fingerprint, when the app lock is on.
 *
 * Then `open` starts the relay and the window shows the computer's pages.
 */

const RETRY_MS = 10_000;

/** Make an element: h("p", { class: "x", text: "Hi" }, child...). */
export function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props ?? {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "text") el.textContent = value;
    else if (key === "class") el.className = value;
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else el.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children.flat()) if (child !== null && child !== undefined && child !== false) el.append(child);
  return el;
}

/** What a projectathena://connect link holds, or null. */
export function readLink(text) {
  try {
    const link = new URL(text);
    if (link.protocol !== "projectathena:") return null;
    const params = new URLSearchParams(link.search || link.pathname.split("?")[1] || "");
    const url = params.get("url");
    const code = (params.get("code") ?? "").replace(/\D/g, "");
    return url ? { url, code } : null;
  } catch {
    return null;
  }
}

/** The name this phone gets on the computer until it is renamed there. */
export function phoneName(agent = navigator.userAgent) {
  if (/iPad/.test(agent)) return "iPad";
  if (/iPhone|iOS/.test(agent)) return "iPhone";
  if (/Android/.test(agent)) return "Android phone";
  return "Phone";
}

/** "481 516" or "481516" as the six digits. */
export const digits = (text) => String(text ?? "").replace(/\D/g, "").slice(0, 6);

export function createApp({ invoke, root = document.getElementById("screen"), win = window } = {}) {
  let state = { url: "", computer: "", device: "", lock: false, signedIn: false, mobile: false };
  let retry = null;

  const show = (nodes, { center = false } = {}) => {
    clearTimeout(retry);
    retry = null;
    root.className = `screen${center ? " center" : ""}`;
    root.replaceChildren(...nodes.flat().filter(Boolean));
  };
  const busy = (button, on, label) => {
    button.disabled = on;
    if (label) button.textContent = label;
  };
  const computerName = () => state.computer || "your computer";

  async function openWorkspace() {
    show([h("i", { class: "mark big", "aria-hidden": "true" })], { center: true });
    try {
      await invoke("open");
    } catch (error) {
      failed(error);
    }
  }

  /** What to show when connecting or signing in did not work. */
  function failed(error, retryWith = start) {
    const kind = error?.kind ?? "unknown";
    if (kind === "unreachable") return unreachable(retryWith);
    if (kind === "update-computer" || kind === "update-app") return update(error.message, retryWith);
    if (kind === "signin") return state.url ? signIn() : connect();
    return connect(error?.message ?? String(error));
  }

  async function reach(url) {
    const info = await invoke("check", { url });
    state.url = info.url;
    if (info.computer) {
      state.computer = info.computer;
      try {
        await invoke("remember_computer", { computer: info.computer });
      } catch {
        /* only the name on these screens */
      }
    }
    return info;
  }

  function connect(message = "") {
    const input = h("input", { id: "address", type: "url", inputmode: "url", autocomplete: "off", autocapitalize: "off",
      spellcheck: "false", placeholder: "mini.tail1234.ts.net", value: state.url || null });
    const error = h("p", { class: "error", role: "alert", text: message });
    const go = h("button", { class: "btn primary", type: "submit", text: "Continue" });
    const form = h("form", { class: "form", novalidate: true }, h("label", { class: "field" }, "Address", input), error,
      h("div", { class: "actions" }, go));
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      busy(go, true, "Connecting...");
      error.textContent = "";
      try {
        await reach(input.value);
        signIn();
      } catch (failure) {
        busy(go, false, "Continue");
        if (failure?.kind === "unreachable") error.textContent = "Can't reach that address. Check that Tailscale is on, on this phone and on the computer.";
        else if (failure?.kind?.startsWith("update")) update(failure.message, () => connect());
        else error.textContent = failure?.message ?? String(failure);
      }
    });
    show([
      h("i", { class: "mark", "aria-hidden": "true" }),
      h("h1", { text: "Connect to your computer" }),
      h("p", { text: "On the computer, open Project Athena, Settings, Other devices and choose Add a device. Scan the QR code with this phone's camera, or type the address it shows." }),
      form,
    ]);
  }

  function signIn(note = "") {
    const code = h("input", { id: "code", class: "code", type: "text", inputmode: "numeric", autocomplete: "one-time-code",
      maxlength: "7", placeholder: "000 000", "aria-label": "Code" });
    const name = h("input", { id: "name", type: "text", autocomplete: "off", value: state.device || phoneName() });
    const error = h("p", { class: "error", role: "alert" });
    const go = h("button", { class: "btn primary", type: "submit", text: "Sign in" });
    const form = h("form", { class: "form", novalidate: true },
      h("label", { class: "field" }, "Code", code), h("label", { class: "field" }, "This phone's name", name), error,
      h("div", { class: "actions" }, go, h("button", { class: "btn link", type: "button", text: "Use another computer", onclick: useAnother })));
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (digits(code.value).length !== 6) {
        error.textContent = "The code has six digits.";
        return;
      }
      busy(go, true, "Signing in...");
      error.textContent = "";
      try {
        await invoke("sign_in", { url: state.url, code: digits(code.value), name: name.value });
        await openWorkspace();
      } catch (failure) {
        busy(go, false, "Sign in");
        if (failure?.kind === "unreachable" || failure?.kind?.startsWith("update")) failed(failure, () => signIn());
        else error.textContent = failure?.message ?? String(failure);
      }
    });
    show([
      h("i", { class: "mark", "aria-hidden": "true" }),
      h("h1", { text: "Sign in" }),
      note ? h("p", { class: "note", text: note }) : null,
      h("p", { text: `On ${computerName()}, open Settings, Other devices and choose Add a device. Enter the code it shows.` }),
      form,
    ]);
  }

  function unreachable(again = start) {
    const button = h("button", { class: "btn primary", type: "button", text: "Try again" });
    const tryAgain = async () => {
      busy(button, true, "Trying...");
      await again();
    };
    button.addEventListener("click", tryAgain);
    show([
      h("i", { class: "mark", "aria-hidden": "true" }),
      h("h1", { text: `Can't reach ${computerName()}` }),
      h("ul", { class: "reasons" },
        h("li", { text: "Tailscale is off, on this phone or on the computer." }),
        h("li", { text: "The computer is asleep or turned off." }),
        h("li", { text: "Project Athena is not running on the computer." })),
      h("p", { class: "small", text: "Trying again by itself every 10 seconds." }),
      h("div", { class: "actions" }, button, h("button", { class: "btn link", type: "button", text: "Use another computer", onclick: useAnother })),
    ]);
    retry = setTimeout(tryAgain, RETRY_MS);
    win.addEventListener("online", tryAgain, { once: true });
  }

  function update(message, again = start) {
    show([
      h("i", { class: "mark", "aria-hidden": "true" }),
      h("h1", { text: "An update is needed" }),
      h("p", { text: message }),
      h("div", { class: "actions" }, h("button", { class: "btn primary", type: "button", text: "Try again", onclick: () => again() })),
    ]);
  }

  function locked() {
    const error = h("p", { class: "error", role: "alert" });
    const unlock = async () => {
      error.textContent = "";
      try {
        await invoke("plugin:biometric|authenticate", { reason: "Unlock Project Athena", allowDeviceCredential: true });
        await connectSaved();
      } catch (failure) {
        error.textContent = failure?.message ?? "Not unlocked. Try again.";
      }
    };
    show([
      h("i", { class: "mark", "aria-hidden": "true" }),
      h("h1", { text: "Project Athena is locked" }),
      error,
      h("div", { class: "actions" }, h("button", { class: "btn primary", type: "button", text: "Unlock", onclick: unlock })),
    ], { center: true });
    unlock();
  }

  async function useAnother() {
    try {
      await invoke("forget", { computer: true });
    } catch {
      /* start over either way */
    }
    state = { ...state, url: "", computer: "", device: "", signedIn: false };
    connect();
  }

  async function connectSaved() {
    try {
      await reach(state.url);
      await openWorkspace();
    } catch (error) {
      failed(error, connectSaved);
    }
  }

  /** A link from the QR code: connect and sign in at once. */
  async function fromLink(link) {
    show([h("i", { class: "mark big", "aria-hidden": "true" })], { center: true });
    try {
      await invoke("forget", { computer: false });
      await reach(link.url);
    } catch (error) {
      state.url = link.url;
      return failed(error, () => fromLink(link));
    }
    if (link.code.length !== 6) return signIn();
    try {
      await invoke("sign_in", { url: state.url, code: link.code, name: phoneName() });
      await openWorkspace();
    } catch (error) {
      if (error?.kind === "unreachable" || error?.kind?.startsWith("update")) return failed(error, () => fromLink(link));
      signIn(error?.message ?? String(error));
    }
  }

  async function start() {
    state = { ...state, ...(await invoke("saved")) };
    const hash = win.location.hash.replace(/^#/, "");
    if (hash) win.history.replaceState(null, "", win.location.pathname);
    // A QR code link waits in the app until these screens ask for it (it may have opened the app).
    let link = null;
    try {
      link = readLink((await invoke("pending_link")) ?? "");
    } catch {
      /* no link */
    }
    if (link) return fromLink(link);
    if (hash === "signedout") return signIn("This phone was signed out of the computer. Enter a new code to sign in again.");
    if (!state.url) return connect();
    if (!state.signedIn) return signIn();
    if (hash === "unreachable") return unreachable(connectSaved);
    if (state.lock && state.mobile) return locked();
    return connectSaved();
  }

  win.addEventListener("hashchange", () => start());
  return { start, connect, signIn, unreachable, update, locked, get state() { return state; } };
}

if (globalThis.window?.__TAURI__?.core?.invoke) {
  createApp({ invoke: window.__TAURI__.core.invoke }).start();
}
