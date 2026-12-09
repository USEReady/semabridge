/**
 * Shared fetch wrapper: per-request timeout combined with an optional
 * caller-provided AbortSignal. A timeout and a user cancel are reported
 * as distinct errors (RequestTimeoutError vs RequestCancelledError).
 */

export class RequestTimeoutError extends Error {
  constructor(path, timeoutMs) {
    super(`Request timed out after ${Math.round(timeoutMs / 1000)}s: ${path}`);
    this.name = "RequestTimeoutError";
    this.timeoutMs = timeoutMs;
  }
}

export class RequestCancelledError extends Error {
  constructor(path) {
    super(`Request cancelled: ${path}`);
    this.name = "RequestCancelledError";
  }
}

/** Combine signals: AbortSignal.any when available, else manual linking. */
export function combineSignals(signals) {
  const active = signals.filter(Boolean);
  if (active.length === 1) return { signal: active[0], dispose: () => {} };
  if (typeof AbortSignal.any === "function") {
    return { signal: AbortSignal.any(active), dispose: () => {} };
  }
  const controller = new AbortController();
  const listeners = [];
  for (const sig of active) {
    if (sig.aborted) {
      controller.abort(sig.reason);
      break;
    }
    const onAbort = () => controller.abort(sig.reason);
    sig.addEventListener("abort", onAbort, { once: true });
    listeners.push([sig, onAbort]);
  }
  const dispose = () => listeners.forEach(([sig, fn]) => sig.removeEventListener("abort", fn));
  return { signal: controller.signal, dispose };
}

/**
 * fetch() with a timeout that cooperates with a caller signal.
 * @param {string} path
 * @param {RequestInit & {timeoutMs?: number}} options
 * @returns {Promise<Response>}
 */
export async function fetchWithTimeout(path, options = {}) {
  const { timeoutMs = 60000, signal: callerSignal, ...init } = options;
  const timeoutController = new AbortController();
  const timer = setTimeout(() => timeoutController.abort(), timeoutMs);
  const { signal, dispose } = combineSignals([timeoutController.signal, callerSignal]);
  try {
    return await fetch(path, { ...init, signal });
  } catch (err) {
    if (callerSignal?.aborted) throw new RequestCancelledError(path);
    if (timeoutController.signal.aborted) throw new RequestTimeoutError(path, timeoutMs);
    throw err;
  } finally {
    clearTimeout(timer);
    dispose();
  }
}

async function errorDetail(resp) {
  const fallback = `${resp.status} ${resp.statusText}`.trim();
  try {
    const body = await resp.json();
    const detail = body?.detail || body?.error || body?.message;
    if (!detail) return fallback;
    return typeof detail === "string" ? detail : JSON.stringify(detail);
  } catch {
    return fallback;
  }
}

/**
 * JSON-aware request: sets Content-Type for non-FormData bodies, throws on
 * non-2xx with the server's detail, returns parsed JSON or the raw Response.
 */
export async function request(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (options.body !== undefined && !(options.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const resp = await fetchWithTimeout(path, { ...options, headers });
  if (!resp.ok) throw new Error(await errorDetail(resp));
  const contentType = resp.headers.get("content-type") || "";
  return contentType.includes("application/json") ? resp.json() : resp;
}
