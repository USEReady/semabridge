import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { useSchemaList } from "../../src/hooks/useSchemaList.js";
import { useDuplicateSyncCheck } from "../../src/hooks/useDuplicateSyncCheck.js";
import { WizardMultiModelPicker } from "../../src/components/WizardMultiModelPicker.jsx";
import { routeFetch, signalFor } from "./fetchRouter.js";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("useSchemaList", () => {
  it("is idle (no request) for platforms without schemas or without a database", () => {
    const fetchMock = routeFetch({});
    vi.stubGlobal("fetch", fetchMock);
    const { result } = renderHook(() => useSchemaList("powerbi_fabric", "DB"));
    expect(result.current).toEqual({ schemas: [], loading: false });
    renderHook(() => useSchemaList("snowflake", "  "));
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("derives loading from the request key and never shows the previous database's schemas", async () => {
    const fetchMock = routeFetch({
      "/api/advisor/resources": (url) => ({
        items: [{ id: new URL(url, "http://x").searchParams.get("database") === "A" ? "SA" : "SB" }],
      }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const { result, rerender } = renderHook(({ db }) => useSchemaList("snowflake", db), {
      initialProps: { db: "A" },
    });
    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current).toEqual({ schemas: ["SA"], loading: false }));
    rerender({ db: "B" });
    expect(result.current).toEqual({ schemas: [], loading: true });
    await waitFor(() => expect(result.current.schemas).toEqual(["SB"]));
  });

  it("aborts the request for a database that is no longer selected", async () => {
    const fetchMock = routeFetch({ "/api/advisor/resources": "hang" });
    vi.stubGlobal("fetch", fetchMock);
    const { rerender } = renderHook(({ db }) => useSchemaList("databricks", db), { initialProps: { db: "A" } });
    rerender({ db: "B" });
    expect(fetchMock.mock.calls[0][0]).toContain("catalog=A");
    expect(fetchMock.mock.calls[0][1].signal.aborted).toBe(true);
    expect(fetchMock.mock.calls[1][1].signal.aborted).toBe(false);
  });
});

describe("useDuplicateSyncCheck", () => {
  it("returns null until the matching answer arrives and ignores incomplete input", async () => {
    const fetchMock = routeFetch({ "/api/projects/duplicate-check": { matches: [{ project_id: "x" }] } });
    vi.stubGlobal("fetch", fetchMock);
    const { result, rerender } = renderHook(({ key }) => useDuplicateSyncCheck(key, "snowflake", ""), {
      initialProps: { key: "model-a" },
    });
    expect(result.current).toBeNull();
    await waitFor(() => expect(result.current?.matches).toHaveLength(1));
    rerender({ key: "" });
    expect(result.current).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({
      source_model_key: "model-a",
      target_plugin: "snowflake",
      exclude_project_id: "",
    });
  });
});

describe("WizardMultiModelPicker", () => {
  const props = {
    sourcePluginId: "fabric",
    sourceAccountId: "acc",
    targetPluginId: "snowflake",
    onChangeSelectedModels: () => {},
  };

  it("renders nothing and requests nothing until a workspace is chosen", () => {
    const fetchMock = routeFetch({});
    vi.stubGlobal("fetch", fetchMock);
    const { container } = render(<WizardMultiModelPicker {...props} sourceCfg={{}} />);
    expect(container.innerHTML).toBe("");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("lists discovered models, marks synced ones and selects only unsynced on Select All", async () => {
    vi.stubGlobal(
      "fetch",
      routeFetch({
        "/api/endpoints/fabric/discover": { options: [{ value: "m1", label: "Sales" }, { value: "m2", label: "Cost" }] },
        "/api/projects": [{ target_plugin: "snowflake", source_model_key: "m2", source_config: {} }],
      })
    );
    const onChange = vi.fn();
    render(<WizardMultiModelPicker {...props} sourceCfg={{ workspace_id: "w1" }} onChangeSelectedModels={onChange} />);
    await screen.findByText(/1 unsynced · 1 already synced/);
    fireEvent.click(screen.getByRole("button", { name: "Select All" }));
    expect(onChange).toHaveBeenCalledWith([{ value: "m1", label: "Sales" }]);
  });

  it("aborts discovery when the workspace changes", async () => {
    const fetchMock = routeFetch({ "/api/endpoints/fabric/discover": "hang", "/api/projects": [] });
    vi.stubGlobal("fetch", fetchMock);
    const { rerender } = render(<WizardMultiModelPicker {...props} sourceCfg={{ workspace_id: "w1" }} />);
    const first = signalFor(fetchMock, "/api/endpoints/fabric/discover");
    rerender(<WizardMultiModelPicker {...props} sourceCfg={{ workspace_id: "w2" }} />);
    expect(first.aborted).toBe(true);
    const bodies = fetchMock.mock.calls.filter(([u]) => u.includes("discover")).map(([, i]) => JSON.parse(i.body));
    expect(bodies.map((b) => b.config.workspace_id)).toEqual(["w1", "w2"]);
  });
});
