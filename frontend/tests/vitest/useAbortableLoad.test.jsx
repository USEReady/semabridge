import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, renderHook, waitFor } from "@testing-library/react";
import { useAbortableLoad } from "../../src/hooks/useAbortableLoad.js";
import { RequestCancelledError } from "../../src/lib/httpClient.js";

afterEach(cleanup);

/** A load that records its signal and never settles until aborted. */
function pendingLoad() {
  const signals = [];
  const load = vi.fn((signal) => {
    signals.push(signal);
    return new Promise((_resolve, reject) => {
      signal.addEventListener("abort", () => reject(new RequestCancelledError("/api/x")));
    });
  });
  return { load, signals };
}

describe("useAbortableLoad", () => {
  it("aborts the in-flight load on unmount", () => {
    const { load, signals } = pendingLoad();
    const { unmount } = renderHook(() => useAbortableLoad(load, "k"));
    expect(signals[0].aborted).toBe(false);
    unmount();
    expect(signals[0].aborted).toBe(true);
  });

  it("aborts the previous load and starts a new one when the key changes", () => {
    const { load, signals } = pendingLoad();
    const { rerender } = renderHook(({ k }) => useAbortableLoad(load, k), { initialProps: { k: "a" } });
    rerender({ k: "a" });
    expect(load).toHaveBeenCalledTimes(1);
    rerender({ k: "b" });
    expect(load).toHaveBeenCalledTimes(2);
    expect(signals[0].aborted).toBe(true);
    expect(signals[1].aborted).toBe(false);
  });

  it("reload() supersedes the running load, forwards arguments and uses the latest closure", async () => {
    const calls = [];
    const { result, rerender } = renderHook(
      ({ tag }) =>
        useAbortableLoad(async (signal, ...args) => {
          calls.push({ tag, args, signal });
        }, "k"),
      { initialProps: { tag: "first" } }
    );
    rerender({ tag: "second" });
    await result.current(true);
    expect(calls.at(-1)).toMatchObject({ tag: "second", args: [true] });
    expect(calls[0].signal.aborted).toBe(true);
  });

  it("swallows cancellations but surfaces real failures from reload()", async () => {
    const { load } = pendingLoad();
    const { result } = renderHook(() => useAbortableLoad(load, "k"));
    const superseded = result.current();
    const failing = vi.fn(async () => {
      throw new Error("boom");
    });
    load.mockImplementationOnce(failing);
    await expect(result.current()).rejects.toThrow("boom");
    await waitFor(() => expect(superseded).resolves.toBeUndefined());
  });
});
