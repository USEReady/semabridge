import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { AiResolutionReviewPanel } from "../../src/components/AiResolutionReviewPanel.jsx";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("AiResolutionReviewPanel approval", () => {
  it("shows Pending approval and posts to the approve endpoint", async () => {
    const fetchMock = vi.fn(async () => new Response("{}", { headers: { "content-type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    const onOutcomesChange = vi.fn();
    const outcomes = [{ metric_id: "gm", source_name: "Gross Margin", lifted: true, approved: false }];
    render(<AiResolutionReviewPanel projectId="p1" outcomes={outcomes} onOutcomesChange={onOutcomesChange} />);
    expect(screen.getByText("Pending approval")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));
    await waitFor(() => expect(onOutcomesChange).toHaveBeenCalled());
    expect(fetchMock.mock.calls[0][0]).toBe("/api/projects/p1/ai-resolve/gm/approve");
    expect(fetchMock.mock.calls[0][1].method).toBe("POST");
    expect(onOutcomesChange.mock.calls[0][0][0].approved).toBe(true);
  });

  it("does not offer approval once approved", () => {
    const outcomes = [{ metric_id: "gm", source_name: "Gross Margin", lifted: true, approved: true }];
    render(<AiResolutionReviewPanel projectId="p1" outcomes={outcomes} />);
    expect(screen.getByText("Approved")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Approve$/ })).toBeNull();
  });
});
