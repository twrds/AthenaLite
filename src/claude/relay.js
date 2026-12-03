#!/usr/bin/env node
/*
 * Project Athena for Claude Desktop: the relay.
 *
 * Claude Desktop starts this with its own Node and speaks MCP over stdin and
 * stdout, one JSON message per line. Each message goes to Project Athena on this
 * computer (ATHENA_LITE_URL, always a loopback address) as an HTTP POST with
 * the key (ATHENA_LITE_KEY) as a bearer token, and each answer comes back the
 * same way. Node built-ins only: nothing to install.
 *
 * When Project Athena is not running, or another program holds its port, the
 * relay answers by itself so Claude Desktop stays connected and says why:
 * `initialize` and `tools/list` still work (the tools come from manifest.json)
 * and every tool call is an error result with the reason. Once Project Athena
 * answers again it tells Claude Desktop to read the tools again.
 */

"use strict";

const fs = require("fs");
const http = require("http");
const path = require("path");

const MAX_BYTES = 4000000;
const TIMEOUT_MS = Number(process.env.ATHENA_LITE_TIMEOUT_MS) || 120000;
const KEY = String(process.env.ATHENA_LITE_KEY || "").trim();
const LOOPBACK = new Set(["127.0.0.1", "localhost", "[::1]", "::1"]);

let target = null;
try {
  target = new URL(String(process.env.ATHENA_LITE_URL || "http://127.0.0.1:7300/mcp"));
} catch (error) {
  target = null;
}
const valid = Boolean(target && target.protocol === "http:" && LOOPBACK.has(target.hostname));
const port = valid ? Number(target.port) || 80 : 0;

const manifest = (() => {
  for (const file of [path.join(__dirname, "..", "manifest.json"), path.join(__dirname, "manifest.json")]) {
    try {
      return JSON.parse(fs.readFileSync(file, "utf8"));
    } catch (error) {
      /* try the next place */
    }
  }
  return {};
})();
const VERSION = String(manifest.version || "0.0.0");
const FALLBACK_TOOLS = (Array.isArray(manifest.tools) ? manifest.tools : [])
  .filter((t) => t && typeof t.name === "string")
  .map((t) => ({ name: t.name, description: String(t.description || ""), inputSchema: { type: "object" } }));

const WORDS = {
  notRunning: `Project Athena is not running on this computer (port ${port}). Open Project Athena, then try again.`,
  otherProgram: `Another program answers on port ${port}, not Project Athena. Start Project Athena, then install the extension again from its Settings, Claude Desktop.`,
  slow: `Project Athena did not answer in ${Math.round(TIMEOUT_MS / 1000)} seconds.`,
  noKey: "This extension has no Project Athena key. Install it again from Project Athena, Settings, Claude Desktop.",
  badUrl: "This extension points somewhere other than this computer, so it does nothing. Install it again from Project Athena.",
  unreadable: "Project Athena sent an answer the extension could not read.",
};

let servedFallbackTools = false;
let inflight = 0;
let ended = false;

function log(text) {
  try {
    process.stderr.write(`project-athena relay: ${text}\n`);
  } catch (error) {
    /* nowhere to say it */
  }
}

function write(message) {
  try {
    process.stdout.write(`${JSON.stringify(message)}\n`);
  } catch (error) {
    log(`could not answer: ${error.message}`);
  }
}

function isRequest(message) {
  return Boolean(message) && typeof message === "object" && !Array.isArray(message) && typeof message.method === "string"
    && Object.prototype.hasOwnProperty.call(message, "id");
}

/** An answer made here, when Project Athena cannot give one. */
function fallback(message, reason) {
  const id = message.id;
  const params = message.params && typeof message.params === "object" ? message.params : {};
  switch (message.method) {
    case "initialize":
      return { jsonrpc: "2.0", id, result: {
        protocolVersion: typeof params.protocolVersion === "string" ? params.protocolVersion : "2025-06-18",
        capabilities: { tools: { listChanged: true } },
        serverInfo: { name: "project-athena", title: "Project Athena", version: VERSION },
        instructions: reason,
      } };
    case "ping":
      return { jsonrpc: "2.0", id, result: {} };
    case "tools/list":
      servedFallbackTools = true;
      return { jsonrpc: "2.0", id, result: { tools: FALLBACK_TOOLS } };
    case "tools/call":
      return { jsonrpc: "2.0", id, result: { content: [{ type: "text", text: reason }], isError: true } };
    default:
      return { jsonrpc: "2.0", id, error: { code: -32000, message: reason } };
  }
}

