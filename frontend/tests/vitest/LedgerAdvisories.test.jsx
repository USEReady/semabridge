import React from "react";
import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { LedgerAdvisories } from "../../src/components/LedgerAdvisories.jsx";

afterEach(cleanup);

describe("LedgerAdvisories", () => {
  it("renders nothing without advisories", () => {
    const { container } = render(<LedgerAdvisories advisories={[]} />);
    expect(container.firstChild).toBeNull();
  });

  it("lists each advisory with metric, column and detail", () => {
    render(
      <LedgerAdvisories
        advisories={[
          {
            code: "calculate_filter_vs_slicer",
            object_id: "red_sales",
            source_name: "Red Sales",
            column: "product.color",
            detail: "Correct unless the report slices on product.color.",
          },
        ]}
      />,
    );
    expect(screen.getByRole("region", { name: "Semantic advisories" })).toBeTruthy();
    expect(screen.getByText("Red Sales")).toBeTruthy();
    expect(screen.getByText(/slices on product.color/)).toBeTruthy();
  });
});
