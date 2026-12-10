import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { BiTruthPanel } from "../../src/components/governance/BiTruthPanel.jsx";
import { routeFetch } from "./fetchRouter.js";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("BiTruthPanel", () => {
  it("never scores cases without a real source value and lets an editor approve one", async () => {
    const evaluation = {
      accuracy_pct: null,
      total_cases: 0,
      checked_cases: 0,
      passed_cases: 0,
      results: [],
      needs_source_value: [{ case_id: "tc-1", question: "What is the total Sales?" }],
      message: "Live source values unavailable (status: offline).",
    };
    const fetchMock = routeFetch({
      "/api/governance/bi-truth/p1/generate": { cases: [], message: "" },
      "/api/governance/bi-truth/p1/evaluate": evaluation,
      "/api/governance/bi-truth/p1/cases/tc-1": { case_id: "tc-1", status: "approved" },
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<BiTruthPanel activeProjectId="p1" />);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Generate/ }));
    });
    expect(screen.getByText(/No live comparisons yet/)).toBeTruthy();
    expect(screen.queryByText(/MATCH/)).toBeNull();
    fireEvent.change(screen.getByLabelText(/Source value for/), { target: { value: "42" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    });
    const put = fetchMock.mock.calls.find(([url]) => url.includes("/cases/tc-1"));
    expect(put[1].method).toBe("PUT");
    expect(JSON.parse(put[1].body)).toEqual({ expected_source_value: 42 });
  });
});