function post(body) {
  return new Promise((resolve, reject) => {
    const request = http.request({
      hostname: target.hostname.replace(/^\[|\]$/g, ""),
      port,
      path: `${target.pathname || "/"}${target.search || ""}`,
      method: "POST",
      agent: false,
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json, text/event-stream",
        Authorization: `Bearer ${KEY}`,
        "Content-Length": Buffer.byteLength(body),
        "User-Agent": `project-athena-relay/${VERSION}`,
      },
    }, (response) => {
      const chunks = [];
      let size = 0;
      response.on("data", (chunk) => {
        size += chunk.length;
        if (size > MAX_BYTES) {
          request.destroy(Object.assign(new Error("too big"), { code: "TOO_BIG" }));
          return;
        }
        chunks.push(chunk);
      });
      response.on("end", () => resolve({ status: response.statusCode || 0, headers: response.headers, text: Buffer.concat(chunks).toString("utf8") }));
      response.on("error", reject);
    });
    request.setTimeout(TIMEOUT_MS, () => request.destroy(Object.assign(new Error("timeout"), { code: "TIMEOUT" })));
    request.on("error", reject);
    request.end(body);
  });
}

function why(error) {
  const code = error && error.code;
  if (code === "TIMEOUT") return WORDS.slow;
  if (code === "TOO_BIG") return WORDS.unreadable;
  if (["ECONNREFUSED", "ECONNRESET", "EHOSTUNREACH", "ENETUNREACH", "EADDRNOTAVAIL", "ENOTFOUND", "EPIPE"].includes(code)) return WORDS.notRunning;
  return WORDS.otherProgram;
}

/** Events in an event stream answer, for a server that sends one. */
function fromStream(text) {
  const out = [];
  for (const block of text.split(/\r?\n\r?\n/)) {
    const data = block.split(/\r?\n/).filter((line) => line.startsWith("data:")).map((line) => line.slice(5).replace(/^ /, "")).join("\n");
    if (!data) continue;
    try {
      out.push(JSON.parse(data));
    } catch (error) {
      /* not JSON: skip it */
    }
  }
  return out;
}

async function relay(message) {
  const asks = isRequest(message);
  if (!valid || !KEY) {
    if (asks) write(fallback(message, valid ? WORDS.noKey : WORDS.badUrl));
    return;
  }
  let response;
  try {
    response = await post(JSON.stringify(message));
  } catch (error) {
    if (asks) write(fallback(message, why(error)));
    return;
  }
  if (String(response.headers["x-athena-lite"] || "") !== "mcp") {
    if (asks) write(fallback(message, WORDS.otherProgram));
    return;
  }
  if (response.status === 202 || !response.text.trim()) {
    announce();
    return;
  }
  let data;
  try {
    const type = String(response.headers["content-type"] || "");
    data = type.startsWith("text/event-stream") ? fromStream(response.text) : JSON.parse(response.text);
  } catch (error) {
    if (asks) write(fallback(message, WORDS.unreadable));
    return;
  }
  if (response.status >= 400) {
    const said = data && data.error && typeof data.error.message === "string" ? data.error.message : `Project Athena answered HTTP ${response.status}.`;
    if (asks) write(fallback(message, said));
    return;
  }
  for (const item of Array.isArray(data) ? data : [data]) {
    if (item && typeof item === "object") write(item);
  }
  announce();
}

/** After answers made here, tell Claude Desktop the real tools are back. */
function announce() {
  if (!servedFallbackTools) return;
  servedFallbackTools = false;
  write({ jsonrpc: "2.0", method: "notifications/tools/list_changed" });
}

function handleLine(line) {
  if (!line.trim()) return;
  let message;
  try {
    message = JSON.parse(line);
  } catch (error) {
    write({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "That is not JSON." } });
    return;
  }
  inflight += 1;
  relay(message)
    .catch((error) => {
      log(`relay failed: ${error && error.message}`);
      if (isRequest(message)) write(fallback(message, WORDS.unreadable));
    })
    .finally(() => {
      inflight -= 1;
      if (ended && inflight === 0) process.exit(0);
    });
}

process.on("uncaughtException", (error) => log(`unexpected: ${error && error.message}`));
process.on("unhandledRejection", (error) => log(`unexpected: ${error && error.message}`));
process.stdout.on("error", () => process.exit(0));

let buffer = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => {
  buffer += chunk;
  if (buffer.length > MAX_BYTES * 2) {
    log("a message was too big and was dropped");
    buffer = "";
    return;
  }
  let at = buffer.indexOf("\n");
  while (at >= 0) {
    handleLine(buffer.slice(0, at));
    buffer = buffer.slice(at + 1);
    at = buffer.indexOf("\n");
  }
});
process.stdin.on("end", () => {
  if (buffer.trim()) handleLine(buffer);
  buffer = "";
  ended = true;
  if (inflight === 0) process.exit(0);
});
