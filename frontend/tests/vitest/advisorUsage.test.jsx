import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { AdvisorModelList } from "../../src/components/advisor/AdvisorModelList.jsx";
import { AdvisorSummaryStrip } from "../../src/components/advisor/AdvisorSummaryStrip.jsx";
import { AdvisorModelInspector } from "../../src/components/advisor/AdvisorModelInspector.jsx";

afterEach(cleanup);

const baseModel = {
  id: "m1",
  name: "Sales",
  rank: 1,
  suggested: false,
  sync_pct: 0,
  ready_to_sync: true,
  missing_tables: [],
  missing_columns: [],
  conflicts: [],
  total_measures: 4,
  tables: [],
  measures: [],
  target_view_name: "DB.SCH.SALES",
};

function renderList(model) {
  return render(
    <AdvisorModelList models={[model]} activeModelId="" checkedIds={[]} onSelectModel={vi.fn()} onToggleCheck={vi.fn()} />
  );
}

describe("advisor usage display", () => {
  it("shows 'not tracked' instead of zero views when usage is null", () => {
    renderList({ ...baseModel, usage: null, views_window: null, users_window: null });
    expect(screen.getByText(/Usage not tracked/)).toBeTruthy();
    expect(screen.queryByText(/0 views/)).toBeNull();
    expect(screen.queryByText("Low Usage")).toBeNull();
  });

  it("shows counts when usage is tracked", () => {
    renderList({ ...baseModel, views_window: 1200, users_window: 7 });
    expect(screen.getByText(/views · 7 users/)).toBeTruthy();
  });

  it("hides 'high-usage pending' in the summary when usage is not tracked", () => {
    const assessment = {
      source_platform: "powerbi",
      target_platform: "snowflake",
      workspace_name: "WS",
      summary: { suggested_pending: null, suggested_total: 3, all_unused: null },
    };
    render(<AdvisorSummaryStrip assessment={assessment} onSetFilter={vi.fn()} />);
    expect(screen.queryByText(/high-usage pending/)).toBeNull();
    expect(screen.getByText(/Usage not tracked/)).toBeTruthy();
  });

  it("inspector shows Not tracked for views and users", () => {
    render(<AdvisorModelInspector model={{ ...baseModel, usage: null, views_window: null, users_window: null }} onSyncSingle={vi.fn()} />);
    expect(screen.getAllByText("Not tracked")).toHaveLength(2);
  });
});

describe("usage_source not_tracked (W1a advisor contract)", () => {
  it("treats usage_source='not_tracked' as untracked even if counts are present", async () => {
    const { isUsageTracked, isSummaryUsageTracked } = await import("../../src/lib/advisorUsage.js");
    expect(isUsageTracked({ usage_source: "not_tracked", views_window: 0, users_window: 0 })).toBe(false);
    expect(isSummaryUsageTracked({ usage_source: "not_tracked", suggested_pending: 0 })).toBe(false);
    expect(isUsageTracked({ views_window: 3, users_window: 1 })).toBe(true);
  });
});
