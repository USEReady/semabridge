import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { OntologyExplorerPage } from "../../src/pages/OntologyExplorerPage.jsx";
import { GovernancePage } from "../../src/pages/GovernancePage.jsx";
import { routeFetch, signalFor } from "./fetchRouter.js";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("OntologyExplorerPage request lifecycle", () => {
  it("aborts its loads on unmount", async () => {
    const fetchMock = routeFetch({ "/api/ontology/": "hang", "/api/governance/merge-suggestions": "hang" });
    vi.stubGlobal("fetch", fetchMock);
    const { unmount } = render(<OntologyExplorerPage activeProjectId="p1" />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    const signal = signalFor(fetchMock, "/api/ontology/p1");
    expect(signal.aborted).toBe(false);
    unmount();
    expect(signal.aborted).toBe(true);
  });

  it("aborts the previous project's load when the project changes", async () => {
    const fetchMock = routeFetch({ "/api/ontology/": "hang", "/api/governance/merge-suggestions": "hang" });
    vi.stubGlobal("fetch", fetchMock);
    const { rerender } = render(<OntologyExplorerPage activeProjectId="p1" />);
    await waitFor(() => expect(signalFor(fetchMock, "/api/ontology/p1")).toBeDefined());
    rerender(<OntologyExplorerPage activeProjectId="p2" />);
    await waitFor(() => expect(signalFor(fetchMock, "/api/ontology/p2")).toBeDefined());
    expect(signalFor(fetchMock, "/api/ontology/p1").aborted).toBe(true);
    expect(signalFor(fetchMock, "/api/ontology/p2").aborted).toBe(false);
  });

  it("does not report a cancelled merge-suggestion load as an error", async () => {
    vi.stubGlobal(
      "fetch",
      routeFetch({
        "/api/ontology/": { synced: true, model_name: "M", metrics: [], tables: [], joins: [], lint_findings: [] },
        "/api/governance/merge-suggestions": "hang",
      })
    );
    const { rerender } = render(<OntologyExplorerPage activeProjectId="p1" />);
    rerender(<OntologyExplorerPage activeProjectId="p2" />);
    await screen.findByText(/Semantic Layer Explorer/);
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("GovernancePage", () => {
  const parity = { target_kind: "snowflake_semantic_view", deployed_view: "DB.S.V", checks: [] };
  const governanceRoutes = (extra) =>
    routeFetch({
      "/api/governance/evidence/": [],
      "/api/governance/merge-suggestions": { suggestions: [] },
      "/api/governance/conformance": { canonical: [], conflicts: [] },
      "/api/ontology/": null,
      ...extra,
    });

  it("follows the route's initialTab without an effect and keeps user tab choices", () => {
    vi.stubGlobal("fetch", routeFetch({ "/api/governance/parity/": "hang" }));
    const { rerender } = render(<GovernancePage activeProjectId="" initialTab="parity" />);
    expect(screen.getByText(/Sync the active project once/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Blast Radius" }));
    expect(screen.queryByText(/Sync the active project once/)).toBeNull();
    rerender(<GovernancePage activeProjectId="" initialTab="truth" />);
    rerender(<GovernancePage activeProjectId="" initialTab="parity" />);
    expect(screen.getByText(/Sync the active project once/)).toBeTruthy();
  });

  it("loads live parity values with an abortable long-running request", async () => {
    const fetchMock = governanceRoutes({
      "/api/governance/parity/p1/live-values": "hang",
      "/api/governance/parity/p1": parity,
    });
    vi.stubGlobal("fetch", fetchMock);
    const { unmount } = render(<GovernancePage activeProjectId="p1" />);
    await screen.findByText(/Fetching live warehouse values/);
    const signal = signalFor(fetchMock, "/api/governance/parity/p1/live-values");
    expect(fetchMock.mock.calls.find(([u]) => u.includes("live-values"))[1].method).toBe("POST");
    unmount();
    expect(signal.aborted).toBe(true);
  });

  it("aborts the live-values request when leaving the parity tab", async () => {
    const fetchMock = governanceRoutes({
      "/api/governance/parity/p1/live-values": "hang",
      "/api/governance/parity/p1": parity,
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<GovernancePage activeProjectId="p1" />);
    await screen.findByText(/Fetching live warehouse values/);
    fireEvent.click(screen.getByRole("button", { name: "BI-Truth Suite" }));
    expect(signalFor(fetchMock, "/api/governance/parity/p1/live-values").aborted).toBe(true);
  });
});
