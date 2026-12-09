import { afterEach, describe, expect, it, vi } from "vitest";
import { combineSignals, fetchWithTimeout, request } from "../../src/lib/httpClient.js";

function hangingFetch() {
  return vi.fn((_url, init) =>
    new Promise((_resolve, reject) => {
      init.signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
    })
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("fetchWithTimeout", () => {
  it("reports a timeout as RequestTimeoutError even when a caller signal is passed", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", hangingFetch());
    const caller = new AbortController();
    const pending = fetchWithTimeout("/api/x", { timeoutMs: 1000, signal: caller.signal });
    vi.advanceTimersByTime(1001);
    await expect(pending).rejects.toMatchObject({ name: "RequestTimeoutError" });
  });

  it("reports a caller abort as RequestCancelledError, not a timeout", async () => {
    vi.stubGlobal("fetch", hangingFetch());
    const caller = new AbortController();
    const pending = fetchWithTimeout("/api/x", { timeoutMs: 60000, signal: caller.signal });
    caller.abort();
    await expect(pending).rejects.toMatchObject({ name: "RequestCancelledError" });
  });

  it("does not forward timeoutMs to fetch", async () => {
    const fetchMock = vi.fn(async () => new Response("{}", { headers: { "content-type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    await fetchWithTimeout("/api/x", { timeoutMs: 5, method: "GET" });
    expect(fetchMock.mock.calls[0][1]).not.toHaveProperty("timeoutMs");
    expect(fetchMock.mock.calls[0][1].signal).toBeInstanceOf(AbortSignal);
  });
});

describe("combineSignals manual fallback", () => {
  it("aborts the combined signal when any input aborts", () => {
    const original = AbortSignal.any;
    AbortSignal.any = undefined;
    try {
      const a = new AbortController();
      const b = new AbortController();
      const { signal, dispose } = combineSignals([a.signal, b.signal]);
      expect(signal.aborted).toBe(false);
      b.abort();
      expect(signal.aborted).toBe(true);
      dispose();
    } finally {
      AbortSignal.any = original;
    }
  });
});

describe("request", () => {
  it("throws the server detail on non-2xx", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ detail: "nope" }), { status: 400 }))
    );
    await expect(request("/api/x")).rejects.toThrow("nope");
  });
});
