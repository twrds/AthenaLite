/**
 * The phone app (mobile/, docs/PLAN-mobile.md stage 5). When this page runs inside it:
 *
 * - a light tap of the haptic engine when a message is sent;
 * - a notification when an answer finishes while the app is in the background (asked for the
 *   first time a message is sent, never out of the blue);
 * - the app lock (Face ID, Touch ID or a fingerprint when the app opens), in Settings;
 * - what other apps shared to Project Athena (stage 6, static/js/phone/share.js);
 * - updating the app itself (stage 7, static/js/phone/settings.js).
 *
 * In a browser each of these does nothing. The page reaches the app through Tauri's bridge,
 * which the app allows only for haptics, notifications, the lock, reading its own settings, shares and
 * updating itself
 * (mobile/src-tauri/capabilities/workspace*.json).
 */

const bridge = () => globalThis.window?.__TAURI_INTERNALS__;

/** True inside the phone app. */
export const inApp = () => typeof bridge()?.invoke === "function";

const call = (command, args) => bridge().invoke(command, args);

/** A light tap, on send. */
export function tap() {
  if (!inApp()) return;
  Promise.resolve(call("plugin:haptics|impact_feedback", { style: "light" })).catch(() => {});
}

const notifications = () => (typeof globalThis.Notification === "function" ? globalThis.Notification : null);

/** Ask once for notifications, when the first message is sent in the app. */
export async function askToNotify() {
  const N = notifications();
  if (!inApp() || !N || N.permission !== "default") return;
  try {
    await N.requestPermission();
  } catch {
    /* asked again next time */
  }
}

/** A notification, only while the app is in the background and only if allowed. */
export function notify(title, body) {
  const N = notifications();
  if (!inApp() || !N || N.permission !== "granted" || !document.hidden) return false;
  new N(title, { body });
  return true;
}

/** A chat stopped running (`live:chats` with running false): say so if the app is in the background. */
export function chatFinished(event, chats = []) {
  if (event?.running !== false || !event.id) return false;
  const chat = chats.find((c) => c.id === event.id);
  return notify("Answer ready", chat?.title ? `In ${chat.title}` : "Open Project Athena to read it.");
}

/** Whether the app lock is on. */
export async function lockOn() {
  if (!inApp()) return false;
  try {
    return Boolean((await call("saved"))?.lock);
  } catch {
    return false;
  }
}

/** Turn the app lock on (after Face ID or a fingerprint says it works) or off. */
export async function setLock(on) {
  if (on) await call("plugin:biometric|authenticate", { reason: "Turn on the app lock", allowDeviceCredential: true });
  await call("set_lock", { on });
}

/**
 * The oldest share from another app, or null: `{id, text, files: [{name, type, size, url}]}`. The
 * files stay on the phone; `url` is where the app serves each one to this page.
 */
export async function pendingShare() {
  if (!inApp()) return null;
  try {
    return (await call("pending_share")) ?? null;
  } catch {
    return null;
  }
}

/** Done with a share (sent on, saved or put aside): the app removes it. */
export async function finishShare(id) {
  if (!inApp() || !id) return;
  try {
    await call("finish_share", { id });
  } catch {
    /* it goes after a day anyway */
  }
}

/**
 * The app itself, `{version, platform, testflight}` (platform "android" or "ios"; testflight when
 * the iPhone app came from TestFlight), or null in a browser.
 */
export async function appInfo() {
  if (!inApp()) return null;
  try {
    const saved = await call("saved");
    return saved?.mobile
      ? { version: String(saved.appVersion ?? ""), platform: String(saved.platform ?? ""), testflight: Boolean(saved.testflight) }
      : null;
  } catch {
    return null;
  }
}

/**
 * Update the app. Android: the app downloads the new version from the computer and Android asks to
 * install it (`{started: true}`), or first asks to let the app install apps (`{allow: true}`).
 * iPhone: TestFlight opens. Throws with the reason when it can't.
 */
export async function updateApp() {
  return (await call("update_app")) ?? {};
}
