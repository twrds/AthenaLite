/**
 * API client. Every request is same-origin (the page's CSP has
 * `connect-src 'self'`), so there is no base URL to configure.
 *
 * Errors come back as `{error: {kind, message}}`; this rethrows them as an
 * ApiError so a view can switch on `kind`.
 */

export class ApiError extends Error {
  constructor(kind, message) {
    super(message);
    this.name = "ApiError";
    this.kind = kind;
  }
}

/** Reads are quick or something is wrong; writes may start real work. */
export const TIMEOUT_MS = { read: 20_000, write: 120_000 };

async function request(method, path, body, { timeoutMs } = {}) {
  const limit = timeoutMs ?? (method === "GET" ? TIMEOUT_MS.read : TIMEOUT_MS.write);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), limit);
  let response;
  let text;
  try {
    response = await fetch(path, {
      method,
      headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      credentials: "same-origin",
      signal: controller.signal,
    });
    text = await response.text();
  } catch {
    if (controller.signal.aborted) throw new ApiError("timeout", "Project Athena did not answer in time. Try again.");
    throw new ApiError("network", "Lost the connection to Project Athena. Is it still running?");
  } finally {
    clearTimeout(timer);
  }
  let payload = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      throw new ApiError("protocol", `Unexpected answer from ${path}.`);
    }
  }
  if (!response.ok) {
    const error = payload?.error ?? {};
    // Another device whose key was removed: the page shows sign-in again (static/js/main.js).
    if (response.status === 401 && error.kind === "signin") window.dispatchEvent(new Event("athena:signin"));
    const failure = new ApiError(error.kind ?? "unknown", error.message ?? `Request failed (${response.status}).`);
    if (error.link) failure.link = error.link;
    throw failure;
  }
  return payload ?? {};
}

/** A file upload as multipart form data. */
async function upload(path, file) {
  const form = new FormData();
  form.append("file", file, file.name);
  let response;
  try {
    response = await fetch(path, { method: "POST", body: form, credentials: "same-origin" });
  } catch {
    throw new ApiError("network", "Lost the connection to Project Athena. Is it still running?");
  }
  const text = await response.text();
  let payload = null;
  try {
    payload = text ? JSON.parse(text) : {};
  } catch {
    throw new ApiError("protocol", `Unexpected answer from ${path}.`);
  }
  if (!response.ok) {
    throw new ApiError(payload?.error?.kind ?? "unknown", payload?.error?.message ?? `Upload failed (${response.status}).`);
  }
  return payload;
}

export const api = {
  get: (path, options) => request("GET", path, undefined, options),
  post: (path, body, options) => request("POST", path, body ?? {}, options),
  patch: (path, body, options) => request("PATCH", path, body ?? {}, options),
  put: (path, body, options) => request("PUT", path, body ?? {}, options),
  del: (path, options) => request("DELETE", path, undefined, options),
  upload,
};

/**
 * POST (or GET, with `method`) and read the answer as server-sent events
 * (`data: {json}` frames). Calls `onEvent` for each frame and `onClose` once
 * at the end. `abort()` closes the connection.
 */
export function streamSSE(path, body, { onEvent, onClose, method = "POST" } = {}) {
  const controller = new AbortController();
  (async () => {
    let response;
    try {
      const sends = method !== "GET";
      response = await fetch(path, {
        method,
        headers: sends ? { "Content-Type": "application/json" } : undefined,
        body: sends ? JSON.stringify(body ?? {}) : undefined,
        credentials: "same-origin",
        signal: controller.signal,
      });
    } catch (error) {
      if (error?.name !== "AbortError") onEvent?.({ type: "error", kind: "network", message: "Lost the connection to Project Athena." });
      onClose?.();
      return;
    }
    if (!response.ok) {
      let message = `Request failed (${response.status}).`;
      let kind = "unknown";
      try {
        const payload = JSON.parse(await response.text());
        message = payload?.error?.message ?? message;
        kind = payload?.error?.kind ?? kind;
      } catch {
        /* keep the default */
      }
      onEvent?.({ type: "error", kind, message });
      onClose?.();
      return;
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let cut;
        while ((cut = buffer.indexOf("\n\n")) !== -1) {
          const frame = buffer.slice(0, cut);
          buffer = buffer.slice(cut + 2);
          for (const line of frame.split("\n")) {
            if (!line.startsWith("data:")) continue;
            try {
              onEvent?.(JSON.parse(line.slice(5).trim()));
            } catch {
              /* a broken frame is skipped, the answer goes on */
            }
          }
        }
      }
    } catch (error) {
      if (error?.name !== "AbortError") onEvent?.({ type: "error", kind: "network", message: "The answer was cut off." });
    } finally {
      onClose?.();
    }
  })();
  return { abort: () => controller.abort() };
}
