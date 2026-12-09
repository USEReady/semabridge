import { vi } from "vitest";

export const json = (body) =>
  new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });

/**
 * fetch stub that answers by URL prefix. A route value of `"hang"` never
 * settles until the request's signal aborts, so tests can observe aborts.
 * Unmatched URLs answer `{}`.
 */
export function routeFetch(routes) {
  return vi.fn((url, init) => {
    const match = Object.keys(routes)
      .filter((prefix) => url.startsWith(prefix))
      .sort((a, b) => b.length - a.length)[0];
    const route = match === undefined ? {} : routes[match];
    if (route === "hang") {
      return new Promise((_resolve, reject) => {
        init.signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
      });
    }
    const body = typeof route === "function" ? route(url, init) : route;
    return Promise.resolve(json(body));
  });
}

/** The signal passed to the first fetch whose URL starts with `prefix`. */
export const signalFor = (fetchMock, prefix) =>
  fetchMock.mock.calls.find(([url]) => url.startsWith(prefix))?.[1].signal;
