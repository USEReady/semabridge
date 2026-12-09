/** Shared helpers for building API calls and handling their lifecycle. */

/** Timeout for long-running server work (runs, live parity, preflight, AI, advisor). */
export const LONG_TIMEOUT_MS = 10 * 60 * 1000;

export const enc = encodeURIComponent;

/** Append an optional `?project_id=` filter to a collection path. */
export function withProjectFilter(path, projectId) {
  return projectId ? `${path}?project_id=${enc(projectId)}` : path;
}

/** True when a request was aborted by its caller (unmount / parameter change). */
export function isCancelled(err) {
  return err?.name === "RequestCancelledError" || err?.name === "AbortError";
}

/** Wrap a rejection handler so caller-initiated aborts are silently ignored. */
export function unlessCancelled(onError) {
  return (err) => {
    if (!isCancelled(err)) onError(err);
  };
}
