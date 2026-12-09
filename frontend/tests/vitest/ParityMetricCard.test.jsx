import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ParityMetricCard } from "../../src/components/ParityMetricCard.jsx";
import { ParityBatchErrors } from "../../src/components/parity/ParityBatchErrors.jsx";
import { formatParityValue } from "../../src/lib/parityFormat.js";

const check = { metric_id: "m1", source_name: "Revenue", source_query: "Q1", target_query: "Q2", target_kind: "snowflake" };

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function liveWith(verdict, extra = {}) {
  return { source_values: { m1: 10 }, values: { m1: 10 }, verdicts: { m1: verdict }, ...extra };
}

describe("formatParityValue", () => {
  it("keeps leading-zero identifiers verbatim and formats real numbers", () => {
    expect(formatParityValue("00123")).toBe("00123");
    expect(formatParityValue("abc")).toBe("abc");
    expect(formatParityValue(null)).toBe("NULL");
    expect(formatParityValue(true)).toBe("true");
    expect(formatParityValue(1234.5)).toBe((1234.5).toLocaleString(undefined, { maximumFractionDigits: 4 }));
    expect(formatParityValue("42")).toBe("42");
  });
});

describe("ParityMetricCard", () => {
  it("disables Mark Canonical unless the verdict is a match", () => {
    render(<ParityMetricCard check={check} live={liveWith({ status: "diff", pct_diff: 3 })} onPromoteCanonical={vi.fn()} />);
    expect(screen.getByRole("button", { name: /Mark Canonical/ }).disabled).toBe(true);
  });

  it("asks for confirmation before marking canonical on a match", () => {
    const onPromote = vi.fn();
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
    render(<ParityMetricCard check={check} live={liveWith({ status: "match" })} onPromoteCanonical={onPromote} />);
    const btn = screen.getByRole("button", { name: /Mark Canonical/ });
    expect(btn.disabled).toBe(false);
    fireEvent.click(btn);
    expect(onPromote).not.toHaveBeenCalled();
    fireEvent.click(btn);
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(onPromote).toHaveBeenCalledWith("m1");
  });

  it("does not render batch errors on the card", () => {
    const live = liveWith({ status: "unverified" }, { errors: { _batch: "warehouse down" } });
    render(<ParityMetricCard check={check} live={live} onPromoteCanonical={vi.fn()} />);
    expect(screen.queryByText(/warehouse down/)).toBeNull();
  });

  it("renders empty_both and per-dimension verdicts", () => {
    const verdict = {
      status: "empty_both",
      dimensions: [
        { key: "EU", status: "match" },
        { key: "US", status: "diff" },
      ],
    };
    render(<ParityMetricCard check={check} live={liveWith(verdict)} onPromoteCanonical={vi.fn()} />);
    expect(screen.getByText(/Both Empty/)).toBeTruthy();
    expect(screen.getByText("1/2 dimension rows match")).toBeTruthy();
  });
});

describe("ParityBatchErrors", () => {
  it("shows a batch error once", () => {
    render(<ParityBatchErrors live={{ errors: { _batch: "warehouse down" } }} />);
    expect(screen.getAllByText(/warehouse down/)).toHaveLength(1);
  });
});
