import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../../src/lib/api.js";
import { advisorApi } from "../../src/lib/advisorApi.js";
import { LONG_TIMEOUT_MS } from "../../src/lib/requestOptions.js";

const jsonResponse = () => new Response("{}", { headers: { "content-type": "application/json" } });

function hangingFetch() {
  return vi.fn(
    (_url, init) =>
      new Promise((_resolve, reject) => {
        init.signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
      })
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("api path parameters", () => {
  it("encodes every path segment", async () => {
    const fetchMock = vi.fn(async () => jsonResponse());
    vi.stubGlobal("fetch", fetchMock);
    await api.getProject("a/b");
    await api.deleteAccount("x y");
    await api.getLiveParityValues("p?1", true);
    await api.getMetricDefinition("p#1", "m/1");
    await api.listRuns("p&1");
    const urls = fetchMock.mock.calls.map(([url]) => url);
    expect(urls).toEqual([
      "/api/projects/a%2Fb",
      "/api/settings/accounts/x%20y",
      "/api/governance/parity/p%3F1/live-values?refresh=true",
      "/api/projects/p%231/metrics/m%2F1/definition",
      "/api/runs?project_id=p%261",
    ]);
    expect(api.evidenceExportUrl("a/b")).toBe("/api/governance/evidence/a%2Fb/export.xlsx");
  });

  it("forwards a caller signal so the request can be aborted", async () => {
    vi.stubGlobal("fetch", hangingFetch());
    const controller = new AbortController();
    const pending = api.listProjects({ signal: controller.signal });
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "RequestCancelledError" });
  });
});

describe("per-call timeouts", () => {
  it("keeps the default 60s timeout for ordinary calls", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", hangingFetch());
    const pending = api.listProjects();
    const assertion = expect(pending).rejects.toMatchObject({ name: "RequestTimeoutError", timeoutMs: 60000 });
    await vi.advanceTimersByTimeAsync(60001);
    await assertion;
  });

  it.each([
    ["triggerRun", () => api.triggerRun({ project_id: "p", run_kind: "dry_run" })],
    ["getLiveParityValues", () => api.getLiveParityValues("p")],
    ["runPreflightReview", () => api.runPreflightReview("p")],
    ["aiResolveMetrics", () => api.aiResolveMetrics("p")],
    ["advisor scanWorkspace", () => advisorApi.scanWorkspace({})],
    ["advisor batchSync", () => advisorApi.batchSync("a", ["m"])],
  ])("%s survives past 60s and times out at the long limit", async (_name, call) => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", hangingFetch());
    let settled = null;
    const pending = call().catch((err) => {
      settled = err;
    });
    await vi.advanceTimersByTimeAsync(5 * 60 * 1000);
    expect(settled).toBeNull();
    await vi.advanceTimersByTimeAsync(LONG_TIMEOUT_MS);
    await pending;
    expect(settled).toMatchObject({ name: "RequestTimeoutError", timeoutMs: LONG_TIMEOUT_MS });
  });

  it("lets the caller override a long-running call's timeout", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", hangingFetch());
    const pending = api.triggerRun({ project_id: "p" }, { timeoutMs: 1000 });
    const assertion = expect(pending).rejects.toMatchObject({ name: "RequestTimeoutError", timeoutMs: 1000 });
    await vi.advanceTimersByTimeAsync(1001);
    await assertion;
  });
});
