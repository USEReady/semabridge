import { afterEach, describe, expect, it, vi } from "vitest";
import { advisorApi } from "../../src/lib/advisorApi.js";

afterEach(() => vi.unstubAllGlobals());

describe("advisorApi", () => {
  it("routes every call through the shared wrapper (abortable signal attached)", async () => {
    const fetchMock = vi.fn(async () => new Response("{}", { headers: { "content-type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    await advisorApi.getOptions();
    await advisorApi.getResources("snowflake", "databases");
    await advisorApi.scanWorkspace({ a: 1 });
    await advisorApi.listAssessments(3);
    await advisorApi.decideConflict("a/1", "c 1", true);
    await advisorApi.batchSync("a1", ["m1"]);
    expect(fetchMock).toHaveBeenCalledTimes(6);
    for (const [, init] of fetchMock.mock.calls) {
      expect(init.signal).toBeInstanceOf(AbortSignal);
    }
    expect(fetchMock.mock.calls[4][0]).toBe("/api/advisor/assessments/a%2F1/conflicts/c%201/decision");
  });
});
