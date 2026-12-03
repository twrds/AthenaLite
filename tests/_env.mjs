/**
 * A browser for the page tests: jsdom with the real index.html and theme.js,
 * a fake server (`routes`), and a stand-in EventSource the test can push
 * events through. Each test file runs in its own Node process
 * (tests/run-browser-tests.mjs), so modules load fresh every time.
 */

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { JSDOM } from "jsdom";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const STATIC = join(ROOT, "static");

export const calls = [];
export const sources = [];

class FakeEventSource {
  constructor(url) {
    this.url = url;
    this.readyState = 1;
    this.listeners = {};
    sources.push(this);
  }
  addEventListener(type, fn) {
    (this.listeners[type] ??= []).push(fn);
  }
  close() {
    this.readyState = 2;
  }
  emit(type, data, id = "1") {
    for (const fn of this.listeners[type] ?? []) fn({ data: JSON.stringify(data), lastEventId: id });
  }
}

/**
 * Start a page. `routes` maps "METHOD /path" to a function (body, url) that
 * returns a JSON value, or throws {status, kind, message} for an error.
 */
export async function startPage({ routes = {}, hash = "", prefersDark = false, storage = {}, width = 0 } = {}) {
  const html = readFileSync(join(STATIC, "index.html"), "utf8").replace(/<script[^>]*><\/script>/g, "");
  const dom = new JSDOM(html, { url: `http://127.0.0.1:7300/${hash}`, runScripts: "outside-only", pretendToBeVisual: true });
  const { window } = dom;
  window.matchMedia = (query) => ({ matches: prefersDark && query.includes("dark"), addEventListener() {}, removeEventListener() {} });
  for (const [k, v] of Object.entries(storage)) window.localStorage.setItem(k, v);
  // A phone's width: the page picks the phone layout under 720 px (static/js/phone/shell.js).
  if (width) Object.defineProperty(window, "innerWidth", { value: width, configurable: true, writable: true });
  window.eval(readFileSync(join(STATIC, "js", "theme.js"), "utf8"));

  // jsdom has no layout: the note editor asks for rectangles when it scrolls the caret into view.
  const noRects = function () { return []; };
  const noBox = function () { return { top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0, x: 0, y: 0 }; };
  window.Range.prototype.getClientRects ??= noRects;
  window.Range.prototype.getBoundingClientRect ??= noBox;
  window.Element.prototype.getClientRects ??= noRects;
  window.EventSource = FakeEventSource;
  window.fetch = async (path, init = {}) => {
    const method = (init.method ?? "GET").toUpperCase();
    const url = new URL(path, "http://127.0.0.1:7300");
    const body = typeof init.body === "string" ? JSON.parse(init.body) : init.body;
    calls.push({ method, path: url.pathname, query: url.search, body });
    const handler = routes[`${method} ${url.pathname}`];
    let status = 200;
    let payload;
    if (!handler) {
      status = 404;
      payload = { error: { kind: "not-found", message: `No route ${method} ${url.pathname}` } };
    } else {
      try {
        payload = await handler(body, url);
      } catch (error) {
        status = error.status ?? 500;
        payload = { error: { kind: error.kind ?? "unknown", message: error.message } };
      }
    }
    if (payload && payload.sse) {
      // A streamed answer: `sse` is an async iterable of events, sent as `data:` frames.
      const encoder = new TextEncoder();
      const events = payload.sse[Symbol.asyncIterator] ? payload.sse[Symbol.asyncIterator]() : payload.sse[Symbol.iterator]();
      const stream = new ReadableStream({
        async pull(controller) {
          const next = await events.next();
          if (next.done) controller.close();
          else controller.enqueue(encoder.encode(`data: ${JSON.stringify(next.value)}\n\n`));
        },
      });
      return { ok: true, status: 200, body: stream, text: async () => "" };
    }
    return { ok: status < 400, status, text: async () => (payload === undefined ? "" : JSON.stringify(payload)) };
  };

  window.FormData = window.FormData ?? globalThis.FormData;
  for (const key of ["window", "document", "location", "history", "localStorage", "Node", "HTMLElement", "Event", "EventSource", "fetch", "CustomEvent", "HashChangeEvent", "FormData", "File", "DOMParser"]) {
    Object.defineProperty(globalThis, key, { value: window[key], configurable: true, writable: true });
  }
  Object.defineProperty(globalThis, "navigator", { value: window.navigator, configurable: true, writable: true });
  globalThis.requestAnimationFrame = (fn) => setTimeout(fn, 0);
  globalThis.cancelAnimationFrame = (id) => clearTimeout(id);
  window.requestAnimationFrame = globalThis.requestAnimationFrame;
  window.cancelAnimationFrame = globalThis.cancelAnimationFrame;

  const main = await import(pathToFileURL(join(STATIC, "js", "main.js")).href);
  await main.ready;
  await settle();
  return { window, document: window.document, main };
}

/** Let pending promises and short timers run. */
export async function settle(ms = 20) {
  for (let i = 0; i < 5; i++) await new Promise((resolve) => setTimeout(resolve, ms / 5));
}

export function text(node) {
  return (node?.textContent ?? "").replace(/\s+/g, " ").trim();
}

export function click(node) {
  if (!node) throw new Error("click: no element");
  node.dispatchEvent(new window.MouseEvent("click", { bubbles: true, cancelable: true }));
}

export function byText(selector, wanted, root = document) {
  return [...root.querySelectorAll(selector)].find((n) => text(n).includes(wanted)) ?? null;
}

export async function goTo(hash) {
  window.location.hash = hash;
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  await settle();
}

let failures = 0;
let passes = 0;

export async function test(name, fn) {
  try {
    await fn();
    passes += 1;
    console.log(`  ok   ${name}`);
  } catch (error) {
    failures += 1;
    console.log(`  FAIL ${name}\n       ${error?.stack?.split("\n").slice(0, 3).join("\n       ")}`);
  }
}

export function done() {
  console.log(`${passes} passed, ${failures} failed`);
  process.exit(failures ? 1 : 0);
}

export function baseState(overrides = {}) {
  return {
    version: "0.1.0",
    setupDone: true,
    prefs: { theme: "system", networkPolicy: "open", allowedHosts: [], egressLog: "public" },
    vault: { path: "/home/example/Documents/Work notes", display: "~/Documents/Work notes", name: "Work notes", exists: true, obsidian: true },
    model: { kind: "local", provider: "ollama", label: "Ollama", baseUrl: "http://127.0.0.1:11434", model: "qwen3:14b" },
    egress: { today: 0, blockedToday: 0, keep: "public", keepDays: 7 },
    ...overrides,
  };
}
