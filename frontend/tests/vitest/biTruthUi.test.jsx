import React from "react";
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import BiTruthCasesList from "../../src/components/bitruth/BiTruthCasesList";
import BiTruthToolbar from "../../src/components/bitruth/BiTruthToolbar";

afterEach(cleanup);

describe("BiTruthCasesList & BiTruthToolbar (F8)", () => {
  const sampleResults = [
    {
      case_id: "c-old",
      metric_id: "seps",
      question: "What is Seps?",
      expected_source_value: 100,
      target_value: 99,
      passed: false,
      verdict: "FAIL",
      reason: "variance 1%",
      expected_sql: "SELECT 1",
      created_at: "2026-12-09T10:00:00Z",
    },
    {
      case_id: "c-new",
      metric_id: "seps",
      question: "What is Seps?",
      expected_source_value: 100,
      target_value: 100,
      passed: true,
      verdict: "PASS",
      reason: "within tolerance",
      expected_sql: "SELECT 1",
      created_at: "2026-12-09T12:00:00Z",
    },
    {
      case_id: "c-err1",
      metric_id: "bu_cnt",
      question: "What is BU?",
      expected_source_value: 30,
      target_value: null,
      passed: false,
      verdict: "ERROR",
      reason: "Target query failed: 000904 invalid identifier 'BU.BU_BU' | SQL: SELECT ...",
      expected_sql: "SELECT 2",
      created_at: "2026-12-09T12:00:00Z",
    },
    {
      case_id: "c-err2",
      metric_id: "bu_cnt2",
      question: "What is BU 2?",
      expected_source_value: 30,
      target_value: null,
      passed: false,
      verdict: "ERROR",
      reason: "Target query failed: 000904 invalid identifier 'BU.BU_BU' | SQL: SELECT ...",
      expected_sql: "SELECT 3",
      created_at: "2026-12-09T12:00:00Z",
    },
  ];

  it("groups by metric newest first, collapses SQL/reason, groups shared errors, and separates Errored from Failed", () => {
    render(<BiTruthCasesList results={sampleResults} filter="all" />);
    // Shared error group banner for 2 ERROR rows
    expect(screen.getByText(/2 cases failed with/i)).toBeTruthy();
    // Only 1 row for 'seps' by default with 'Earlier runs (1)' disclosure
    expect(screen.getAllByText(/What is Seps\?/i)).toHaveLength(1);
    expect(screen.getByText(/Earlier runs \(1\)/i)).toBeTruthy();
    // Reason & SQL are collapsed until row is clicked
    expect(screen.queryByText(/within tolerance/i)).toBeNull();
    fireEvent.click(screen.getByText(/What is Seps\?/i));
    expect(screen.getByText(/within tolerance/i)).toBeTruthy();
  });

  it("excludes ERROR rows from Failed filter and shows them under Errored", () => {
    const { rerender } = render(<BiTruthCasesList results={sampleResults} filter="failed" />);
    expect(screen.getByText(/What is Seps\?/i)).toBeTruthy();
    expect(screen.queryByText(/What is BU\?/i)).toBeNull();

    rerender(<BiTruthCasesList results={sampleResults} filter="errored" />);
    expect(screen.getByText(/What is BU\?/i)).toBeTruthy();
    expect(screen.queryByText(/What is Seps\?/i)).toBeNull();
  });

  it("renders Errored tab and Clear cases button in BiTruthToolbar", () => {
    const onClear = vi.fn();
    render(<BiTruthToolbar filter="all" onRun={vi.fn()} onClear={onClear} hasCases />);
    expect(screen.getByRole("button", { name: "Errored" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Clear cases/i }));
    expect(onClear).toHaveBeenCalledTimes(1);
  });
});
