import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { FabricDeviceLoginButton } from "../../src/components/FabricDeviceLoginButton.jsx";
import { routeFetch, signalFor } from "./fetchRouter.js";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("FabricDeviceLoginButton polling", () => {
  it("aborts an in-flight poll and stops polling on unmount", async () => {
    vi.useFakeTimers();
    const fetchMock = routeFetch({
      "/api/settings/oauth/fabric/device-start": { flow_id: "f/1", user_code: "ABC", verification_uri: "https://x" },
      "/api/settings/oauth/fabric/device-poll/": "hang",
    });
    vi.stubGlobal("fetch", fetchMock);
    const { unmount } = render(<FabricDeviceLoginButton />);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Sign in with Microsoft/ }));
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });
    const pollSignal = signalFor(fetchMock, "/api/settings/oauth/fabric/device-poll/f%2F1");
    expect(pollSignal.aborted).toBe(false);
    unmount();
    expect(pollSignal.aborted).toBe(true);
    const callsAtUnmount = fetchMock.mock.calls.length;
    await vi.advanceTimersByTimeAsync(10000);
    expect(fetchMock.mock.calls.length).toBe(callsAtUnmount);
  });
});
