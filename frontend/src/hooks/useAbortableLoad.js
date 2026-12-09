import { useCallback, useEffect, useLayoutEffect, useRef } from "react";
import { isCancelled } from "../lib/requestOptions.js";

/**
 * Runs `load(signal)` on mount and whenever `key` changes, aborting the
 * in-flight request on unmount, on a `key` change and before every reload.
 * State updates belong in `load` after its awaits: an aborted request rejects
 * with RequestCancelledError, so nothing after the await runs.
 *
 * Returns `reload(...args)`, which restarts the load (forwarding `args` after
 * the signal) and resolves when it settles, so handlers can `await reload()`.
 * Loads that track a busy flag should only clear it when `!signal.aborted`:
 * a superseded load settles after its replacement has started.
 *
 * @param {(signal: AbortSignal, ...args: unknown[]) => Promise<unknown>} load
 * @param {unknown} key primitive that identifies the request parameters
 */
export function useAbortableLoad(load, key) {
  const loadRef = useRef(load);
  const controllerRef = useRef(null);

  useLayoutEffect(() => {
    loadRef.current = load;
  });

  const reload = useCallback(async (...args) => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    try {
      await loadRef.current(controller.signal, ...args);
    } catch (err) {
      if (!isCancelled(err)) throw err;
    }
  }, []);

  useEffect(() => {
    reload();
    return () => controllerRef.current?.abort();
  }, [key, reload]);

  return reload;
}
